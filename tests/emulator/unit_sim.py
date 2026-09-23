"""In-process simulator implementing the FilamentUnit protocol for tests.

Test controls (insert/remove/set_fault/disconnect/reconnect/link_printer,
plus filament_reaches_head_at_mm) drive scenarios; production coordinator
code only ever calls the FilamentUnit protocol surface.
"""
from typing import Callable, Dict, List, Optional, Tuple

from openace.interfaces.types import (Event, EventKind, OpResult, SlotSnapshot, UnitCapabilities, UnitSnapshot)
from openace.model.loaded import FilamentIdentity
from .clock import FakeClock


class UnitSim:
    def __init__(self, unit_id: str, clock: FakeClock, caps: UnitCapabilities, feed_rate_mm_s: float = 50.0) -> None:
        self.unit_id = unit_id
        self._clock = clock
        self._caps = caps
        self._rate = feed_rate_mm_s
        self._session = 1
        self._seq = 0
        self._connected = True
        self._subs = []  # type: List[Callable[[Event], None]]
        self._present = {i: None for i in range(caps.slots)}  # type: Dict[int, Optional[FilamentIdentity]]
        self._motion = {i: "idle" for i in range(caps.slots)}
        self._faults = {}  # type: Dict[int, str]
        self._active_op = {}  # type: Dict[int, str]
        self._last_kind = {}  # type: Dict[int, str]
        self.filament_reaches_head_at_mm = {}  # type: Dict[int, int]
        self.calls = []  # type: List[Tuple[str, int, str]]   # (method, slot, op_id) for assertions
        self.moves = []  # type: List[Tuple[str, int, int, str]]   # (kind, slot, length_mm, op_id) as commanded
        self._printer = None
        self._slot_to_head = {}  # type: Dict[int, str]

    # --- test controls ---
    def insert(self, slot: int, identity: FilamentIdentity) -> None:
        self._present[slot] = identity
        self._emit(EventKind.SLOT_INSERTED, None, {"slot": slot})

    def remove(self, slot: int) -> None:
        self._present[slot] = None
        self._emit(EventKind.SLOT_REMOVED, None, {"slot": slot})

    def set_fault(self, slot: int, msg: str) -> None:
        self._faults[slot] = msg

    def disconnect(self) -> None:
        self._connected = False
        self._emit(EventKind.CONNECTION_LOST, None, {})

    def reconnect(self) -> None:
        self._session += 1
        self._connected = True
        self._emit(EventKind.CONNECTION_RESTORED, None, {})

    def link_printer(self, printer, slot_to_head: Dict[int, str]) -> None:
        self._printer = printer
        self._slot_to_head = dict(slot_to_head)

    # --- FilamentUnit ---
    def capabilities(self) -> UnitCapabilities:
        return self._caps

    def snapshot(self) -> UnitSnapshot:
        slots = [SlotSnapshot(i, self._present[i] is not None, self._present[i] is not None,
                               self._motion[i], self._present[i]) for i in range(self._caps.slots)]
        return UnitSnapshot(self.unit_id, self._session, self._seq, self._connected, slots, None)

    def feed(self, slot: int, length_mm: int, timeout_s: float, op_id: str) -> OpResult:
        return self._move(slot, length_mm, timeout_s, op_id, "feeding")

    def retract(self, slot: int, length_mm: int, timeout_s: float, op_id: str) -> OpResult:
        return self._move(slot, length_mm, timeout_s, op_id, "retracting")

    def stop(self, slot: int, op_id: str) -> OpResult:
        self.calls.append(("stop", slot, op_id))
        if not self._connected:
            return OpResult(False, op_id, "disconnected")
        self._motion[slot] = "idle"
        self._active_op.pop(slot, None)
        self._emit(EventKind.MOTION_STOPPED, op_id, {"slot": slot})
        return OpResult(True, op_id)

    def assist(self, slot: int, on: bool, op_id: str, direction: str = "feed") -> OpResult:
        self.calls.append((("rollback_assist_on" if direction == "rollback" else "assist_on") if on else "assist_off", slot, op_id))
        if not self._connected:
            return OpResult(False, op_id, "disconnected")
        self._motion[slot] = "assisting" if on else "idle"
        if on:
            self._emit(EventKind.ASSIST_READY, op_id, {"slot": slot})
        else:
            self._emit(EventKind.MOTION_STOPPED, op_id, {"slot": slot})
        return OpResult(True, op_id)

    def subscribe(self, callback: Callable[[Event], None]) -> None:
        self._subs.append(callback)

    # --- internals ---
    def _move(self, slot: int, length_mm: int, timeout_s: float, op_id: str, kind: str) -> OpResult:
        self.calls.append(("feed" if kind == "feeding" else "retract", slot, op_id))
        self.moves.append(("feed" if kind == "feeding" else "retract", slot, length_mm, op_id))
        if not self._connected:
            return OpResult(False, op_id, "disconnected")
        if self._present[slot] is None:
            return OpResult(False, op_id, "slot %d empty" % slot)
        self._motion[slot] = kind
        self._active_op[slot] = op_id
        self._last_kind[slot] = kind
        session = self._session
        if slot in self._faults:
            reason = self._faults[slot]
            self._clock.schedule(self._clock.now() + 0.1, lambda: self._fault(slot, op_id, session, reason))
            return OpResult(True, op_id)
        reach = self.filament_reaches_head_at_mm.get(slot)
        if kind == "feeding" and reach is not None and reach < length_mm and self._printer is not None:
            head = self._slot_to_head.get(slot)
            self._clock.schedule(
                self._clock.now() + reach / self._rate,
                lambda: self._printer.set_sensor(head, True) if self._motion[slot] == "feeding" else None)
        self._clock.schedule(self._clock.now() + min(length_mm / self._rate, timeout_s),
                              lambda: self._done(slot, op_id, session, length_mm / self._rate > timeout_s))
        return OpResult(True, op_id)

    def _done(self, slot: int, op_id: str, session: int, timed_out: bool) -> None:
        if session != self._session or self._active_op.get(slot) != op_id:
            return
        if self._motion[slot] not in ("feeding", "retracting"):
            return
        self._motion[slot] = "idle"
        self._active_op.pop(slot, None)
        if self._last_kind.get(slot) == "retracting" and self._printer is not None and slot in self._slot_to_head:
            self._printer.set_sensor(self._slot_to_head[slot], False)   # filament pulled back past the sensor
        self._emit(EventKind.MOTION_FAULT if timed_out else EventKind.MOTION_DONE, op_id,
                    {"slot": slot, "reason": "timeout"} if timed_out else {"slot": slot})

    def _fault(self, slot: int, op_id: str, session: int, reason: str) -> None:
        if session != self._session or self._active_op.get(slot) != op_id:
            return
        self._motion[slot] = "error"
        self._active_op.pop(slot, None)
        self._emit(EventKind.MOTION_FAULT, op_id, {"slot": slot, "reason": reason})

    def _emit(self, kind: str, op_id: Optional[str], data: Dict) -> None:
        self._seq += 1
        ev = Event(kind, self.unit_id, self._session, self._seq, op_id, data)
        for cb in list(self._subs):
            cb(ev)
