"""Notice when this machine's clock jumps.

The lab tells "healthy" from "broken" by the time written on each log line. If the clock is
stepped while a scenario runs (seen on WSL, 2026-12-05), lines land in the wrong half and
the data is worthless. A steady clock is never stepped, so the difference between the two
should stay the same.
"""

import threading
import time

JUMP = 0.05  # seconds; smaller differences are ordinary noise
EVERY = 0.02  # how often to look


class ClockWatch:
    """Use as `with ClockWatch() as watch:` and read watch.jumps afterwards."""

    def __init__(self, wall=time.time, steady=time.monotonic) -> None:
        self.wall, self.steady = wall, steady
        self.jumps: list[float] = []  # seconds; negative means the clock went back
        self._last: float | None = None
        self._done = threading.Event()
        self._thread = threading.Thread(target=self._watch, daemon=True)

    def look(self) -> None:
        before = self.steady()
        wall = self.wall()
        after = self.steady()
        if after - before > JUMP / 2:  # interrupted between the readings: not comparable
            return
        difference = wall - after
        if self._last is not None and abs(difference - self._last) > JUMP:
            self.jumps.append(round(difference - self._last, 3))
        self._last = difference

    def _watch(self) -> None:
        while not self._done.wait(EVERY):
            self.look()

    def __enter__(self):
        self.look()
        self._thread.start()
        return self

    def __exit__(self, *error) -> None:
        self._done.set()
        self._thread.join()
        self.look()  # a jump after the last look
