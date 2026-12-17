"""The thread that calls the poll step of discovery every few seconds. The step itself decides, by the clock and
``discovery.poll_s``, whether a cycle is due, so the thread knows nothing about heads or projects."""
from __future__ import annotations

import logging
import threading
from collections.abc import Callable

log = logging.getLogger("rules")


class BranchPollerThread:
    def __init__(self, step: Callable[[], object], tick_s: float = 5.0):
        self._step, self._tick = step, tick_s
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, name="discovery-poller", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=10)

    def _loop(self) -> None:
        while not self._stop.wait(self._tick):
            try:
                self._step()
            except Exception:  # one bad cycle must not end the polling
                log.exception("discovery poll cycle failed")
