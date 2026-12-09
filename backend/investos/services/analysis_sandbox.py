"""A sandbox where a model runs its own analysis over Prophet's data.

Rather than a feature for every question, the model writes Python (pandas,
DuckDB, NumPy, SciPy, statsmodels, scikit-learn) and runs it over a read-only
snapshot of what Prophet stores: holdings, companies, facts, events, claims,
financial metrics, company relationships and daily closes. It sees what the
code prints.

Model-written code never runs inside Prophet. It runs in a Docker container
(sandbox/Dockerfile) with no network, a read-only root filesystem, no Linux
capabilities, no privilege escalation, a non-root user, and CPU, memory,
process and wall-clock limits; the snapshot is mounted read-only and only a
small scratch directory is writable. These are the controls Docker documents
(docs.docker.com/engine/security, `docker container run`), and DuckDB's own
guidance is that untrusted SQL needs exactly this kind of sandbox (securing
DuckDB overview, read 2026-12-08). Each control was checked against the
running Docker engine: network and DNS refused, writes refused outside the
scratch directory, a 2 GB allocation killed under a 512 MB limit, a fork loop
stopped at the process limit.
"""

from __future__ import annotations

import asyncio
import csv
import gzip
import logging
import shutil
import subprocess
import tempfile
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from investos.config import settings

logger = logging.getLogger(__name__)

IMAGE = "prophet-analysis-sandbox:1"
DOCKERFILE_DIR = Path(__file__).resolve().parents[3] / "sandbox"
RUN_SECONDS = 90
OUTPUT_CHARS = 6000
SNAPSHOT_MAX_AGE = timedelta(hours=6)
PRICE_RANGE = "2y"

# What each snapshot file holds, for the model. Kept beside the queries that
# write the files, so the description cannot drift from the data.
TABLES: dict[str, tuple[str, str]] = {
    "holdings": (
        "The portfolio and watchlist: one row per position.",
        """
        SELECT s.ticker, e.name, p.list_type, p.direction, p.quantity,
               p.avg_cost_basis, p.current_price, p.market_value, p.weight_pct
        FROM positions p
        JOIN securities s ON s.id = p.security_id
        JOIN entities e ON e.id = s.entity_id
        """,
    ),
    "companies": (
        "Every company and organisation Prophet knows, with its ticker if listed.",
        """
        SELECT e.id AS entity_id, e.name, e.entity_type, e.sector, e.industry,
               e.country, s.ticker
        FROM entities e
        LEFT JOIN securities s ON s.entity_id = e.id AND s.is_active
        """,
    ),
    "facts": (
        "Statements read from sources, each about one company (entity_id).",
        """
        SELECT f.id AS fact_id, ed.target_id AS entity_id, f.statement,
               f.fact_type, f.event_time, f.public_time, f.importance
        FROM facts f
        JOIN edges ed ON ed.source_type = 'fact' AND ed.source_id = f.id
             AND ed.target_type = 'entity' AND ed.relationship_type = 'supports'
        WHERE NOT f.is_deprecated
        """,
    ),
    "events": (
        "Dated events, each mentioning one company (entity_id).",
        """
        SELECT ev.id AS event_id, ed.target_id AS entity_id, ev.title,
               ev.event_type, ev.event_time, ev.public_time, ev.importance
        FROM events ev
        JOIN edges ed ON ed.source_type = 'event' AND ed.source_id = ev.id
             AND ed.target_type = 'entity' AND ed.relationship_type = 'mentions'
        WHERE NOT ev.is_deprecated
        """,
    ),
    "claims": (
        "Claims made by someone (claimant), about one company (entity_id).",
        """
        SELECT c.id AS claim_id, ed.target_id AS entity_id, c.statement,
               c.claim_type, c.claimant, c.sentiment, c.public_time
        FROM claims c
        JOIN edges ed ON ed.source_type = 'claim' AND ed.source_id = c.id
             AND ed.target_type = 'entity' AND ed.relationship_type = 'supports'
        """,
    ),
    "metrics": (
        "Reported financial metrics: one value per company, metric and period.",
        """
        SELECT entity_id, ticker, metric_name, metric_family, numeric_value,
               unit, currency, period_label, fiscal_year, fiscal_quarter, as_of
        FROM fundamental_metrics
        WHERE numeric_value IS NOT NULL
        """,
    ),
    "relationships": (
        "Links between companies (source affects, depends on, competes with... target).",
        """
        SELECT source_id AS source_entity_id, target_id AS target_entity_id,
               relationship_type, confidence
        FROM edges
        WHERE source_type = 'entity' AND target_type = 'entity'
        """,
    ),
}
PRICES_DESCRIPTION = (
    "Daily closes for held and watched tickers over two years: "
    "ticker, date, close, adjusted_close."
)


def snapshot_root() -> Path:
    return Path(settings.STORAGE_DIR) / "_system" / "analysis_snapshot"


def data_description() -> str:
    """The files the model can read, for its prompt."""
    lines = [f"/data/{name}.csv.gz: {about}" for name, (about, _) in TABLES.items()]
    lines.append(f"/data/prices.csv.gz: {PRICES_DESCRIPTION}")
    return "\n".join(lines)


@dataclass
class RunResult:
    ok: bool
    output: str
    reason: str


async def _command(*args: str, timeout: float) -> tuple[int, str]:
    """Run a Docker command in a worker thread.

    Prophet's server runs on a selector event loop (scripts/prophet.py), which
    on Windows cannot start subprocesses itself. A timeout raises TimeoutError
    after the command is killed; a container it started keeps running until
    `docker kill`, which the caller sends."""

    def run() -> tuple[int, str]:
        try:
            done = subprocess.run(
                list(args),
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                timeout=timeout,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise TimeoutError(f"{args[0]} {args[1]} ran past {timeout} s") from exc
        return done.returncode, done.stdout.decode("utf-8", "replace")

    return await asyncio.to_thread(run)


class AnalysisSandbox:
    def __init__(self, session: AsyncSession, *, market_data=None):
        self.session = session
        self._market_data = market_data

    async def available(self) -> tuple[bool, str]:
        """Whether Docker runs and the image exists, building it if needed."""
        if shutil.which("docker") is None:
            return False, "Docker is not installed, so analysis cannot run."
        try:
            code, _ = await _command("docker", "image", "inspect", IMAGE, timeout=30)
            if code == 0:
                return True, "ready"
            code, out = await _command(
                "docker", "build", "-q", "-t", IMAGE, str(DOCKERFILE_DIR), timeout=900
            )
        except (TimeoutError, OSError) as exc:
            logger.warning("Analysis sandbox unavailable: %s", exc)
            return False, "Docker did not answer, so analysis cannot run."
        if code != 0:
            logger.warning("Analysis sandbox image failed to build: %s", out[-800:])
            return False, "The analysis environment could not be prepared."
        return True, "ready"

    async def snapshot(self) -> Path:
        """The current read-only data snapshot, rebuilt when older than 6 hours."""
        root = snapshot_root()
        current = root / "current"
        stamp = current / "built_at.txt"
        if stamp.exists():
            built = datetime.fromisoformat(stamp.read_text(encoding="utf-8").strip())
            if datetime.now(UTC) - built < SNAPSHOT_MAX_AGE:
                return current
        building = root / f"building-{uuid.uuid4().hex}"
        building.mkdir(parents=True)
        try:
            for name, (_, query) in TABLES.items():
                result = await self.session.execute(text(query))
                _write_csv(building / f"{name}.csv.gz", result.keys(), result)
            await self._write_prices(building / "prices.csv.gz")
            (building / "built_at.txt").write_text(
                datetime.now(UTC).isoformat(), encoding="utf-8"
            )
            if current.exists():
                shutil.rmtree(current)
            building.rename(current)
        finally:
            if building.exists():
                shutil.rmtree(building, ignore_errors=True)
        return current

    async def _write_prices(self, path: Path) -> None:
        from investos.services.market_data import MarketDataService

        tickers = [
            row[0]
            for row in await self.session.execute(
                text(
                    "SELECT DISTINCT s.ticker FROM positions p "
                    "JOIN securities s ON s.id = p.security_id "
                    "WHERE s.ticker IS NOT NULL"
                )
            )
        ]
        market = self._market_data or MarketDataService(self.session)
        rows: list[tuple] = []
        for ticker in tickers:
            try:
                chart = await market.fetch_chart_series(ticker, range_value=PRICE_RANGE)
            except Exception as exc:
                # One missing series leaves the rest usable; the gap is logged.
                logger.warning(
                    "No price series for %s in the snapshot: %s", ticker, exc
                )
                continue
            adjusted = dict(chart.get("adjusted_series") or [])
            for when, close in chart.get("series") or []:
                rows.append(
                    (ticker, when.date().isoformat(), close, adjusted.get(when))
                )
        _write_csv(path, ["ticker", "date", "close", "adjusted_close"], rows)

    async def run(self, code: str) -> RunResult:
        ready, reason = await self.available()
        if not ready:
            return RunResult(False, "", reason)
        data = await self.snapshot()
        name = f"prophet-analysis-{uuid.uuid4().hex[:12]}"
        with tempfile.TemporaryDirectory(prefix="prophet-analysis-") as work:
            script = Path(work) / "analysis.py"
            script.write_text(code, encoding="utf-8")
            args = [
                "docker", "run", "--rm", "--name", name,
                "--network", "none",
                "--read-only",
                "--cap-drop", "ALL",
                "--security-opt", "no-new-privileges",
                "--pids-limit", "64",
                "--memory", "1g", "--memory-swap", "1g",
                "--cpus", "2",
                # The only writable place: in memory, inside the container.
                "--tmpfs", "/scratch:rw,noexec,nosuid,size=256m",
                "-e", "TMPDIR=/scratch",
                "-v", f"{data}:/data:ro",
                "-v", f"{script}:/work/analysis.py:ro",
                IMAGE, "python", "/work/analysis.py",
            ]  # fmt: skip
            try:
                code_, out = await _command(*args, timeout=RUN_SECONDS)
            except TimeoutError:
                try:
                    await _command("docker", "kill", name, timeout=30)
                except (TimeoutError, OSError) as exc:
                    logger.warning(
                        "Could not stop analysis container %s: %s", name, exc
                    )
                return RunResult(
                    False,
                    "",
                    f"The analysis ran past {RUN_SECONDS} seconds and was stopped.",
                )
        output = out.strip()
        if len(output) > OUTPUT_CHARS:
            output = output[:OUTPUT_CHARS] + "\n[output cut]"
        if code_ == 137:
            return RunResult(
                False, output, "The analysis used more than 1 GB of memory."
            )
        if code_ != 0:
            return RunResult(False, output, "The analysis stopped with an error.")
        return RunResult(True, output, "Ran.")


def _write_csv(path: Path, columns, rows) -> None:
    with gzip.open(path, "wt", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(list(columns))
        for row in rows:
            writer.writerow([_cell(value) for value in row])


def _cell(value: Any) -> Any:
    if isinstance(value, datetime):
        return value.isoformat()
    return value
