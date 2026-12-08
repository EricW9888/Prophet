import asyncio
import logging
import time
from pathlib import Path

from investos.core.loop_monitor import LoopMonitor

TESTS = str(Path(__file__).resolve().parent)


def hold_the_loop(seconds: float) -> None:
    time.sleep(seconds)


async def test_blocking_code_is_reported_with_its_line(caplog):
    monitor = LoopMonitor(
        asyncio.get_running_loop(),
        threshold_seconds=0.2,
        interval_seconds=0.02,
        root=TESTS,
    )
    monitor.start()
    try:
        with caplog.at_level(logging.WARNING, logger="investos.core.loop_monitor"):
            hold_the_loop(0.6)
            # The watcher thread counts the stall, then logs it, once the loop
            # answers again. Wait for the log line itself: the count can be
            # visible before the line is written.
            for _ in range(250):
                if "Event loop blocked for" in caplog.text:
                    break
                await asyncio.sleep(0.02)
    finally:
        monitor.stop()

    sites = list(monitor.stalls)
    assert len(sites) == 1
    assert sites[0].startswith("test_loop_monitor.py:")
    assert sites[0].endswith("hold_the_loop")
    assert "Event loop blocked for" in caplog.text
    assert "hold_the_loop" in caplog.text


async def test_awaiting_code_is_not_reported():
    monitor = LoopMonitor(
        asyncio.get_running_loop(),
        threshold_seconds=0.2,
        interval_seconds=0.02,
        root=TESTS,
    )
    monitor.start()
    try:
        for _ in range(10):
            await asyncio.sleep(0.05)
    finally:
        monitor.stop()

    assert not monitor.stalls
