"""Model calls give the caller's database connections back while they wait."""

import asyncio
from uuid import uuid4

from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from investos.config import settings
from investos.db import end_read_only_transaction
from investos.models.source import Source


async def _engine():
    return create_async_engine(settings.SQLALCHEMY_DATABASE_URI, poolclass=NullPool)


async def test_a_transaction_that_only_read_is_ended():
    engine = await _engine()
    try:
        async with AsyncSession(engine, expire_on_commit=False) as session:
            await session.scalar(select(func.count()).select_from(Source))
            assert session.in_transaction()
            assert await end_read_only_transaction(session)
            assert not session.in_transaction()
            # Nothing open: nothing to do.
            assert await end_read_only_transaction(session)
    finally:
        await engine.dispose()


async def test_a_transaction_that_wrote_is_left_for_its_owner():
    engine = await _engine()
    name = f"Synthetic release {uuid4().hex}"
    try:
        for write in ("pending", "flushed", "statement"):
            async with AsyncSession(engine, expire_on_commit=False) as session:
                source = Source(name=name, source_type="web")
                session.add(source)
                await session.commit()
                source_id = source.id
                await session.scalar(select(Source.id).limit(1))
                if write == "pending":
                    source.name = name + " renamed"
                elif write == "flushed":
                    source.name = name + " renamed"
                    await session.flush()
                else:
                    await session.execute(
                        update(Source)
                        .where(Source.id == source_id)
                        .values(name=name + " renamed")
                    )
                assert not await end_read_only_transaction(session), write
                assert session.in_transaction(), write
                await session.rollback()
                # After its owner ends it, the next read-only one is released.
                await session.scalar(select(Source.id).limit(1))
                assert await end_read_only_transaction(session), write
                await session.execute(delete(Source).where(Source.id == source_id))
                await session.commit()
    finally:
        async with AsyncSession(engine) as session:
            await session.execute(delete(Source).where(Source.name.like(f"{name}%")))
            await session.commit()
        await engine.dispose()


async def test_a_transaction_holding_a_lock_is_left_open():
    engine = await _engine()
    try:
        for lock in ("row", "advisory", "savepoint"):
            async with AsyncSession(engine, expire_on_commit=False) as session:
                if lock == "row":
                    await session.scalar(select(Source.id).limit(1).with_for_update())
                elif lock == "advisory":
                    await session.execute(
                        select(func.pg_advisory_xact_lock(func.hashtext("synthetic")))
                    )
                else:
                    await session.begin_nested()
                    await session.scalar(select(Source.id).limit(1))
                assert not await end_read_only_transaction(session), lock
                assert session.in_transaction(), lock
                await session.rollback()
    finally:
        await engine.dispose()


async def test_a_model_call_lets_go_of_the_callers_read_only_transactions():
    from investos.core import llm
    from investos.db import async_session_maker
    from investos.db import engine as shared_engine

    seen = []

    async def call(*_route):
        seen.append(session.in_transaction())
        return {"ok": True}

    # Connections pooled by earlier tests belong to their event loops.
    await shared_engine.dispose()
    try:
        async with async_session_maker() as session:
            await session.scalar(select(func.count()).select_from(Source))
            assert session.in_transaction()
            await llm._with_failover(call, role="bulk", public=True, allowed=False)
        assert seen == [False]
    finally:
        await shared_engine.dispose()


async def test_a_child_task_leaves_its_parents_session_alone():
    from investos.db import async_session_maker
    from investos.db import engine as shared_engine
    from investos.db import release_idle_sessions

    # Connections pooled by earlier tests belong to their event loops.
    await shared_engine.dispose()
    try:
        async with async_session_maker() as session:
            await session.scalar(select(func.count()).select_from(Source))
            await asyncio.create_task(release_idle_sessions())
            assert session.in_transaction()
            await release_idle_sessions()
            assert not session.in_transaction()
    finally:
        await shared_engine.dispose()
