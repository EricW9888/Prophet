import asyncio
import weakref
from contextvars import ContextVar
from typing import AsyncGenerator

from sqlalchemy import Select, event
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import Session

from investos.config import settings

# Sessions opened in the current task, so a model call can let their
# read-only transactions go while it waits (``release_idle_sessions``).
_open_sessions: ContextVar[tuple] = ContextVar("open_sessions", default=())


class TrackedSession(AsyncSession):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Child tasks inherit this list; only the task that opened a session
        # may end its transaction, so two never touch it at once.
        try:
            self.info["owner_task"] = id(asyncio.current_task())
        except RuntimeError:
            self.info["owner_task"] = None
        live = tuple(ref for ref in _open_sessions.get() if ref() is not None)
        _open_sessions.set(live + (weakref.ref(self),))


engine = create_async_engine(
    settings.SQLALCHEMY_DATABASE_URI,
    echo=False,
    future=True,
    pool_pre_ping=True,
)

async_session_maker = async_sessionmaker(
    engine, class_=TrackedSession, expire_on_commit=False
)


# Whether the session's current transaction has written anything, so that a
# read-only one can be ended before a long wait without committing work early.
@event.listens_for(Session, "after_flush")
def _note_flushed_write(session, _flush_context) -> None:
    session.info["wrote"] = True


@event.listens_for(Session, "do_orm_execute")
def _note_statement_write(state) -> None:
    # A row lock or an advisory lock is a read to SQLAlchemy, but ending the
    # transaction would release a lock its owner still relies on.
    if not state.is_select or _takes_a_lock(state.statement):
        state.session.info["wrote"] = True


def _takes_a_lock(statement) -> bool:
    if not isinstance(statement, Select):
        return False
    if statement._for_update_arg is not None:
        return True
    return "advisory" in str(statement).lower()


@event.listens_for(Session, "after_transaction_end")
def _forget_writes(session, transaction) -> None:
    if transaction.parent is None:
        session.info.pop("wrote", None)


async def end_read_only_transaction(session: AsyncSession | None) -> bool:
    """End the session's transaction if it has only read, returning its
    connection to the pool. Call it before waiting on something slow, such as
    a model: a transaction held open through the wait keeps a connection, and
    with many readers at once the pool runs out. A transaction that has
    written anything, or has changes waiting to be written, is left open for
    its owner to commit. Loaded objects stay usable (no expiry on commit)."""
    if session is None or not session.in_transaction():
        return True
    if session.in_nested_transaction():
        return False
    if session.new or session.dirty or session.deleted or session.info.get("wrote"):
        return False
    await session.commit()
    return True


async def release_idle_sessions() -> None:
    """End the read-only transactions of the sessions this task has open,
    before a long wait such as a model call. Ones that wrote or hold a lock
    stay open."""
    try:
        task = id(asyncio.current_task())
    except RuntimeError:
        return
    for ref in _open_sessions.get():
        session = ref()
        if session is not None and session.info.get("owner_task") == task:
            await end_read_only_transaction(session)


async def get_db() -> AsyncGenerator[AsyncSession, None]:
    """
    Dependency to get a database session.
    """
    async with async_session_maker() as session:
        yield session


get_session = get_db
