"""Model-written analysis runs isolated, over a read-only snapshot."""

import gzip
from datetime import UTC, datetime
from pathlib import Path

import pytest

from investos.db import async_session_maker
from investos.services import analysis_sandbox
from investos.services.analysis_sandbox import TABLES, AnalysisSandbox


@pytest.fixture
def docker(monkeypatch, tmp_path):
    calls = []

    async def command(*args, timeout):
        calls.append(list(args))
        if args[:2] == ("docker", "run"):
            script = next(a for a in args if a.endswith(":/work/analysis.py:ro"))
            assert Path(script.rsplit(":/work", 1)[0]).read_text() == "print(1)"
            return 0, "1\n"
        return 0, ""

    monkeypatch.setattr(analysis_sandbox, "_command", command)
    monkeypatch.setattr(analysis_sandbox.shutil, "which", lambda name: "docker")

    async def snapshot(self):
        return tmp_path

    monkeypatch.setattr(AnalysisSandbox, "snapshot", snapshot)
    return calls


async def test_analysis_runs_with_every_isolation_control(docker, tmp_path):
    result = await AnalysisSandbox(None).run("print(1)")
    assert result.ok and result.output == "1"
    run = next(call for call in docker if call[:2] == ["docker", "run"])
    joined = " ".join(run)
    for control in (
        "--network none",
        "--read-only",
        "--cap-drop ALL",
        "--security-opt no-new-privileges",
        "--pids-limit 64",
        "--memory 1g --memory-swap 1g",
        "--cpus 2",
        f"{tmp_path}:/data:ro",
    ):
        assert control in joined


async def test_an_analysis_that_runs_too_long_is_stopped(monkeypatch, docker):
    async def slow(*args, timeout):
        docker.append(list(args))
        if args[:2] == ("docker", "run"):
            raise TimeoutError
        return 0, ""

    monkeypatch.setattr(analysis_sandbox, "_command", slow)
    result = await AnalysisSandbox(None).run("print(1)")
    assert not result.ok and "was stopped" in result.reason
    assert any(call[:2] == ["docker", "kill"] for call in docker)


async def test_without_docker_analysis_says_it_cannot_run(monkeypatch):
    monkeypatch.setattr(analysis_sandbox.shutil, "which", lambda name: None)
    result = await AnalysisSandbox(None).run("print(1)")
    assert not result.ok and "Docker is not installed" in result.reason


class FakeMarket:
    async def fetch_chart_series(self, ticker, *, range_value):
        day = datetime(2026, 12, 1, 14, 30, tzinfo=UTC)
        return {"series": [(day, 10.0)], "adjusted_series": [(day, 9.5)]}


@pytest.mark.asyncio(loop_scope="session")
async def test_the_snapshot_exports_every_described_table(monkeypatch, tmp_path):
    monkeypatch.setattr(analysis_sandbox, "snapshot_root", lambda: tmp_path)
    async with async_session_maker() as session:
        sandbox = AnalysisSandbox(session, market_data=FakeMarket())
        folder = await sandbox.snapshot()
        for name in [*TABLES, "prices"]:
            path = folder / f"{name}.csv.gz"
            with gzip.open(path, "rt", encoding="utf-8") as handle:
                assert handle.readline().strip()
        built = (folder / "built_at.txt").read_text(encoding="utf-8")
        # A fresh snapshot is reused rather than rebuilt.
        assert await sandbox.snapshot() == folder
        assert (folder / "built_at.txt").read_text(encoding="utf-8") == built
