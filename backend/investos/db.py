from typing import AsyncGenerator

from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import Session

from investos.config import settings

engine = create_async_engine(
    settings.SQLALCHEMY_DATABASE_URI,
    echo=False,
    future=True,
    pool_pre_ping=True,
)

async_session_maker = async_sessionmaker(
    engine, class_=AsyncSession, expire_on_commit=False
)


# Whether the session's current transaction has written anything, so that a
# read-only one can be ended before a long wait without committing work early.
@event.listens_for(Session, "after_flush")
def _note_flushed_write(session, _flush_context) -> None:
    session.info["wrote"] = True


@event.listens_for(Session, "do_orm_execute")
def _note_statement_write(state) -> None:
    if not state.is_select:
        state.session.info["wrote"] = True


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
    if session.new or session.dirty or session.deleted or session.info.get("wrote"):
        return False
    await session.commit()
    return True


async def get_db() -> AsyncGenerator[AsyncSession, None]:
    """
    Dependency to get a database session.
    """
    async with async_session_maker() as session:
        yield session


get_session = get_db
