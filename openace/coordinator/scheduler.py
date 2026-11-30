"""Event waiting with deadlines on top of an injectable clock (FakeClock in tests, reactor in Klipper)."""
from typing import Callable, List, Optional, Protocol

from ..interfaces.types import Event


class WaitPurpose:
    NORMAL = "normal"
    STOP = "stop"
    RECOVERY = "recovery"


class Clock(Protocol):
    def now(self) -> float: ...
    def schedule(self, at: float, fn: Callable[[], None]) -> None: ...


class Waiter:
    def __init__(self, predicate: Callable[[Event], bool], correlation_id: str,
                 scheduler: "Optional[Scheduler]" = None, operation_id: Optional[str] = None,
                 purpose: str = WaitPurpose.NORMAL) -> None:
        self.predicate = predicate
        self.correlation_id = correlation_id
        self.operation_id = operation_id or correlation_id
        self.purpose = purpose
        # Compatibility until every workflow distinguishes its operation from its submission id.
        self.op_id = correlation_id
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

    def wait_for(self, predicate: Callable[[Event], bool], timeout_s: float, correlation_id: str,
                 operation_id: Optional[str] = None, purpose: str = WaitPurpose.NORMAL) -> Waiter:
        w = Waiter(predicate, correlation_id, self, operation_id, purpose)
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

    def cancel_unless(self, reason: str, keep) -> None:
        """Cancel every wait except those `keep(waiter)` says survive."""
        for w in list(self._waiters):
            if keep(w):
                continue
            w.cancel()

    def cancel_operation(self, operation_id: str) -> None:
        """Cancel ordinary waits owned by one workflow, never safety/recovery waits."""
        for waiter in list(self._waiters):
            if waiter.purpose != WaitPurpose.NORMAL:
                continue
            if (waiter.operation_id == operation_id
                    or waiter.operation_id.startswith(operation_id + ":")):
                waiter.cancel()

    def _discard(self, w: Waiter) -> None:
        try:
            self._waiters.remove(w)
        except ValueError:
            pass

    def _timeout(self, w: Waiter) -> None:
        if w.result is None:
            w._settle("timeout")
        self._discard(w)
