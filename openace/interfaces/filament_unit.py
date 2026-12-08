"""The unit contracts (docs/design/2026-09-28-unit-contract.md).

`FilamentUnit` is what the coordinator drives: motion, stops and evidence. `UnitDriver` adds the
connection lifecycle and polling the binding's runtime uses on a driver. `ManagedUnit` is that runtime:
discovery, open and reopen, replacement acceptance and description. The ACE drivers implement
`UnitDriver`; the test simulator implements `FilamentUnit`.

Every optional behaviour is declared in `UnitCapabilities`. Every implementation provides every method;
one whose capability is not declared returns `OpResult(False, op_id, UNSUPPORTED)`.
"""
from typing import Any, Callable, Dict, List, Optional, Protocol

from .types import BurstWindowResult, Event, OpResult, StopStatus, UnitCapabilities, UnitSnapshot


class FilamentUnit(Protocol):
    unit_id: str

    def capabilities(self) -> UnitCapabilities: ...
    def snapshot(self) -> UnitSnapshot: ...
    def subscribe(self, callback: Callable[[Event], None]) -> None: ...

    # Motion. Completion events carry `data["observation"]`, an Observation of this operation.
    # `speed_mm_s` needs `capabilities().speeds`.
    def feed(self, slot: int, length_mm: int, timeout_s: float, op_id: str,
             speed_mm_s: Optional[int] = None) -> OpResult: ...
    def retract(self, slot: int, length_mm: int, timeout_s: float, op_id: str,
                speed_mm_s: Optional[int] = None) -> OpResult: ...
    def assist(self, slot: int, on: bool, op_id: str, direction: str = "feed",
               purpose: Optional[str] = None) -> OpResult: ...
    def cancel_pending(self, op_id: str) -> int: ...   # how many queued requests it withdrew

    # Stops.
    def stop(self, slot: int, op_id: str) -> OpResult: ...
    def stop_status(self, slot: int, op_id: str) -> StopStatus: ...
    # Slots whose motion is not known to have ended: an unconfirmed stop, or a move that may have run
    # and was never seen to finish (MOTION_FAULT `failure_class` POSSIBLY_EXECUTED). Held before the
    # fault is emitted; cleared only by a confirmed stop on that slot. No motion is admitted meanwhile.
    def stop_obligations(self) -> List[int]: ...
    def begin_emergency_stops(self, slots: List[int]) -> Dict[int, str]: ...

    # Capability-gated operations.
    # `recover_error` clears a latched slot error and completes with MOTION_DONE (carrying an
    # Observation) or MOTION_FAULT under `op_id`. A unit that does not declare `recovers_errors` leaves
    # an error when it is stopped: the stop is its recovery.
    def recover_error(self, slot: int, op_id: str) -> OpResult: ...     # capabilities().recovers_errors
    def unload_to_park(self, slot: int, op_id: str) -> OpResult: ...    # capabilities().park.native_unload

    # Burst-local assist counter sampling. Capability: `counter_sampling.assist_bursts`.
    def begin_assist_window(self, slot: int, assist_op_id: str, window_id: str,
                            direction: str, interval_s: float,
                            on_ready: Callable[[bool, str], None]) -> OpResult: ...
    def finish_assist_window(self, window_id: str, settle_s: float, required_mm: float,
                             on_done: Callable[[BurstWindowResult], None]) -> OpResult: ...
    def cancel_assist_window(self, window_id: str, reason: str) -> None: ...

    # Dryer, where the unit has one that can be controlled: `dryer_status()["supported"]` says so.
    # `set_dryer(0, 0, ...)` stops it. A unit never rotates a spool on its own account while drying.
    def dryer_status(self) -> Dict[str, Any]: ...
    def feed_regardless(self, slot: int, length_mm: int, timeout_s: float, op_id: str,
                        speed_mm_s: Optional[int] = None) -> OpResult:
        """`capabilities().feeds_unflagged`: a tracked, measured feed whatever the slot's filament flag says
        (OPENACE_UNIT_FEED). Completion and stop as `feed`."""
        ...

    def watch_spent_slot(self, slot: int) -> None:
        """The spool in `slot` ran out while feeding a printing head: watch for the unit ITSELF letting
        go of the tail, and push it clear of the feeder then. Any stop or move openACE makes on the slot
        first ends the watch; a stop may leave the tail held (`holds_tail`)."""
        ...

    def holds_tail(self, slot: int) -> bool:
        """Side-effect free: openACE stopped `slot` while the unit was still feeding a spent spool, in
        this session, and the tail has not been released yet. False for units without this behaviour."""
        ...

    def release_held_tail(self, slot: int, timeout_s: float, op_id: str) -> OpResult:
        """Push a held tail clear: one tracked feed of the unit's worst-case tail length (completion and
        stop as `feed`). Refused (ok=False) when nothing is held, so a caller's waiter never waits on it."""
        ...

    def set_dryer(self, temperature_c: int, duration_minutes: int,
                  on_done: Callable[[Dict[str, Any]], None]) -> OpResult: ...

    # Plain, JSON-safe data for status and logs. Never read by core logic.
    def diagnostics(self) -> Dict[str, Any]: ...


class UnitDriver(FilamentUnit, Protocol):
    def open(self, on_done: Callable[[Any], None]) -> None: ...
    def close(self, reason: str = "closed") -> None: ...
    def poll(self) -> None: ...
    def next_poll_interval(self) -> float: ...
    def has_active_operation(self) -> bool: ...
    def on_connection(self, event: Any) -> None: ...
    # Advance stop delivery (the ACE2 follow-up) with no G-code and no status read: safe in a shutdown.
    def service_stops(self) -> None: ...
    # Read-only diagnostic: the device's current per-slot feed counters, `on_done(rows, error)`.
    def read_feed_counters(self, on_done: Callable[[Any, str], None]) -> None: ...
    # A reading that changes while the slot's filament is moving and holds still when it is not,
    # `on_done(reading_or_None)`. Only compared for equality; None = this unit cannot say.
    def feed_progress(self, slot: int, on_done: Callable[[Any], None]) -> None: ...
    # Called when the driver admits work that needs prompt polling. Replaces `activity_callback =`.
    def set_activity_listener(self, listener: Optional[Callable[[], None]]) -> None: ...
    # Diagnostic sensor log for hardware run H1 (DRY-02): one at most, never saved, moves and heats
    # nothing. Records go to `sink(record)` (JSON-safe dicts); the end is reported once through
    # `on_end(reason, samples)`. Refused in words (with `label`) for a unit that reports no humidity.
    def start_sensor_log(self, label: str, interval_s: int, minutes: int,
                         sink: Callable[[Dict[str, Any]], None], on_end: Callable[[str, int], None],
                         wall: Callable[[], float]) -> OpResult: ...
    def stop_sensor_log(self, reason: str = "stopped") -> bool: ...   # False when none runs
    def sensor_log_running(self) -> bool: ...


class ManagedUnit(Protocol):
    driver: Optional[UnitDriver]

    def open(self, on_done: Callable[..., None], marshal: Any = None, port_factory: Any = None,
             candidate: Any = None) -> None: ...
    def close(self, reason: str = "klippy:disconnect") -> None: ...
    def describe(self) -> Dict[str, Any]: ...
