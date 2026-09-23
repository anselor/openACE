"""A controllable virtual clock for the in-process simulators.

Scheduled callbacks fire in time order as the clock is advanced; this is
what lets tests exercise timing-dependent behavior (feed completion, heater
ramps, ...) deterministically without real delays.
"""
import heapq
from typing import Callable, List, Tuple


class FakeClock:
    def __init__(self) -> None:
        self._t = 0.0
        self._q = []  # type: List[Tuple[float, int, Callable[[], None]]]
        self._n = 0

    def now(self) -> float:
        return self._t

    def schedule(self, at: float, fn: Callable[[], None]) -> None:
        self._n += 1
        heapq.heappush(self._q, (at, self._n, fn))

    def advance(self, seconds: float) -> None:
        target = self._t + seconds
        while self._q and self._q[0][0] <= target:
            at, _, fn = heapq.heappop(self._q)
            self._t = max(self._t, at)
            fn()
        self._t = max(self._t, target)
