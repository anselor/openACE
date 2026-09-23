"""Event waiting with deadlines on top of an injectable clock (FakeClock in tests, reactor in Klipper)."""
from typing import Callable, List, Optional, Protocol

from ..interfaces.types import Event


class Clock(Protocol):
    def now(self) -> float: ...
    def schedule(self, at: float, fn: Callable[[], None]) -> None: ...


class Waiter:
    def __init__(self, predicate: Callable[[Event], bool], op_id: str, scheduler: "Optional[Scheduler]" = None) -> None:
        self.predicate = predicate
        self.op_id = op_id
        self.result = None  # type: Optional[str]
        self.event = None   # type: Optional[Event]
        self._scheduler = scheduler

    def _settle(self, result: str, event: Optional[Event] = None) -> None:
        if self.result is None:
            self.result = result
            self.event = event

    def cancel(self) -> None:
        self._settle("cancelled")
        if self._scheduler is not None:
            self._scheduler._discard(self)


class Scheduler:
    def __init__(self, clock: Clock) -> None:
        self.clock = clock
        self._waiters = []  # type: List[Waiter]

    def wait_for(self, predicate: Callable[[Event], bool], timeout_s: float, op_id: str) -> Waiter:
        w = Waiter(predicate, op_id, self)
        self._waiters.append(w)
        self.clock.schedule(self.clock.now() + timeout_s, lambda: self._timeout(w))
        return w

    def deliver(self, ev: Event) -> None:
        for w in list(self._waiters):
            if w.result is None and w.predicate(ev):
                w._settle("event", ev)
                self._discard(w)
                return

    def cancel_all(self, reason: str) -> None:
        for w in list(self._waiters):
            w.cancel()
        self._waiters.clear()

    def _discard(self, w: Waiter) -> None:
        try:
            self._waiters.remove(w)
        except ValueError:
            pass

    def _timeout(self, w: Waiter) -> None:
        if w.result is None:
            w._settle("timeout")
        self._discard(w)
