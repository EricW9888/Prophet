import json
from datetime import UTC, datetime, timedelta
from unittest.mock import Mock

from investos.config import settings
from investos.services.automation import AutomationCoordinator


def _coordinator(monkeypatch, tmp_path) -> AutomationCoordinator:
    monkeypatch.setattr(settings, "STORAGE_DIR", str(tmp_path))
    coordinator = AutomationCoordinator()
    coordinator.scheduler.add_job = Mock()
    return coordinator


def _registered_first_run(coordinator: AutomationCoordinator, name: str) -> datetime:
    calls = [
        call
        for call in coordinator.scheduler.add_job.call_args_list
        if call.kwargs.get("id") == name
    ]
    assert calls, f"{name} was not scheduled"
    return calls[-1].kwargs["next_run_time"]


def test_restart_resumes_a_daily_job_from_its_last_completed_run(monkeypatch, tmp_path):
    first = _coordinator(monkeypatch, tmp_path)
    finished = datetime.now(UTC) - timedelta(hours=23)
    first._record_run_result("database_backup", finished, "ok")

    # A process restart: a new coordinator reads the saved state.
    restarted = _coordinator(monkeypatch, tmp_path)
    restarted._completed_runs = restarted._load_completed_runs()
    restarted._register_job("database_backup", Mock(), 86400, True)

    # Before the fix the schedule restarted at now + 24h, so a process that
    # restarts more often than daily never backed up.
    assert _registered_first_run(restarted, "database_backup") == finished + timedelta(
        days=1
    )


def test_overdue_or_never_completed_jobs_catch_up_after_the_startup_delay(
    monkeypatch, tmp_path
):
    coordinator = _coordinator(monkeypatch, tmp_path)
    coordinator._completed_runs = {
        "entity_hygiene": datetime.now(UTC) - timedelta(days=3)
    }
    before = datetime.now(UTC)

    coordinator._register_job("entity_hygiene", Mock(), 21600, True)
    coordinator._register_job("database_backup", Mock(), 86400, True)

    delay = timedelta(seconds=settings.AUTOMATION_STARTUP_CATCHUP_DELAY_SECONDS)
    stagger = timedelta(seconds=AutomationCoordinator.OVERDUE_STAGGER_SECONDS)
    overdue = _registered_first_run(coordinator, "entity_hygiene")
    never_run = _registered_first_run(coordinator, "database_backup")
    assert before + delay < overdue < datetime.now(UTC) + delay + 2 * stagger
    assert never_run > overdue
    assert never_run < datetime.now(UTC) + timedelta(hours=1)


async def test_only_a_completed_run_is_recorded(monkeypatch, tmp_path):
    coordinator = _coordinator(monkeypatch, tmp_path)
    coordinator._register_job("database_backup", Mock(), 86400, True)
    coordinator._register_job("integrity_audit", Mock(), 3600, True)

    async def succeed():
        coordinator.telemetry["database_backup"].last_status = "ok"

    async def fail():
        coordinator.telemetry["integrity_audit"].last_status = "error"

    await coordinator._dispatch_job("database_backup", succeed, trigger="interval")
    await coordinator._dispatch_job("integrity_audit", fail, trigger="interval")

    saved = coordinator._load_completed_runs()
    assert "database_backup" in saved
    assert "integrity_audit" not in saved
    coordinator._register_job("integrity_audit", Mock(), 3600, True)
    assert coordinator.telemetry["integrity_audit"].last_status == "error"


async def test_newer_failure_survives_restart_without_moving_the_schedule(
    monkeypatch, tmp_path
):
    from investos.services import automation

    monkeypatch.setattr(automation.AgentActionLogService, "append", Mock())
    first = _coordinator(monkeypatch, tmp_path)
    name = "entity_hygiene"
    previous = datetime.now(UTC) - timedelta(hours=5)
    first._record_run_result(name, previous, "ok", "Previous run succeeded")
    first._register_job(name, Mock(), 21600, True)

    async def fail():
        first._record_job_failure(
            job_name=name,
            error=ValueError("Synthetic cleanup failure"),
            summary="Cleanup could not complete.",
        )

    await first._dispatch_job(name, fail, trigger="manual")

    restarted = _coordinator(monkeypatch, tmp_path)
    restarted._completed_runs = restarted._load_completed_runs()
    restarted._register_job(name, Mock(), 21600, True)
    job = restarted.telemetry[name]
    assert job.last_status == "error"
    assert job.summary == "Cleanup could not complete."
    assert job.last_run_at > previous
    assert _registered_first_run(restarted, name) == previous + timedelta(hours=6)


def test_unreadable_schedule_state_treats_jobs_as_overdue(monkeypatch, tmp_path):
    coordinator = _coordinator(monkeypatch, tmp_path)
    path = coordinator._schedule_state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{not json", encoding="utf-8")

    assert coordinator._load_completed_runs() == {}


def test_status_after_a_restart_shows_the_recorded_last_run(monkeypatch, tmp_path):
    first = _coordinator(monkeypatch, tmp_path)
    finished = datetime.now(UTC) - timedelta(hours=22)
    path = first._schedule_state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "completed_runs": {"database_backup": finished.isoformat()},
                "last_results": {
                    "database_backup": {"status": "ok", "summary": "Saved a backup."}
                },
            }
        ),
        encoding="utf-8",
    )

    restarted = _coordinator(monkeypatch, tmp_path)
    restarted._completed_runs = restarted._load_completed_runs()
    restarted._register_job("database_backup", Mock(), 86400, True)
    restarted._register_job("integrity_audit", Mock(), 3600, True)

    # Before the fix Status read "Not run yet" for a backup that ran 22 hours ago.
    assert restarted.telemetry["database_backup"].last_run_at == finished
    assert restarted.telemetry["database_backup"].summary == "Saved a backup."
    assert restarted.telemetry["integrity_audit"].last_run_at is None


async def test_review_queue_rebuilds_on_its_own_schedule_without_a_model(
    monkeypatch, tmp_path
):
    from contextlib import asynccontextmanager

    from investos.services import automation as module

    coordinator = _coordinator(monkeypatch, tmp_path)
    coordinator._register_job(
        "review_queue_refresh", coordinator._run_review_queue_refresh, 900, True
    )

    calls = []

    class FakeReview:
        def __init__(self, session):
            pass

        async def refresh_queue(self):
            calls.append(True)
            return [object(), object(), object()]

    @asynccontextmanager
    async def fake_session():
        yield Mock()

    monkeypatch.setattr(module, "ReviewService", FakeReview)
    monkeypatch.setattr(module, "async_session_maker", fake_session)
    await coordinator._run_review_queue_refresh()
    telemetry = coordinator.telemetry["review_queue_refresh"]
    assert calls == [True]
    assert telemetry.last_status == "ok" and telemetry.detail == "3 items need review."


async def test_every_registered_job_can_be_run_now(monkeypatch, tmp_path):
    coordinator = _coordinator(monkeypatch, tmp_path)
    ran = []

    async def job():
        ran.append(True)
        coordinator.telemetry["synthetic_job"].last_status = "ok"

    coordinator._register_job("synthetic_job", job, 3600, True)
    monkeypatch.setattr(coordinator, "sync_runtime_jobs", lambda: None)
    await coordinator.run_job("synthetic_job")
    assert ran == [True]

    import pytest

    with pytest.raises(ValueError):
        await coordinator.run_job("not_a_job")


async def test_status_after_a_restart_shows_what_the_last_run_found(
    monkeypatch, tmp_path
):
    first = _coordinator(monkeypatch, tmp_path)
    first._register_job("industry_refresh", Mock(), 86400, True)

    async def succeed():
        first.telemetry["industry_refresh"].last_status = "ok"
        first.telemetry["industry_refresh"].detail = "Checked 500 companies."

    await first._dispatch_job("industry_refresh", succeed, trigger="interval")

    restarted = _coordinator(monkeypatch, tmp_path)
    restarted._completed_runs = restarted._load_completed_runs()
    restarted._register_job("industry_refresh", Mock(), 86400, True)
    restarted._register_job("integrity_audit", Mock(), 3600, True)

    # Before the fix Status showed a blank "idle" beside the last run time.
    job = restarted.telemetry["industry_refresh"]
    assert (job.last_status, job.detail) == ("ok", "Checked 500 companies.")
    assert restarted.telemetry["integrity_audit"].last_status == "idle"


async def test_status_shows_the_sentence_a_job_logged_for_its_run(
    monkeypatch, tmp_path
):
    from investos.services import automation

    monkeypatch.setattr(automation.AgentActionLogService, "append", Mock())
    first = _coordinator(monkeypatch, tmp_path)
    first._register_job("industry_refresh", Mock(), 3600, True)

    async def review():
        first.telemetry["industry_refresh"].last_status = "ok"
        first.telemetry["industry_refresh"].detail = "scanned=500 recorded=115"
        first._log_job_action(
            job_name="industry_refresh",
            status="ok",
            summary="Checked 500 companies and recorded 115 industries.",
        )
        first._log_job_action(
            job_name="industry_refresh",
            status="ok",
            summary="internal bookkeeping",
            visible=False,
        )

    await first._dispatch_job("industry_refresh", review, trigger="interval")
    job = first.telemetry["industry_refresh"]
    assert job.summary == "Checked 500 companies and recorded 115 industries."

    restarted = _coordinator(monkeypatch, tmp_path)
    restarted._completed_runs = restarted._load_completed_runs()
    restarted._register_job("industry_refresh", Mock(), 3600, True)
    assert (
        restarted.telemetry["industry_refresh"].summary
        == "Checked 500 companies and recorded 115 industries."
    )

    async def quiet():
        restarted.telemetry["industry_refresh"].last_status = "ok"

    await restarted._dispatch_job("industry_refresh", quiet, trigger="manual")
    # A run that logs nothing does not keep the previous run's sentence.
    assert restarted.telemetry["industry_refresh"].summary is None
