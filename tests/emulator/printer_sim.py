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
        # The extruder-alone retract, the park-position check and the motion barrier, each a test
        # control.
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

    def auto_unload_recipe(self, head, profile):
        from openace.domain import tip_recipe as tr
        limits, problem = self.tip_limits(head)
        if limits is None:
            return None, [problem]
        return {"remainders": {profile.name: tr.remainder_mm(profile, limits)}, "profile": profile.name}, []

    shut_down = False

    def is_shutdown(self) -> bool:
        return self.shut_down

    # --- tip shaping (TIP-01): the coordinator runs the sequence; these are the adapter primitives.
    tip_limit_values = None    # head -> HeadLimits or a reason string; None = generous defaults

    def tip_limits(self, head):
        from openace.domain.tip_recipe import HeadLimits
        values = self.tip_limit_values
        if values is not None:
            value = values.get(head, "not configured")
            return (None, value) if isinstance(value, str) else (value, "")
        # load 143 + capture 23 + margin 10 - the PLA shape's net 110 = 66 mm of pull-back after the tip
        # shape, close to the 76 mm the simulator used to report, so route fixtures keep their geometry.
        return HeadLimits("Head %d" % (self._heads.index(head) + 1), 200.0, 120.0, 143.0, 23.0, 10.0,
                          170.0, 300.0), ""

    def heat_and_settle(self, head, target_c, op_id, abort_check=None, timeout_s=300.0, settle_s=3.0,
                        band_c=2.0):
        self.tip_heats = getattr(self, "tip_heats", [])
        self.tip_heats.append((head, float(target_c), float(timeout_s)))
        self._tick_temps()
        cur = self._temps[head][0]
        self._temps[head][1] = float(target_c)
        self._heat_start[head] = (self._clock.now(), cur)
        secs = abs(float(target_c) - cur) / self._rate + settle_s
        return self._action("tip_heat", head, op_id, {"target": float(target_c)}, secs)

    def save_tip_state(self, head, op_id):
        self.tip_log = getattr(self, "tip_log", [])
        self.tip_log.append(("save", head, op_id))
        return getattr(self, "save_tip_result", (True, ""))

    def restore_tip_state(self, head, op_id):
        self.tip_log = getattr(self, "tip_log", [])
        self.tip_log.append(("restore", head, op_id))
        return getattr(self, "restore_tip_result", (True, ""))

    def run_tip_segment(self, head, moves, op_id):
        self.tip_log = getattr(self, "tip_log", [])
        self.tip_log.append(("segment", head, op_id, tuple(tuple(m) for m in moves)))
        return self._action("tip_segment", head, op_id, None, 0.1 + sum(abs(m[0]) / m[1] * 60.0 for m in moves))

    def finish_load(self, head: str, purge_mm3: float, op_id: str, push_mm=None, step_down_c=None,
                    prime_mm3=None, on_step=None) -> OpResult:
        self.last_purge_mm3 = purge_mm3
        # PURGE-02: the push, the purge, and the optional step-down prime, as the coordinator asked.
        self.last_finish = {"head": head, "purge_mm3": purge_mm3, "push_mm": push_mm,
                            "step_down_c": step_down_c, "prime_mm3": prime_mm3,
                            "temp": self._temps[head][1] if head in self._temps else None}
        self.finish_loads = getattr(self, "finish_loads", []) + [self.last_finish]
        if on_step is not None:
            on_step("push")
            on_step("purge")
        extra = None
        report = getattr(self, "finish_load_report", None)
        if report is not None:
            extra = {"extrusion": dict(report)}
        note = getattr(self, "finish_load_step_down", None)      # PURGE-02: a step-down that did not finish
        if note is not None:
            extra = dict(extra or {}, step_down=dict(note))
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

    def retract(self, head: str, mm: int, op_id: str) -> OpResult:
        """The extruder alone pulls back `mm` whole millimetres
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
