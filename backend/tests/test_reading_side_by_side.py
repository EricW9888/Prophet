"""Documents are read side by side, as many as the reading models can take."""

import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from investos.config import settings
from investos.core import llm
from investos.core.provider_health import ProviderHealthStore
from investos.models.entity import Entity
from investos.services.automation import AutomationCoordinator, JobTelemetry
from investos.services.evidence_processing import EvidenceProcessingService
from investos.services.runtime_settings import RuntimeSettings, RuntimeSettingsStore
from investos.workers.extraction import ExtractionWorker
from tests.model_settings import fake_model_health
from tests.test_provider_health import isolated_health  # noqa: F401
from tests.test_provider_health import synthetic_connection


def test_room_is_the_limits_of_the_connections_that_can_take_work(
    isolated_health, monkeypatch  # noqa: F811
):
    first, second, down = (
        synthetic_connection(name="first"),
        synthetic_connection(name="second"),
        synthetic_connection(name="down"),
    )
    second.max_concurrency = 3
    isolated_health.llm.connections = [first, second, down]
    snapshot = isolated_health.model_dump_json()
    monkeypatch.setattr(
        RuntimeSettingsStore,
        "load",
        lambda: RuntimeSettings.model_validate_json(snapshot),
    )
    states = {"first": "healthy", "second": "unobserved", "down": "open"}
    monkeypatch.setattr(
        "investos.core.provider_health.route_status",
        lambda connection, model=None: {"state": states[connection.name]},
    )
    assert llm.room_for("bulk") == first.max_concurrency + 3
    states.update(first="open", second="open")
    assert llm.room_for("bulk") == 1


async def test_documents_are_read_side_by_side_up_to_the_room(monkeypatch):
    fake_model_health(monkeypatch, {"state": "healthy"})
    monkeypatch.setattr("investos.services.automation.room_for", lambda role: 3)

    @asynccontextmanager
    async def session():
        yield object()

    monkeypatch.setattr("investos.services.automation.async_session_maker", session)
    waiting = [SimpleNamespace(id=uuid4()) for _ in range(5)]
    reading: set = set()
    most = 0
    read = []

    async def next_due(_service, *, exclude=None, **_kwargs):
        return next((item for item in waiting if item.id not in (exclude or ())), None)

    said = []

    async def extract(_worker, evidence_id):
        nonlocal most
        said.append(coordinator.telemetry["evidence_processing"].summary)
        reading.add(evidence_id)
        most = max(most, len(reading))
        # The first finishes at once and the rest take a while, so the run
        # has one read and two being read when the fourth starts.
        await asyncio.sleep(0 if len(said) == 1 else 0.3)
        reading.discard(evidence_id)
        waiting[:] = [item for item in waiting if item.id != evidence_id]
        read.append(evidence_id)
        return {"processing": {"extraction_status": "completed"}}

    monkeypatch.setattr(EvidenceProcessingService, "next_due_evidence", next_due)
    monkeypatch.setattr(ExtractionWorker, "process_evidence", extract)
    coordinator = AutomationCoordinator()
    coordinator.telemetry["evidence_processing"] = JobTelemetry(
        "evidence_processing", 120
    )
    monkeypatch.setattr(coordinator, "_log_job_action", Mock())

    await asyncio.wait_for(coordinator._run_evidence_processing(), timeout=5)

    assert most == 3
    # While the run goes on, its status says how far it has got.
    assert any(
        (words or "").startswith("1 document read in this run; 2 being read now. ")
        for words in said
    )
    assert len(read) == 5 and len(set(read)) == 5
    # The run's status says what it did, not only its last document.
    telemetry = coordinator.telemetry["evidence_processing"]
    assert telemetry.last_status == "ok"
    assert telemetry.summary.startswith("5 documents read in this run. Latest: ")

    # The next run, with nothing due, reports the queue's state.
    await coordinator._run_evidence_processing()
    assert telemetry.last_status == "no_new_evidence"
    assert telemetry.summary == "No new documents are waiting to be read."


async def test_a_document_that_cannot_advance_stops_new_ones(monkeypatch):
    fake_model_health(monkeypatch, {"state": "healthy"})
    monkeypatch.setattr("investos.services.automation.room_for", lambda role: 1)

    @asynccontextmanager
    async def session():
        yield object()

    monkeypatch.setattr("investos.services.automation.async_session_maker", session)
    waiting = [SimpleNamespace(id=uuid4()) for _ in range(3)]
    read = []

    async def next_due(_service, *, exclude=None, **_kwargs):
        return next((item for item in waiting if item.id not in (exclude or ())), None)

    async def extract(_worker, evidence_id):
        read.append(evidence_id)
        return {"deferred": True, "processing": {"extraction_status": "pending"}}

    monkeypatch.setattr(EvidenceProcessingService, "next_due_evidence", next_due)
    monkeypatch.setattr(ExtractionWorker, "process_evidence", extract)
    coordinator = AutomationCoordinator()
    coordinator.telemetry["evidence_processing"] = JobTelemetry(
        "evidence_processing", 120
    )
    monkeypatch.setattr(coordinator, "_log_job_action", Mock())

    await asyncio.wait_for(coordinator._run_evidence_processing(), timeout=5)
    assert read == [waiting[0].id]


async def test_two_documents_naming_one_new_company_create_it_once():
    engine = create_async_engine(settings.SQLALCHEMY_DATABASE_URI, poolclass=NullPool)
    name = f"Synthetic Side By Side {uuid4().hex[:8]}"
    try:
        async with AsyncSession(engine) as first, AsyncSession(engine) as second:
            created = await ExtractionWorker(first)._get_or_create_subject(
                name, "entity", "company"
            )
            # The second document waits for the first's save, then finds it.
            other = asyncio.create_task(
                ExtractionWorker(second)._get_or_create_subject(
                    name, "entity", "company"
                )
            )
            await asyncio.sleep(0.3)
            assert not other.done()
            await first.commit()
            assert await asyncio.wait_for(other, timeout=5) == created
            await second.commit()
        async with AsyncSession(engine) as session:
            count = await session.scalar(
                select(func.count()).select_from(Entity).where(Entity.name == name)
            )
            assert count == 1
    finally:
        async with AsyncSession(engine) as session:
            await session.execute(delete(Entity).where(Entity.name == name))
            await session.commit()
        await engine.dispose()


async def test_reading_part_of_a_long_document_is_logged_as_progress(monkeypatch):
    fake_model_health(monkeypatch, {"state": "healthy"})
    monkeypatch.setattr("investos.services.automation.room_for", lambda role: 1)

    @asynccontextmanager
    async def session():
        yield object()

    monkeypatch.setattr("investos.services.automation.async_session_maker", session)
    waiting = [SimpleNamespace(id=uuid4())]

    async def next_due(_service, *, exclude=None, **_kwargs):
        return next((item for item in waiting if item.id not in (exclude or ())), None)

    async def extract(_worker, evidence_id):
        waiting.clear()
        return {"partial": True, "processing": {"extraction_status": "pending"}}

    monkeypatch.setattr(EvidenceProcessingService, "next_due_evidence", next_due)
    monkeypatch.setattr(ExtractionWorker, "process_evidence", extract)
    coordinator = AutomationCoordinator()
    coordinator.telemetry["evidence_processing"] = JobTelemetry(
        "evidence_processing", 120
    )
    log = Mock()
    monkeypatch.setattr(coordinator, "_log_job_action", log)

    await asyncio.wait_for(coordinator._run_evidence_processing(), timeout=5)
    assert log.call_args.kwargs["status"] == "ok"
    assert log.call_args.kwargs["summary"] == "More of a source's text was read."
