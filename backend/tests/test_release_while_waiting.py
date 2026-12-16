"""A reader gives its database connection back before waiting on a model."""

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


async def test_the_reader_holds_no_transaction_while_the_model_answers(monkeypatch):
    from investos.workers.extraction import ExtractionWorker

    engine = await _engine()
    seen = []

    async def model(**_request):
        seen.append(session.in_transaction())
        return {}

    monkeypatch.setattr("investos.workers.extraction.call_llm_json", model)
    try:
        async with AsyncSession(engine, expire_on_commit=False) as session:
            await session.scalar(select(func.count()).select_from(Source))
            try:
                await ExtractionWorker(session)._extract_structured_data(
                    "A synthetic filing", "Synthetic Corp reported revenue."
                )
            except Exception:  # noqa: BLE001 - only the call's moment matters
                pass
            assert seen == [False]
    finally:
        await engine.dispose()
