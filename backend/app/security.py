"""Accounts, sessions, request limits, response headers and outbound-address checks."""

import hashlib
import ipaddress
import logging
import re
import secrets
import socket
import threading
import time
from collections import defaultdict, deque
from datetime import UTC, datetime, timedelta
from io import BytesIO
from urllib.parse import urlparse
from zipfile import BadZipFile, ZipFile

from fastapi import APIRouter, Depends, HTTPException, Request, Response, UploadFile
from PIL import Image
from pydantic import BaseModel, Field
from redis.exceptions import RedisError
from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .config import settings
from .database import get_db
from .models import User, UserSession
from .services.workflow_progress import shared_add, shared_count

log = logging.getLogger("text2bi")

ROUNDS = 600_000  # OWASP's minimum for PBKDF2-SHA256
SESSION_DAYS = 14
COOKIE = "text2bi_session"
SECURITY_HEADERS = {
    "Content-Security-Policy": "default-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
}
# For the page itself, when this server also delivers the built front end.
PAGE_POLICY = (
    "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
    "font-src 'self' https://fonts.gstatic.com; img-src 'self' data: blob:; connect-src 'self'; object-src 'none'; "
    "base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
)


# ------------------------------------------------------------------ requests


def allowed_origins() -> list[str]:
    return [origin.strip() for origin in settings.frontend_origin.split(",") if origin.strip()]


async def guard_requests(request: Request, call_next):
    """Refuse changes sent from other sites, and add security headers to every answer."""
    origin = request.headers.get("origin")
    if request.method not in {"GET", "HEAD", "OPTIONS"} and origin and origin not in allowed_origins():
        response = Response('{"detail":"This site may not make changes."}', 403, media_type="application/json")
    else:
        response = await call_next(request)
    for name, value in SECURITY_HEADERS.items():
        response.headers.setdefault(name, value)
    return response


class RateLimiter:
    """Counts events per key in a sliding window: in Redis when there are several API machines, else in memory."""

    def __init__(self, name: str, limit: int, seconds: int):
        self.name, self.limit, self.seconds = name, limit, seconds
        self.events: dict[str, deque] = defaultdict(deque)
        self._lock = threading.Lock()

    def _recent(self, key: str) -> deque:
        events, cutoff = self.events[key], time.monotonic() - self.seconds
        while events and events[0] < cutoff:
            events.popleft()
        return events

    def _shared(self, key: str) -> str:
        # Only a digest: email and network addresses are not written to Redis.
        return f"text2bi:limit:{self.name}:{_digest(key)}"

    def check(self, key: str) -> None:
        try:
            count = shared_count(self._shared(key), self.seconds) if settings.redis_url else None
        except RedisError:
            count = None
        with self._lock:
            if max(count or 0, len(self._recent(key))) >= self.limit:
                raise HTTPException(429, "Too many attempts. Please wait a few minutes and try again.",
                                    {"Retry-After": str(self.seconds)})

    def add(self, key: str) -> None:
        if settings.redis_url:
            try:
                shared_add(self._shared(key), self.seconds)
            except RedisError:
                log.warning("a limit could not be shared; counting on this machine only")
        with self._lock:
            if len(self.events) > 10_000:
                for old in [key for key in self.events if not self._recent(key)]:
                    del self.events[old]
            self._recent(key).append(time.monotonic())

    def use(self, key: str) -> None:
        self.check(key)
        self.add(key)


login_pair = RateLimiter("login_pair", 8, 15 * 60)
login_visitor = RateLimiter("login_visitor", 40, 15 * 60)
login_account = RateLimiter("login_account", 60, 60 * 60)
new_accounts = RateLimiter("new_accounts", 10, 60 * 60)
ai_runs = RateLimiter("ai_runs", 30, 60 * 60)
key_checks = RateLimiter("key_checks", 20, 60 * 60)
connections = RateLimiter("connections", 30, 60 * 60)


def visitor(request: Request) -> str:
    """The visitor's address. Behind a load balancer, use the last address it added."""
    if settings.trust_proxy:
        forwarded = request.headers.get("x-forwarded-for", "").split(",")[-1].strip()
        if forwarded:
            return forwarded[:64]
    return request.client.host if request.client else "unknown"


# ------------------------------------------------------------------ accounts


class Credentials(BaseModel):
    email: str = Field(min_length=3, max_length=320, pattern=r"^[^@\s]+@[^@\s]+$")
    password: str = Field(min_length=1, max_length=256)


def hash_password(password: str, salt: bytes | None = None, rounds: int = ROUNDS) -> str:
    salt = salt or secrets.token_bytes(16)
    return f"{rounds}${salt.hex()}${hashlib.pbkdf2_hmac('sha256', password.encode(), salt, rounds).hex()}"


def password_valid(password: str, stored: str) -> bool:
    rounds, salt, _ = stored.split("$")
    return secrets.compare_digest(hash_password(password, bytes.fromhex(salt), int(rounds)), stored)


_DUMMY = hash_password(secrets.token_hex(16))


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _start_session(db: Session, user: User, response: Response) -> dict:
    token = secrets.token_urlsafe(32)
    now = datetime.now(UTC).replace(tzinfo=None)
    db.query(UserSession).filter(UserSession.expires_at < now).delete()
    db.add(UserSession(token_hash=_digest(token), user_id=user.id, expires_at=now + timedelta(days=SESSION_DAYS)))
    db.commit()
    response.set_cookie(COOKIE, token, max_age=SESSION_DAYS * 86400, httponly=True, samesite="strict",
                        secure=allowed_origins()[0].startswith("https://"), path="/")
    return {"email": user.email}


def current_user(request: Request, db: Session = Depends(get_db, scope="function")) -> User:
    token = request.cookies.get(COOKIE, "")
    now = datetime.now(UTC).replace(tzinfo=None)
    session = db.get(UserSession, _digest(token)) if token else None
    user = db.get(User, session.user_id) if session and session.expires_at > now else None
    if not user:
        raise HTTPException(401, "Please sign in.")
    return user


def owned(db: Session, model, record_id: int, user: User, name: str):
    """Load a record only when it belongs to this account. Others get the same answer as a missing one."""
    record = db.get(model, record_id)
    if not record or record.owner_id != user.id:
        raise HTTPException(404, f"{name} not found.")
    return record


router = APIRouter(prefix="/auth")


@router.post("/register", status_code=201)
def register(payload: Credentials, request: Request, response: Response, db: Session = Depends(get_db, scope="function")):
    if not settings.allow_signup:
        raise HTTPException(403, "New accounts are turned off.")
    if len(payload.password) < 10:
        raise HTTPException(400, "Use a password of at least 10 characters.")
    new_accounts.use(visitor(request))
    user = User(email=payload.email.strip().lower(), password_hash=hash_password(payload.password))
    db.add(user)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(400, "Could not create this account. Try signing in instead.") from None
    return _start_session(db, user, response)


@router.post("/login")
def login(payload: Credentials, request: Request, response: Response, db: Session = Depends(get_db, scope="function")):
    email = payload.email.strip().lower()
    limits = [(login_pair, f"{visitor(request)} {email}"), (login_visitor, visitor(request)), (login_account, email)]
    for limiter, key in limits:
        limiter.check(key)
    user = db.query(User).filter(User.email == email).one_or_none()
    # Unknown emails are checked against a dummy hash, so timing doesn't reveal who has an account.
    if not password_valid(payload.password, user.password_hash if user else _DUMMY) or not user:
        for limiter, key in limits:
            limiter.add(key)
        raise HTTPException(401, "Incorrect email or password.")
    return _start_session(db, user, response)


@router.post("/logout", status_code=204)
def logout(request: Request, db: Session = Depends(get_db, scope="function")):
    db.query(UserSession).filter(UserSession.token_hash == _digest(request.cookies.get(COOKIE, ""))).delete()
    db.commit()
    response = Response(status_code=204)
    response.delete_cookie(COOKIE, path="/")
    return response


@router.get("/me")
def me(user: User = Depends(current_user)):
    return {"email": user.email}


# ------------------------------------------------------------------ files and addresses


async def read_upload(file: UploadFile, limit_mb: int) -> bytes:
    """Read an upload without holding more than the limit in memory."""
    content = await file.read(limit_mb * 1024 * 1024 + 1)
    if len(content) > limit_mb * 1024 * 1024:
        raise HTTPException(413, f"The file is larger than {limit_mb} MB.")
    return content


def check_workbook(content: bytes) -> None:
    """Excel files are zip archives; refuse one that would unpack to an enormous size."""
    if content[:2] == b"PK":
        try:
            with ZipFile(BytesIO(content)) as archive:
                size = sum(item.file_size for item in archive.infolist())
        except BadZipFile:
            raise ValueError("The Excel file is damaged.") from None
        if size > 200 * 1024 * 1024:
            raise ValueError("The Excel file is too large once unpacked.")


def clean_image(content: bytes) -> bytes:
    """Decode an image and save it again as PNG, so only pixels survive."""
    try:
        with Image.open(BytesIO(content), formats=["PNG", "JPEG", "WEBP", "ICO"]) as image:
            if image.width * image.height > 20_000_000:
                raise ValueError("too large")
            image.thumbnail((1024, 1024))
            output = BytesIO()
            image.convert("RGBA").save(output, format="PNG")
            return output.getvalue()
    except Exception as exc:
        raise ValueError("The logo is not a readable PNG, JPG or WEBP image.") from exc


def own_logo(url: str | None) -> str | None:
    """Accept only logos stored by this app, so nobody can make the server load another address."""
    if not url:
        return None
    if re.fullmatch(r"/uploads/(logo|brand)-[0-9a-f]{32}\.\w{2,4}", "/" + "/".join(urlparse(url).path.split("/")[-2:])) \
            and url.startswith((settings.backend_public_url.rstrip("/") + "/", "http://localhost:", "http://127.0.0.1:")):
        return url
    raise ValueError("Upload the logo here instead of linking to it.")


def is_public_host(host: str) -> bool:
    try:
        addresses = {item[4][0] for item in socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)}
    except OSError:
        return False
    return bool(addresses) and all(ipaddress.ip_address(address.split("%")[0]).is_global for address in addresses)


def check_source_url(database_url: str) -> URL:
    """Allow PostgreSQL and MySQL servers that are public or listed in ALLOWED_DATABASE_HOSTS."""
    try:
        url = make_url(database_url)
    except Exception as exc:
        raise ValueError("The database address is not valid.") from exc
    if url.drivername not in {"postgresql", "postgresql+psycopg", "mysql", "mysql+pymysql", "mariadb+pymysql"}:
        raise ValueError("Supported databases are PostgreSQL and MySQL/MariaDB.")
    # Driver options can point to local files or a different host.
    if set(url.query) - {"sslmode"}:
        raise ValueError("Only the sslmode option is supported in the database address.")
    trusted = {host.strip().lower() for host in settings.allowed_database_hosts.split(",") if host.strip()}
    if not url.host or (url.host.lower() not in trusted and not is_public_host(url.host)):
        raise ValueError("This database host is not allowed.")
    drivers = {"postgresql": "postgresql+psycopg", "mysql": "mysql+pymysql"}
    return url.set(drivername=drivers.get(url.drivername, url.drivername))
