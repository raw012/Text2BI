"""Which AI account a request uses: the person's own key, the site's shared key, or none."""

import base64
import hashlib
import logging
import os
import re
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import UTC, datetime
from functools import lru_cache
from pathlib import Path

import httpx
from botocore.exceptions import BotoCoreError, ClientError
from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy import update
from sqlalchemy.exc import IntegrityError

from ..config import settings
from ..database import SessionLocal
from ..models import AiKey, AiUsage

log = logging.getLogger("text2bi")

# Fixed addresses: a key is only ever sent to the service it belongs to, and nobody can point
# the server at another address. OpenRouter covers most models that are not listed here.
PROVIDERS = {
    "openai": ("OpenAI", "https://api.openai.com/v1"),
    "anthropic": ("Anthropic (Claude)", "https://api.anthropic.com/v1"),
    "gemini": ("Google Gemini", "https://generativelanguage.googleapis.com/v1beta/openai"),
    "openrouter": ("OpenRouter (hundreds of models)", "https://openrouter.ai/api/v1"),
    "qwen": ("Qwen, China", "https://dashscope.aliyuncs.com/compatible-mode/v1"),
    "qwen-intl": ("Qwen, international", "https://dashscope-intl.aliyuncs.com/compatible-mode/v1"),
    "deepseek": ("DeepSeek", "https://api.deepseek.com/v1"),
    "groq": ("Groq", "https://api.groq.com/openai/v1"),
    "mistral": ("Mistral", "https://api.mistral.ai/v1"),
    "xai": ("xAI (Grok)", "https://api.x.ai/v1"),
    "moonshot": ("Moonshot (Kimi), China", "https://api.moonshot.cn/v1"),
    "moonshot-intl": ("Moonshot (Kimi), international", "https://api.moonshot.ai/v1"),
    "zhipu": ("Zhipu (GLM)", "https://open.bigmodel.cn/api/paas/v4"),
    "siliconflow": ("SiliconFlow", "https://api.siliconflow.cn/v1"),
    "together": ("Together AI", "https://api.together.xyz/v1"),
}
MODEL_NAME = re.compile(r"[A-Za-z0-9][\w.:/@-]{0,119}")
KEY_TEXT = re.compile(r"[\x21-\x7e]{8,400}")


@dataclass
class AiAccess:
    base_url: str
    model: str
    vision_model: str | None
    key: str = field(repr=False)  # never printed in logs or errors
    shared: bool = False
    signed: bool = False  # signed with the AWS role of this machine instead of a key


current: ContextVar[AiAccess | None] = ContextVar("ai_access", default=None)
notes: ContextVar[list[str] | None] = ContextVar("ai_notes", default=None)


# ------------------------------------------------------------------ stored keys


def _cipher() -> Fernet:
    """The encryption key lives in a file only this account can read, outside the database."""
    if settings.ai_key_encryption:
        return Fernet(base64.urlsafe_b64encode(hashlib.sha256(settings.ai_key_encryption.encode()).digest()))
    path = Path(settings.ai_key_file)
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            handle = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            pass
        else:
            with os.fdopen(handle, "wb") as file:
                file.write(Fernet.generate_key())
    return Fernet(path.read_bytes().strip())


def _bound(user_id: int, text: str) -> bytes:
    return f"{user_id}\n{text}".encode()


@lru_cache(maxsize=1)
def _kms():
    import boto3
    from botocore.config import Config

    return boto3.client("kms", config=Config(connect_timeout=5, read_timeout=10))


def _owner(user_id: int) -> dict[str, str]:
    """KMS refuses to unlock a key with another account's number, and writes this number in its log."""
    return {"app": "text2bi", "user": str(user_id)}


def _lock(user_id: int, key: str) -> str:
    if not settings.ai_key_kms:
        return _cipher().encrypt(_bound(user_id, key)).decode()
    try:
        locked = _kms().encrypt(KeyId=settings.ai_key_kms, Plaintext=key.encode(), EncryptionContext=_owner(user_id))
    except (BotoCoreError, ClientError) as error:
        log.error("KMS could not lock an AI key: %s", type(error).__name__)
        raise ValueError("Your key could not be saved safely, so it was not saved. Try again later.") from None
    return "kms:" + base64.b64encode(locked["CiphertextBlob"]).decode()


def _unlock(user_id: int, secret: str) -> str | None:
    try:
        if secret.startswith("kms:"):
            if not settings.ai_key_kms:
                raise ValueError("no KMS key")
            blob = base64.b64decode(secret.removeprefix("kms:"), validate=True)
            return _kms().decrypt(KeyId=settings.ai_key_kms, CiphertextBlob=blob, EncryptionContext=_owner(user_id))["Plaintext"].decode()
        owner, _, key = _cipher().decrypt(secret.encode()).decode().partition("\n")
    except (BotoCoreError, ClientError, InvalidToken, OSError, ValueError) as error:
        log.error("a stored AI key could not be opened: %s", type(error).__name__)
        return None
    return key if owner == str(user_id) else None  # a row copied to another account stays unusable


def check_choice(provider: str, key: str, model: str | None = None) -> None:
    if provider not in PROVIDERS:
        raise ValueError("Choose one of the listed AI services.")
    if not KEY_TEXT.fullmatch(key):
        raise ValueError("This doesn't look like an API key.")
    if model is not None and not MODEL_NAME.fullmatch(model):
        raise ValueError("This doesn't look like a model name.")


def save_key(db, user_id: int, provider: str, key: str, model: str) -> None:
    check_choice(provider, key, model)
    record = db.get(AiKey, user_id) or AiKey(user_id=user_id)
    record.provider, record.model = provider, model
    record.secret = _lock(user_id, key)
    db.add(record)
    db.commit()


def _own_access(db, user_id: int) -> AiAccess | None:
    record = db.get(AiKey, user_id)
    if not record or record.provider not in PROVIDERS:
        return None
    key = _unlock(user_id, record.secret)
    if not key:
        return None
    return AiAccess(PROVIDERS[record.provider][1], record.model, record.model, key)


# ------------------------------------------------------------------ shared key


def _today() -> str:
    return datetime.now(UTC).date().isoformat()


def shared_tokens_left(db) -> int | None:
    """None means no daily limit, as in a private installation."""
    if not settings.shared_daily_tokens:
        return None
    used = db.get(AiUsage, _today())
    return max(0, settings.shared_daily_tokens - (used.tokens if used else 0))


def shared_ready(db) -> bool:
    return bool(settings.qwen_api_key or settings.bedrock_model) and shared_tokens_left(db) != 0


def add_usage(tokens: int) -> None:
    with SessionLocal() as db:
        day = _today()
        for _ in range(2):
            changed = db.execute(update(AiUsage).where(AiUsage.day == day).values(tokens=AiUsage.tokens + tokens))
            if changed.rowcount:
                db.commit()
                return
            db.add(AiUsage(day=day, tokens=tokens))
            try:
                db.commit()
                return
            except IntegrityError:  # another request created today's row first
                db.rollback()


# ------------------------------------------------------------------ use


@contextmanager
def ai_for(user_id: int):
    """Within this block, AI calls use the person's own key first, then the shared one."""
    with SessionLocal() as db:
        access = _own_access(db, user_id)
    if not access and settings.qwen_api_key:
        access = AiAccess(settings.qwen_base_url, settings.qwen_model, settings.qwen_vl_model or None,
                          settings.qwen_api_key, shared=True)
    elif not access and settings.bedrock_model:
        region = os.environ.get("AWS_DEFAULT_REGION", "us-east-1")
        access = AiAccess(f"https://bedrock-runtime.{region}.amazonaws.com/openai/v1", settings.bedrock_model, None, "signed", shared=True, signed=True)
    messages: list[str] = []
    tokens = current.set(access), notes.set(messages)
    try:
        yield messages
    finally:
        current.reset(tokens[0])
        notes.reset(tokens[1])


def note(message: str) -> None:
    messages = notes.get()
    if messages is not None and message not in messages:
        messages.append(message)


def usable() -> AiAccess | None:
    """The access for the next call, checking the shared daily limit each time."""
    access = current.get()
    if access and access.shared:
        with SessionLocal() as db:
            if not shared_ready(db):
                note("The site's free AI allowance for today is used up, so fixed rules finished this dashboard. "
                     "Add your own API key under AI settings to keep using AI.")
                return None
    return access


def list_models(provider: str, key: str) -> list[str]:
    """Ask the service which models this key can use. This also shows whether the key works."""
    check_choice(provider, key)
    name, base = PROVIDERS[provider]
    headers = {"Authorization": f"Bearer {key}"}
    if provider == "anthropic":
        headers = {"x-api-key": key, "anthropic-version": "2023-06-01"}
    url = f"{base}/key" if provider == "openrouter" else f"{base}/models"
    try:
        with httpx.Client(timeout=15, follow_redirects=False) as client:
            response = client.get(url, headers=headers)
            if response.status_code in {400, 401, 403}:
                raise ValueError(f"{name} did not accept this key.")
            if provider == "openrouter" and response.is_success:
                response = client.get(f"{base}/models", headers=headers)
            if not response.is_success:
                return []  # no model list; the person can type a model name
            body = response.json()
    except (httpx.HTTPError, httpx.InvalidURL):
        raise ValueError(f"The server could not reach {name}. Try again later.") from None
    except TypeError:
        return []
    items = body.get("data", []) if isinstance(body, dict) else body
    names = {str(item.get("id", "")).removeprefix("models/") for item in items if isinstance(item, dict)}
    return sorted(item for item in names if MODEL_NAME.fullmatch(item))[:1000]

