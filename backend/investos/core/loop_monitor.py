"""Report code that blocks the event loop.

Every request and background job shares one asyncio event loop. Code that
runs for a long time without awaiting (parsing a large document, computing
over many rows, a synchronous network call) holds the loop, so every page
waits behind it. asyncio's own slow-callback warning needs debug mode, which
slows everything down; this watcher is the lighter form used by tools such as
aiodebug. A thread asks the loop for a heartbeat. When the loop misses it for
longer than the threshold, the thread reads where the loop's thread is and
logs that line once per place per interval, with how long the loop was held.
"""

from __future__ import annotations

import asyncio
import logging
import sys
import threading
import time
import traceback
from collections import Counter
from pathlib import Path

logger = logging.getLogger(__name__)

PACKAGE_ROOT = str(Path(__file__).resolve().parents[1])


def blocking_site(frame, root: str = PACKAGE_ROOT) -> tuple[str, list[str]]:
    """The innermost Prophet line in a stack, and the stack's Prophet lines.

    The innermost line of the package names the code to change, even when a
    library below it does the work.
    """
    entries = traceback.extract_stack(frame)
    own = [entry for entry in entries if entry.filename.startswith(root)]
    lines = [
        f"{Path(entry.filename).relative_to(root).as_posix()}:{entry.lineno} {entry.name}"
        for entry in own
    ]
    if lines:
        return lines[-1], lines[-6:]
    last = entries[-1] if entries else None
    site = (
        f"{Path(last.filename).name}:{last.lineno} {last.name}" if last else "unknown"
    )
    return site, [site]


class LoopMonitor:
    def __init__(
        self,
        loop: asyncio.AbstractEventLoop,
        *,
        threshold_seconds: float = 0.5,
        interval_seconds: float = 0.1,
        repeat_after_seconds: float = 600.0,
        root: str = PACKAGE_ROOT,
    ) -> None:
        self.loop = loop
        self.threshold = threshold_seconds
        self.interval = interval_seconds
        self.repeat_after = repeat_after_seconds
        self.root = root
        self.stalls: Counter[str] = Counter()
        self._last_beat = time.monotonic()
        self._reported: dict[str, float] = {}
        self._stacks: dict[str, list[str]] = {}
        self._loop_thread_id: int | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        self._loop_thread_id = threading.get_ident()
        self._last_beat = time.monotonic()
        self._thread = threading.Thread(
            target=self._watch, name="event-loop-monitor", daemon=True
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _beat(self) -> None:
        self._last_beat = time.monotonic()

    def _watch(self) -> None:
        stalled_since: float | None = None
        site_for_stall: str | None = None
        while not self._stop.wait(self.interval):
            try:
                self.loop.call_soon_threadsafe(self._beat)
            except RuntimeError:
                return  # the loop is closed
            held = time.monotonic() - self._last_beat
            if held < self.threshold:
                if stalled_since is not None and site_for_stall is not None:
                    self._report(site_for_stall, time.monotonic() - stalled_since)
                stalled_since = None
                site_for_stall = None
                continue
            if stalled_since is None:
                stalled_since = self._last_beat
                frame = sys._current_frames().get(self._loop_thread_id or 0)
                if frame is not None:
                    site, stack = blocking_site(frame, self.root)
                    site_for_stall = site
                    self._stacks[site] = stack

    def _report(self, site: str, held_seconds: float) -> None:
        self.stalls[site] += 1
        now = time.monotonic()
        if now - self._reported.get(site, -self.repeat_after) < self.repeat_after:
            return
        self._reported[site] = now
        logger.warning(
            "Event loop blocked for %.1fs at %s (%s times since start). Stack: %s",
            held_seconds,
            site,
            self.stalls[site],
            " <- ".join(reversed(self._stacks.get(site, [site]))),
        )


def start_loop_monitor() -> LoopMonitor:
    monitor = LoopMonitor(asyncio.get_running_loop())
    monitor.start()
    return monitor
