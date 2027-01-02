import asyncio
from weakref import WeakKeyDictionary

from anyio import CancelScope
from sqlalchemy import create_engine
from sqlalchemy.engine import URL
from sqlalchemy.orm import DeclarativeBase, sessionmaker
from starlette.concurrency import run_in_threadpool

from .config import settings

database_url = (
    URL.create("postgresql+psycopg", username=settings.db_username,
               password=settings.db_password, host=settings.db_host, database=settings.db_name)
    if settings.db_host else settings.database_url
)
connect_args = {"check_same_thread": False} if str(database_url).startswith("sqlite") else {}
# Requests may use REQUESTS connections at once. The other connections are for work that runs beside them.
REQUESTS = 10
engine = create_engine(database_url, pool_pre_ping=True, pool_size=REQUESTS, max_overflow=8, connect_args=connect_args)
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)


class Base(DeclarativeBase):
    pass


_waiting: WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Semaphore] = WeakKeyDictionary()


async def get_db():
    """A database session for one request.

    Requests wait their turn here, without occupying a thread. Otherwise, on a busy site, every thread can end up
    waiting for a connection while the requests that hold the connections wait for a thread.
    """
    async with _waiting.setdefault(asyncio.get_running_loop(), asyncio.Semaphore(REQUESTS)):
        db = SessionLocal()
        try:
            yield db
        finally:
            with CancelScope(shield=True):  # also when the visitor has already left
                await run_in_threadpool(db.close)
