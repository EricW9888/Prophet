"""Replay discovery on past dates, and score the ideas it would have proposed.

    replay_discovery.py run --database NAME --date 2026-11-20 [--date ...]
        --out DIR [--ticker T ...] [--connection NAME] [--hide-names]
    replay_discovery.py score --database NAME --out DIR
        [--training-cutoff MODEL=YYYY-MM-DD ...]

``run`` writes one receipt per date into a new directory: the packet as it
stood on that date, its hash, the model's answer, who answered, and the
prediction. ``score`` adds each prediction's settled outcome against the
configured benchmark, once due, and prints results by horizon.

``--database`` names a disposable copy, for example the newest backup restored
with ``createdb`` and ``pg_restore``; the running instance's own database is
refused. The replay reads in a read-only transaction either way. Model calls
are recorded in that copy's model-call record, and provider cooldowns go to a
temporary file, so the running instance's routing is unchanged.

``--hide-names`` replaces company, product, brand, fund and person names in
the packet with placeholders before the model reads it, and keeps the key in
the receipt. Hiding uses the names and aliases in Prophet's records, so a name
the records do not hold stays visible. ``score`` reports runs with names
shown and hidden apart, so the two can be compared.

A bare date means the start of that day in UTC: what was known by then.
"""

import argparse
import asyncio
import json
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parents[1]


def parse_when(value: str) -> datetime:
    moment = datetime.fromisoformat(value)
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def point_at_copy(name: str) -> None:
    """Read the instance's database name, refuse it, then use the copy. The
    engine is built from these settings when ``investos.db`` is imported,
    which happens only after this."""
    sys.path.insert(0, str(REPO_ROOT / "backend"))
    from investos.config import settings

    if name == settings.POSTGRES_DB:
        raise SystemExit(
            f"{name} is the running instance's database. Restore a copy and "
            "name that instead."
        )
    settings.POSTGRES_DB = name


def arguments(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("run", "score"):
        command = sub.add_parser(name)
        command.add_argument("--database", required=True)
        command.add_argument("--out", required=True, type=Path)
    run = sub.choices["run"]
    run.add_argument("--date", action="append", required=True, type=parse_when)
    run.add_argument(
        "--ticker",
        action="append",
        default=[],
        help="Companies in focus, as an opportunity scan; repeat for several",
    )
    run.add_argument(
        "--connection",
        help="Only this connection from Settings, with no fallback",
    )
    run.add_argument(
        "--hide-names",
        action="store_true",
        help="Replace company, product and person names with placeholders",
    )
    score = sub.choices["score"]
    score.add_argument(
        "--training-cutoff",
        action="append",
        default=[],
        help="MODEL=YYYY-MM-DD, the model's stated training cutoff",
    )
    return parser.parse_args(argv)


async def run(args) -> None:
    from sqlalchemy import select

    from investos.core import llm
    from investos.core.provider_health import ProviderHealthStore
    from investos.db import async_session_maker
    from investos.models.entity import Security
    from investos.services.discovery_replay import name_key, replay
    from investos.services.runtime_settings import RuntimeSettingsStore

    if args.out.exists():
        raise SystemExit("Choose a new output directory; earlier receipts are kept.")
    args.out.mkdir(parents=True)
    benchmark = RuntimeSettingsStore.load().portfolio.default_benchmark_ticker
    if args.connection:
        llm.chosen_route.set(args.connection)
    with tempfile.TemporaryDirectory() as scratch:
        health = Path(scratch) / "provider_health.json"
        snapshot = ProviderHealthStore._read()
        isolation = [
            patch.object(ProviderHealthStore, "_path", staticmethod(lambda: health))
        ]
        if args.connection:
            isolation.append(
                patch.object(llm, "_failover_connections", lambda *a, **k: [])
            )
        for item in isolation:
            item.start()
        try:
            ProviderHealthStore._write(snapshot)
            names = None
            if args.hide_names:
                async with async_session_maker() as session:
                    names = await name_key(session)
                    await session.rollback()
            for when in sorted(args.date):
                async with async_session_maker() as session:
                    ids = (
                        list(
                            (
                                await session.scalars(
                                    select(Security.id).where(
                                        Security.ticker.in_(
                                            [t.upper() for t in args.ticker]
                                        )
                                    )
                                )
                            ).all()
                        )
                        if args.ticker
                        else None
                    )
                    receipt = await replay(
                        session,
                        when,
                        benchmark_ticker=benchmark,
                        security_ids=ids,
                        focus_tickers=args.ticker or None,
                        names=names,
                    )
                    await session.rollback()
                path = args.out / f"{when.strftime('%Y%m%dT%H%M%SZ')}.json"
                path.write_text(
                    json.dumps(receipt, indent=2, default=str), encoding="utf-8"
                )
                print(
                    when.isoformat(),
                    receipt["packet_sha256"][:12],
                    (receipt["answered_by"] or {}).get("model"),
                    receipt["prediction"] or receipt["declined_because"],
                )
        finally:
            for item in isolation:
                item.stop()


async def score(args) -> None:
    from investos.db import async_session_maker
    from investos.services.discovery_replay import score as score_one
    from investos.services.discovery_replay import summarize
    from investos.services.market_data import MarketDataService

    cutoffs = {}
    for item in args.training_cutoff:
        model, _, day = item.partition("=")
        cutoffs[model] = parse_when(day)
    receipts = []
    now = datetime.now(UTC)
    for path in sorted(args.out.glob("*.json")):
        receipt = json.loads(path.read_text(encoding="utf-8"))
        if (receipt.get("outcome") or {}).get("status") != "evaluated":
            async with async_session_maker() as session:
                receipt["outcome"] = await score_one(
                    receipt, MarketDataService(session), as_of=now
                )
                await session.rollback()
            path.write_text(json.dumps(receipt, indent=2, default=str), "utf-8")
        receipts.append(receipt)
    for row in summarize(receipts, training_cutoffs=cutoffs):
        print(json.dumps(row))


def main(argv=None) -> int:
    args = arguments(argv)
    point_at_copy(args.database)
    asyncio.run(run(args) if args.command == "run" else score(args))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
