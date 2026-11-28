"""In-process simulator implementing the Printer protocol for tests.

Test controls (set_sensor/fail_next) drive scenarios; production
coordinator code only ever calls the Printer protocol surface.
"""
from typing import Callable, Dict, List, Optional, Tuple

from openace.interfaces.types import (Event, EventKind, OpResult, PrinterCapabilities, PrinterSnapshot)
from .clock import FakeClock


class PrinterSim:
    def __init__(self, clock: FakeClock, caps: PrinterCapabilities, heads: List[str],
                 heat_rate_c_s: float = 10.0, select_s: float = 5.0) -> None:
        self._clock = clock
        self._caps = caps
        self._heads = list(heads)
        self._rate = heat_rate_c_s
        self._select_s = select_s
        self._session = 1
        self._seq = 0
        self._subs = []  # type: List[Callable[[Event], None]]
        self._active = None  # type: Optional[str]
        self._temps = {h: [25.0, 0.0] for h in heads}
        self._heat_start = {}  # type: Dict[str, Tuple[float, float]]
        self._sensors = {h: (False if caps.heads.get(h) and caps.heads[h].sensor_reports_presence
                             else None) for h in heads}
        self._fail_next = {}  # type: Dict[str, Dict]   # op name -> extra ACTION_FAILED data
        self.calls = []  # type: List[Tuple[str, str, str]]   # (method, head, op_id) for assertions
        self.last_purge_mm3 = None  # type: Optional[float]
        self.extrudes = []  # type: List[Tuple[str, int, str]]   # (head, mm, op_id): the capture half-steps
        self.extrude_s = 0.1                       # how long one simulated extruder half-step takes
        self.min_extrude_temp = 170.0              # what `preflight_load` holds the TARGET against
        self.sensor_calls = []  # type: List[Tuple[str, str]]   # ("quiet"|"restore", head)
        self.quieted = {}  # type: Dict[str, bool]   # head -> currently quieted
        self.restore_result = (True, "")           # what `restore_sensor` reports
        # Capture qualification (plan 2026-09-18): the cleanup retract, the park-position check and
        # a mount override, each a test control the C1 revalidation tests drive.
        self.retracts = []  # type: List[Tuple[str, int, str]]   # (head, mm, op_id)
        self.at_park_result = (True, "")           # what `at_park` reports
        self.settle_result = (True, "")            # what `settle_motion` (the motion barrier) reports
        self.settle_calls = 0
        self.verify_result = (False, "cannot verify that motion stopped (simulator default)")
        self.mounted_override = {}  # type: Dict[str, bool]   # head -> mounted, when a test says so

    # --- test controls ---
    def set_sensor(self, head: str, present: bool) -> None:
        self._sensors[head] = present
        self._emit(EventKind.SENSOR_CHANGED, None, {"head": head, "present": present})

    def fail_next(self, op_name: str, **data) -> None:
        """Make the next `op_name` action fail. Extra keys ride on the ACTION_FAILED event's data:
        `reason=` is what the adapter would say, `motion="unknown"` a barrier that did not answer.
        For `quiet_sensor` the call returns `(False, reason)` instead."""
        self._fail_next[op_name] = dict(data)

    # --- Printer ---
    # --- the required contract (openace/interfaces/printer.py): what a simulated target has no
    # hooks for is a no-op here, never a refusal of something the tests then exercise.
    def start(self) -> None:
        self.started = True

    def stop(self) -> None:
        self.started = False

    def begin_operation(self, seconds: float) -> None:
        self.operation_s = float(seconds)

    def end_operation(self) -> None:
        self.operation_s = None

    def preflight(self, actions=()) -> List[str]:
        return []

    def verify_motion_stopped(self) -> Tuple[bool, str]:
        """Recovery's re-run of the barrier. The default does NOT clear a motion hold: a test that wants
        recovery to release the printer says so (`printer.verify_motion_stopped = lambda: (True, "")`)."""
        return self.verify_result

    def mounted(self, head: str) -> bool:
        return bool(self.snapshot().mounted.get(head, False))

    def capabilities(self) -> PrinterCapabilities:
        return self._caps

    def snapshot(self) -> PrinterSnapshot:
        self._tick_temps()
        return PrinterSnapshot(self._session, self._seq, self._active,
                                {h: self.mounted_override.get(h, h == self._active) for h in self._heads},
                                {h: (t[0], t[1]) for h, t in self._temps.items()}, dict(self._sensors))

    def read_presence(self, head: str) -> Optional[bool]:
        """The on-demand read recovery uses when the event path has observed no edge (D2, ruling 5).

        The simulator keeps one presence value, so this returns the same thing `snapshot()` publishes;
        what it exercises is that recovery ASKS a sensor it is allowed to ask, and asks nothing of a
        head that has none.
        """
        caps = self._caps.heads.get(head)
        if caps is None or not caps.sensor_reports_presence:
            return None
        return self._sensors.get(head)

    def select_head(self, head: str, op_id: str) -> OpResult:
        self.calls.append(("select_head", head, op_id))
        if self._pop_fail("select_head") is not None:
            self._later(0.1, lambda: self._emit(EventKind.ACTION_FAILED, op_id, {"op": "select_head"}))
            return OpResult(True, op_id)

        def done():
            self._active = head
            self._emit(EventKind.HEAD_SELECTED, op_id, {"head": head})

        self._later(self._select_s, done)
        return OpResult(True, op_id)

    def set_temp(self, head: str, target: float, op_id: str) -> OpResult:
        self.calls.append(("set_temp", head, op_id))
        self._tick_temps()
        cur = self._temps[head][0]
        self._temps[head][1] = target
        self._heat_start[head] = (self._clock.now(), cur)
        secs = abs(target - cur) / self._rate

        def ready():
            if self._temps[head][1] == target:
                self._temps[head][0] = target
                self._emit(EventKind.HEATER_READY, op_id, {"head": head, "target": target})

        self._later(secs, ready)
        return OpResult(True, op_id)

    def park(self, head: str, op_id: str) -> OpResult:
        return self._action("park", head, op_id)

    feed_position_count = 0

    def feed_positions(self, head: str) -> int:
        return self.feed_position_count

    def feed_position(self, head: str, index: int, op_id: str) -> OpResult:
        self.feed_position_at = index
        return self._action("feed_position", head, op_id)

    def auto_unload_recipe(self, head, material):
        return {"remainders": {"pla": 76}, "classes": ("pla",), "total_mm": 133}, []

    def unload_prep(self, head: str, material: str, op_id: str) -> OpResult:
        return self._action("unload_prep", head, op_id,
                            {"class": "pla", "net": 57, "remainder": 76, "target": self._temps[head][1]})

    def finish_load(self, head: str, purge_mm3: float, op_id: str) -> OpResult:
        self.last_purge_mm3 = purge_mm3
        extra = None
        report = getattr(self, "finish_load_report", None)
        if report is not None:
            extra = {"extrusion": dict(report)}
        return self._action("finish_load", head, op_id, data=extra)

    def subscribe(self, callback: Callable[[Event], None]) -> None:
        self._subs.append(callback)

    # --- optional Printer methods (hw fixes round 2) ---
    def extrude(self, head: str, mm: int, op_id: str) -> OpResult:
        """One capture half-step: the extruder alone, `mm` whole millimetres in 1..10 (D6)."""
        if isinstance(mm, bool) or not isinstance(mm, int) or not 1 <= mm <= 10:
            return OpResult(False, op_id, "extrude step must be a whole number of millimetres in 1..10, not %r" % (mm,))
        self.extrudes.append((head, mm, op_id))
        return self._action("extrude", head, op_id, {"mm": mm}, self.extrude_s)

    def assist_pull(self, head: str, mm: int, op_id: str) -> OpResult:
        if isinstance(mm, bool) or not isinstance(mm, int) or not 1 <= mm <= 100:
            return OpResult(False, op_id, "assisted pull must be integer 1..100")
        return self._action("assist_pull", head, op_id, {"mm": mm}, self.extrude_s)

    def retract(self, head: str, mm: int, op_id: str) -> OpResult:
        """The cleanup retract of a qualification trial: the extruder alone, `mm` whole millimetres
        backwards in 1..40 (the `_OPENACE_ZRU_RETRACT` bound)."""
        if isinstance(mm, bool) or not isinstance(mm, int) or not 1 <= mm <= 40:
            return OpResult(False, op_id, "retract must be a whole number of millimetres in 1..40, not %r" % (mm,))
        self.retracts.append((head, mm, op_id))
        return self._action("retract", head, op_id, {"mm": mm}, self.extrude_s)

    def at_park(self, head: str) -> Tuple[bool, str]:
        """C1: is the toolhead within 0.5 mm of the park target? The simulator has no kinematics,
        so a test states the answer."""
        return self.at_park_result

    def settle_motion(self) -> Tuple[bool, str]:
        """The motion barrier, as a test control: counted, and answering what the test says."""
        self.settle_calls += 1
        return self.settle_result

    def preflight_reverse(self, head, target_c):
        problems = self.preflight_qualify(head, target_c)
        if not 0 <= target_c <= 300:
            problems.append("reverse TEMP exceeds heater range")
        return min(200, 100 + self.capabilities().heads[head].capture_mm + 10), problems

    def preflight_qualify(self, head: str, target_c: float) -> List[str]:
        """The adapter half of Q-preflight, reduced to the target temperature."""
        return self.preflight_load(head, target_c, 0.0)

    def preflight_load(self, head: str, target_c: float, purge_mm3: float, capture_mm=None) -> List[str]:
        """The adapter half of R-preflight, reduced to what the coordinator tests need: the TARGET
        against `min_extrude_temp` (a cold head is a valid start)."""
        if not isinstance(target_c, (int, float)) or target_c != target_c:
            return ["load target temperature %r for head %s is not a finite number" % (target_c, head)]
        if target_c < self.min_extrude_temp:
            return ["load target %g C for head %s is below min_extrude_temp %g C"
                    % (target_c, head, self.min_extrude_temp)]
        return []

    def quiet_sensor(self, head: str) -> Tuple[bool, str]:
        self.sensor_calls.append(("quiet", head))
        extra = self._pop_fail("quiet_sensor")
        if extra is not None:
            return False, extra.get("reason", "sensor for head %s cannot be found" % head)
        self.quieted[head] = True
        return True, ""

    def restore_sensor(self, head: str) -> Tuple[bool, str]:
        self.sensor_calls.append(("restore", head))
        self.quieted[head] = False
        return self.restore_result

    # --- internals ---
    def _action(self, name: str, head: str, op_id: str, data: Optional[Dict] = None,
                secs: float = 1.0) -> OpResult:
        self.calls.append((name, head, op_id))
        extra = self._pop_fail(name)
        kind = EventKind.ACTION_FAILED if extra is not None else EventKind.ACTION_DONE
        payload = {"op": name, "head": head}
        payload.update(data or {})
        payload.update(extra or {})
        self._later(secs, lambda: self._emit(kind, op_id, payload))
        return OpResult(True, op_id)

    def _pop_fail(self, name: str) -> Optional[Dict]:
        """The extra data for a scheduled failure of `name`, or None when it should succeed."""
        return self._fail_next.pop(name, None)

    def _tick_temps(self) -> None:
        for h, (t0, c0) in list(self._heat_start.items()):
            target = self._temps[h][1]
            elapsed = self._clock.now() - t0
            step = min(abs(target - c0), elapsed * self._rate)
            self._temps[h][0] = c0 + step if target >= c0 else c0 - step

    def _later(self, secs: float, fn: Callable[[], None]) -> None:
        self._clock.schedule(self._clock.now() + secs, fn)

    def _emit(self, kind: str, op_id: Optional[str], data: Dict) -> None:
        self._seq += 1
        ev = Event(kind, "printer", self._session, self._seq, op_id, data)
        for cb in list(self._subs):
            cb(ev)
