"""In-process simulator implementing the FilamentUnit protocol for tests.

Test controls (insert/remove/set_fault/disconnect/reconnect/link_printer,
plus filament_reaches_head_at_mm) drive scenarios; production coordinator
code only ever calls the FilamentUnit protocol surface.
"""
from dataclasses import replace
from typing import Callable, Dict, List, Optional, Tuple

from openace.interfaces.types import (
    BURST_ACTIVITY, BURST_NO_OBSERVATION, BURST_VERIFIED, BurstCounterSample,
    AssistUse, BurstWindowResult, DeviceIdentity, Event, EventKind, Observation, OpResult, SlotSnapshot,
    StopStatus, UnitCapabilities, UnitSnapshot, OBS_MEASURED,
    OBS_REJECTED, OBS_UNMEASURED, STOP_CONFIRMED, STOP_CONFIRMATION_UNKNOWN,
    STOP_DELIVERY_UNKNOWN, STOP_DISCONNECTED, STOP_NOT_ADMITTED,
    STOP_STATUS_RETAIN_S, STOP_WRITTEN, UNSUPPORTED, POSITION_PARKED,
    POSITION_UNKNOWN,
)
from openace.model.loaded import FilamentIdentity
from .clock import FakeClock


class UnitSim:
    TAIL_WORST_MM = 90
    def __init__(self, unit_id: str, clock: FakeClock, caps: UnitCapabilities,
                 feed_rate_mm_s: float = 50.0, measures_travel: Optional[bool] = None) -> None:
        self.unit_id = unit_id
        self._clock = clock
        # Existing callers inherit the capability they supplied (whose compatibility default is False).
        # Focused contract tests may select either observation mode explicitly.
        self._caps = (caps if measures_travel is None else
                      replace(caps, measures_travel=bool(measures_travel)))
        self._rate = feed_rate_mm_s
        self._session = 1
        self._device_key = unit_id
        self._seq = 0
        self._connected = True
        self._subs = []  # type: List[Callable[[Event], None]]
        self._present = {i: None for i in range(caps.slots)}  # type: Dict[int, Optional[FilamentIdentity]]
        self._motion = {i: "idle" for i in range(caps.slots)}
        self._position = {i: POSITION_UNKNOWN for i in range(caps.slots)}
        self._faults = {}  # type: Dict[int, str]
        self._active_op = {}  # type: Dict[int, str]
        self._last_kind = {}  # type: Dict[int, str]
        self._motion_mm = {}  # type: Dict[int, float]
        self._assist_op = {}  # type: Dict[int, str]
        self._stop_statuses = {}  # type: Dict[Tuple[int, int, str], Tuple[StopStatus, float]]
        self._emergency_generation = 0
        self.filament_reaches_head_at_mm = {}  # type: Dict[int, int]
        self.travel_script = None   # test control; see `_scripted`
        self.calls = []  # type: List[Tuple[str, int, str]]   # (method, slot, op_id) for assertions
        self.moves = []  # type: List[Tuple[str, int, int, str]]   # (kind, slot, length_mm, op_id) as commanded
        self._printer = None
        self._slot_to_head = {}  # type: Dict[int, str]
        self._burst_counter_samples = {}  # type: Dict[int, list]
        self._burst_windows = {}
        # TIP-02 test controls for an ACE 2 latched slot error. A latched slot ignores stops and
        # assist-offs (no confirmation ever arrives) until `recover_error` clears it.
        self._latched = {}  # type: Dict[int, str]   # slot -> the unit's word for the error
        self.latch_on_stop = set()       # slots whose next assist-off/stop latches assist_error instead
        self.ignore_stops = set()        # slots whose stops are accepted but never confirmed
        self._held_tails = set()         # RB-31 test control: `hold_tail`
        self._release_op = {}            # slot -> the release whose completion is awaited
        self._release_done = set()       # slots whose release completed; a confirmed stop ends the hold
        self.refuse_release = False      # RB-31 test control: `release_held_tail` is refused
        self.fail_assist_start = set()   # slots whose next assist start faults (assist_error) at once
        self.clear_refusals = []         # reasons `recover_error` refuses with, one per call, first
        self.clear_failures = 0          # how many accepted clears end in MOTION_FAULT
        self.owed_stops = set()          # slots `stop_obligations` reports as still owed

    # --- test controls ---
    def insert(self, slot: int, identity: FilamentIdentity) -> None:
        self._present[slot] = identity
        self._emit(EventKind.SLOT_INSERTED, None, {"slot": slot})

    def remove(self, slot: int) -> None:
        self._present[slot] = None
        self._emit(EventKind.SLOT_REMOVED, None, {"slot": slot})

    def set_fault(self, slot: int, msg: str) -> None:
        self._faults[slot] = msg

    def latch_assist_error(self, slot: int, word: str = "assist_error") -> None:
        """The unit ends a running assist by itself and latches `word` (ACE 2, TIP-02 §1.4)."""
        op_id = self._assist_op.pop(slot, None)
        self.latch_error(slot, word)
        if op_id is not None:
            self._emit(EventKind.MOTION_FAULT, op_id, {"slot": slot, "reason": word, "stop_confirmed": False})

    def fault_assist(self, slot: int, reason: str) -> None:
        """A fault on the running assist that leaves the slot assisting (no latched error)."""
        op_id = self._assist_op.get(slot)
        if op_id is not None:
            self._emit(EventKind.MOTION_FAULT, op_id, {"slot": slot, "reason": reason, "stop_confirmed": False})

    def latch_error(self, slot: int, word: str) -> None:
        """A slot latched in an error, with no event (as found after a Klipper restart)."""
        self._motion[slot] = "error"
        self._latched[slot] = word

    def _ignored_stop(self, slot: int, op_id: str) -> bool:
        if slot in self.latch_on_stop:
            self.latch_on_stop.discard(slot)
            self._assist_op.pop(slot, None)
            self.latch_error(slot, "assist_error")
        if slot in self._latched or slot in self.ignore_stops:
            self._remember_stop(slot, op_id, STOP_WRITTEN, STOP_CONFIRMATION_UNKNOWN)
            return True
        return False

    def disconnect(self) -> None:
        self._connected = False
        self._emit(EventKind.CONNECTION_LOST, None, {})

    def declare(self, **changes) -> None:
        """Test control: change what this unit declares (`UnitCapabilities` fields)."""
        self._caps = replace(self._caps, **changes)

    def set_device_key(self, key: str) -> None:
        """Test control: simulate replacement of the physical unit behind this binding."""
        self._device_key = key

    def queue_assist_counter_samples(self, slot: int, samples) -> None:
        """Test control: independent per-burst (steps, length, decoder) readings."""
        self._burst_counter_samples[slot] = list(samples)

    def reconnect(self) -> None:
        self._session += 1
        self._connected = True
        self._stop_statuses.clear()       # a prior session's verdict is never evidence in this one
        self._emit(EventKind.CONNECTION_RESTORED, None, {})

    def link_printer(self, printer, slot_to_head: Dict[int, str]) -> None:
        self._printer = printer
        self._slot_to_head = dict(slot_to_head)

    # --- FilamentUnit ---
    def capabilities(self) -> UnitCapabilities:
        return self._caps

    def snapshot(self) -> UnitSnapshot:
        slots = [SlotSnapshot(i, self._present[i] is not None, self._present[i] is not None,
                               self._motion[i], self._present[i],
                               position=(self._position[i] if self._caps.park.reports_parked
                                         else POSITION_UNKNOWN),
                               motion_word=self._latched.get(i))
                 for i in range(self._caps.slots)]
        return UnitSnapshot(self.unit_id, self._session, self._seq, self._connected, slots, None,
                            DeviceIdentity(self._device_key, model="simulator"))

    def feed(self, slot: int, length_mm: int, timeout_s: float, op_id: str,
             speed_mm_s: Optional[int] = None) -> OpResult:
        speed_error = self._speed_error(op_id, speed_mm_s)
        if speed_error is not None:
            return speed_error
        return self._move(slot, length_mm, timeout_s, op_id, "feeding")

    def retract(self, slot: int, length_mm: int, timeout_s: float, op_id: str,
                speed_mm_s: Optional[int] = None) -> OpResult:
        speed_error = self._speed_error(op_id, speed_mm_s)
        if speed_error is not None:
            return speed_error
        return self._move(slot, length_mm, timeout_s, op_id, "retracting")

    def stop(self, slot: int, op_id: str) -> OpResult:
        self.calls.append(("stop", slot, op_id))
        if not self._connected:
            self._remember_stop(slot, op_id, STOP_NOT_ADMITTED, STOP_DISCONNECTED)
            return OpResult(False, op_id, "disconnected")
        if self._ignored_stop(slot, op_id):
            self._release_done.discard(slot)      # RB-31: an unconfirmed stop keeps the hold
            return OpResult(True, op_id)
        if slot in self._release_done:      # RB-31 R2b: release done, now confirmed stopped
            self._release_done.discard(slot)
            self._held_tails.discard(slot)
        moving = self._active_op.get(slot)
        assisting = self._assist_op.get(slot)
        origin = moving or assisting or op_id
        kind = self._last_kind.get(slot) if moving else ("assisting" if assisting else None)
        self._motion[slot] = "idle"
        self._active_op.pop(slot, None)
        self._assist_op.pop(slot, None)
        observation = self._scripted(kind, slot, origin, self._motion_mm.pop(slot, None) if moving else None,
                                     None, "stopped before simulated completion")
        self._remember_stop(slot, op_id, STOP_WRITTEN, STOP_CONFIRMED)
        self._emit(EventKind.MOTION_STOPPED, op_id,
                   {"slot": slot, "stop_op_id": op_id, "observation": observation})
        return OpResult(True, op_id)

    def assist(self, slot: int, on: bool, op_id: str, direction: str = "feed",
               purpose=None) -> OpResult:
        self.calls.append((("rollback_assist_on" if direction == "rollback" else "assist_on") if on else "assist_off", slot, op_id))
        if not self._connected:
            return OpResult(False, op_id, "disconnected")
        if on and purpose not in (AssistUse.UNLOADED_PROBE, AssistUse.REGULATED_PULL):
            return OpResult(False, op_id, "assist purpose must be unloaded_probe or regulated_pull")
        if not on and self._ignored_stop(slot, op_id):
            return OpResult(True, op_id)
        if on and slot in self.fail_assist_start:
            self.fail_assist_start.discard(slot)
            self.latch_error(slot, "assist_error")
            self._emit(EventKind.MOTION_FAULT, op_id, {"slot": slot, "reason": "assist_error",
                                                       "stop_confirmed": False})
            return OpResult(True, op_id)
        self._motion[slot] = "assisting" if on else "idle"
        if on:
            self._latched.pop(slot, None)
            self._assist_op[slot] = op_id
            self._emit(EventKind.ASSIST_READY, op_id, {"slot": slot})
        else:
            origin = self._assist_op.pop(slot, op_id)
            self._remember_stop(slot, op_id, STOP_WRITTEN, STOP_CONFIRMED)
            self._emit(EventKind.MOTION_STOPPED, op_id,
                       {"slot": slot, "stop_op_id": op_id,
                        "observation": self._scripted("assisting", slot, origin, None, None,
                                                      "simulated assist travel is not modelled")})
        return OpResult(True, op_id)

    def cancel_pending(self, op_id: str) -> int:
        cancelled = [slot for slot, active in self._active_op.items() if active == op_id]
        for slot in cancelled:
            self._active_op.pop(slot, None)
            self._motion[slot] = "idle"
        return len(cancelled)

    def stop_status(self, slot: int, op_id: str) -> StopStatus:
        key = (self._session, slot, op_id)
        saved = self._stop_statuses.get(key)
        if saved is not None and self._clock.now() - saved[1] <= STOP_STATUS_RETAIN_S:
            return saved[0]
        self._stop_statuses.pop(key, None)
        return StopStatus(self.unit_id, self._session, slot, op_id,
                          STOP_DELIVERY_UNKNOWN, STOP_CONFIRMATION_UNKNOWN)

    def stop_obligations(self) -> List[int]:
        # Stops complete synchronously in this deterministic simulator.
        return sorted(self.owed_stops)

    def begin_emergency_stops(self, slots: List[int]) -> Dict[int, str]:
        self._emergency_generation += 1
        generation = self._emergency_generation
        submitted = {}
        for slot in slots:
            op_id = "%s:emergency:%d:%d" % (self.unit_id, generation, slot)
            submitted[slot] = op_id
            self.stop(slot, op_id)
        return submitted

    def recover_error(self, slot: int, op_id: str) -> OpResult:
        self.calls.append(("recover_error", slot, op_id))
        if not self._caps.recovers_errors:
            return OpResult(False, op_id, UNSUPPORTED)
        if self.clear_refusals:
            return OpResult(False, op_id, self.clear_refusals.pop(0))
        if self.clear_failures > 0:
            self.clear_failures -= 1
            self._emit(EventKind.MOTION_FAULT, op_id, {"slot": slot, "reason": "clear did not finish",
                                                       "stop_confirmed": False})
            return OpResult(True, op_id)
        self._faults.pop(slot, None)
        self._latched.pop(slot, None)
        self._motion[slot] = "idle"
        self._emit(EventKind.MOTION_DONE, op_id,
                   {"slot": slot, "observation": self._observation(slot, op_id, None,
                                                                   "error recovery travel is not modelled")})
        return OpResult(True, op_id)

    def unload_to_park(self, slot: int, op_id: str) -> OpResult:
        if not self._caps.park.native_unload:
            return OpResult(False, op_id, UNSUPPORTED)
        self._motion[slot] = "idle"
        self._position[slot] = POSITION_PARKED
        self._emit(EventKind.MOTION_DONE, op_id,
                   {"slot": slot, "observation": self._observation(
                       slot, op_id, None, "native park has no simulated travel")})
        return OpResult(True, op_id)

    def begin_assist_window(self, slot, assist_op_id, window_id, direction, interval_s, on_ready):
        if not self._caps.counter_sampling.assist_bursts:
            return OpResult(False, window_id, UNSUPPORTED)
        if self._assist_op.get(slot) != assist_op_id:
            return OpResult(False, window_id, "the correlated assist owner is not active")
        samples = self._burst_counter_samples.setdefault(slot, [])
        baseline = samples.pop(0) if samples else (0, 0, 0)
        directed_decoder = baseline[2] if direction == "feed" else -baseline[2]
        baseline_bad = baseline[0] < 0 or baseline[1] < 0 or directed_decoder < 0
        self._burst_windows[window_id] = (slot, assist_op_id, direction, self._clock.now(),
                                          baseline, baseline_bad)
        self._clock.schedule(
            self._clock.now(),
            lambda: on_ready(False, "baseline unavailable: wrong counter direction")
            if baseline_bad else on_ready(True, ""))
        return OpResult(True, window_id)

    def finish_assist_window(self, window_id, settle_s, required_mm, on_done):
        state = self._burst_windows.pop(window_id, None)
        if state is None:
            return OpResult(False, window_id, "assist counter window is not active")
        slot, assist_op_id, direction, opened, previous, baseline_bad = state
        raw = [previous] + list(self._burst_counter_samples.pop(slot, []))
        decoder_lb = length_lb = steps_lb = 0.0
        resets, gaps = 0, int(baseline_bad)
        rows = []
        ps, pl, pd = float(previous[0]), float(previous[1]), float(previous[2])
        if direction == "rollback":
            pd = -pd
        have_previous = not baseline_bad
        rows.append(BurstCounterSample(opened, opened, *map(float, previous), not baseline_bad,
                                       "wrong counter direction" if baseline_bad else ""))
        for values in raw[1:]:
            steps, length, wire_decoder = map(float, values)
            decoder = wire_decoder if direction == "feed" else -wire_decoder
            if steps < 0 or length < 0 or decoder < 0:
                gaps += 1
                rows.append(BurstCounterSample(self._clock.now(), self._clock.now(), steps, length,
                                               wire_decoder, False, "wrong counter direction"))
                have_previous = False
                continue
            if not have_previous:
                ps, pl, pd = steps, length, decoder
                gaps += 1
                have_previous = True
                rows.append(BurstCounterSample(self._clock.now(), self._clock.now(), steps, length,
                                               wire_decoder, True))
                continue
            reset = decoder < pd and length < pl and steps < ps
            ambiguous = decoder < pd and not reset
            if reset:
                ds, dl, dd = steps, length, decoder
                resets += 1
            elif ambiguous:
                ds = dl = dd = 0.0
                gaps += 1
            else:
                ds, dl, dd = max(0.0, steps-ps), max(0.0, length-pl), max(0.0, decoder-pd)
            steps_lb += ds; length_lb += dl; decoder_lb += dd
            ps, pl, pd = steps, length, decoder
            rows.append(BurstCounterSample(self._clock.now(), self._clock.now(), steps, length,
                                           wire_decoder, True, reset=reset,
                                           ambiguous_reset=ambiguous))
        verdict = (BURST_VERIFIED if gaps == 0 and decoder_lb >= required_mm else
                   BURST_ACTIVITY if decoder_lb > 0 else BURST_NO_OBSERVATION)
        result = BurstWindowResult(self.unit_id, self._device_key, self._session, slot, assist_op_id,
                                   window_id, direction, opened, self._clock.now(), .2,
                                   float(required_mm), decoder_lb, length_lb, steps_lb, verdict,
                                   tuple(rows), resets, gaps)
        self._clock.schedule(self._clock.now(), lambda: on_done(result))
        return OpResult(True, window_id)

    def cancel_assist_window(self, window_id, reason):
        self._burst_windows.pop(window_id, None)

    def dryer_status(self) -> Dict:
        return {"unit": self.unit_id, "supported": False, "connected": self._connected, "state": "unknown"}

    def feed_progress(self, slot, on_done):
        on_done(getattr(self, "progress_reading", None))

    def watch_spent_slot(self, slot):
        self.calls.append(("watch_spent_slot", slot))

    def hold_tail(self, slot, held=True):
        """Test control (RB-31): the driver's note that openACE stopped this slot before the unit let go."""
        if held:
            self._held_tails.add(slot)
        else:
            self._held_tails.discard(slot)

    def holds_tail(self, slot):
        self.calls.append(("holds_tail", slot, ""))
        return slot in self._held_tails and self._present.get(slot) is None

    def release_held_tail(self, slot, timeout_s, op_id):
        self.calls.append(("release_held_tail", slot, op_id))
        if slot not in self._held_tails:
            return OpResult(False, op_id, "slot %d holds no tail" % slot)
        if self.refuse_release:
            return OpResult(False, op_id, "refused by the test")
        out = self._move(slot, self.TAIL_WORST_MM, timeout_s, op_id, "feeding", allow_empty=True)
        if out.ok:
            self._release_op[slot] = op_id        # the hold ends when a stop after its completion confirms
        return out

    def set_dryer(self, temperature_c, duration_minutes, on_done):
        return OpResult(False, "", UNSUPPORTED)

    def diagnostics(self) -> Dict:
        return {"connected": self._connected, "session": self._session,
                "motion": {str(k): v for k, v in self._motion.items()}}

    def subscribe(self, callback: Callable[[Event], None]) -> None:
        self._subs.append(callback)

    # --- internals ---
    def feed_regardless(self, slot, length_mm, timeout_s, op_id, speed_mm_s=None):
        """The ACE's tracked feed whatever the slot's flag says (OPENACE_UNIT_FEED); `feeds_unflagged`."""
        if not self._caps.feeds_unflagged:
            return OpResult(False, op_id, UNSUPPORTED)
        return self._move(slot, length_mm, timeout_s, op_id, "feeding", allow_empty=True)

    def _move(self, slot: int, length_mm: int, timeout_s: float, op_id: str, kind: str,
              allow_empty: bool = False) -> OpResult:
        self.calls.append(("feed" if kind == "feeding" else "retract", slot, op_id))
        self.moves.append(("feed" if kind == "feeding" else "retract", slot, length_mm, op_id))
        if not self._connected:
            return OpResult(False, op_id, "disconnected")
        if self._present[slot] is None and not allow_empty:
            return OpResult(False, op_id, "slot %d empty" % slot)
        self._motion[slot] = kind
        self._active_op[slot] = op_id
        self._last_kind[slot] = kind
        self._motion_mm[slot] = float(length_mm) if kind == "feeding" else -float(length_mm)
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
        if timed_out:
            self._emit(EventKind.MOTION_FAULT, op_id, {"slot": slot, "reason": "timeout"})
        else:
            if self._release_op.get(slot) == op_id:
                self._release_done.add(slot)
            self._emit(EventKind.MOTION_DONE, op_id,
                       {"slot": slot, "observation": self._scripted(
                           self._last_kind.get(slot), slot, op_id, self._motion_mm.get(slot),
                           self._motion_mm.pop(slot, 0.0), done=True)})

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

    def _scripted(self, kind, slot, op_id, commanded, travel_mm, reason="", done=False):
        """Test control `travel_script(kind, slot, op_id, commanded_mm)`: None keeps the default; a
        number is the measured travel; a dict gives status/travel_mm/reason/detail outright. A measured dict
        whose detail holds the ACE's counts (`decoder_mm` with `motor_length_mm` and/or `motor_steps`) is
        combined as the ACE 2 driver combines them (RB-34 `combine_counts`): `travel_mm` the smaller usable
        count, `high_mm` the larger."""
        script = self.travel_script
        answer = script(kind, slot, op_id, commanded) if script is not None and kind is not None else None
        if isinstance(answer, dict):
            detail = dict(answer.get("detail", {"simulated": True}))
            status = answer.get("status", OBS_MEASURED)
            if (status == OBS_MEASURED and "decoder_mm" in detail
                    and ("motor_length_mm" in detail or "motor_steps" in detail)):
                from openace.drivers.counts import combine_counts
                assist = kind == "assisting"
                counts = combine_counts(detail.get("decoder_mm"), detail.get("motor_length_mm"),
                                        detail.get("motor_steps"),
                                        requested=None if assist else (abs(commanded) if commanded else None),
                                        done=done, decoder_only=assist)
                if not counts["usable"]:
                    return Observation(self.unit_id, self._session, slot, op_id, OBS_REJECTED, None,
                                       "telemetry outside plausible motion envelope", detail)
                return Observation(self.unit_id, self._session, slot, op_id, OBS_MEASURED,
                                   counts["travel_mm"], answer.get("reason", ""), detail,
                                   high_mm=counts["high_mm"], decoder_mm=counts["decoder_mm"],
                                   motor_mm=counts["motor_mm"], unusable_counts=tuple(counts["unusable_counts"]),
                                   commanded_mm=abs(float(commanded)) if commanded else None)
            return Observation(self.unit_id, self._session, slot, op_id, status,
                               answer.get("travel_mm"), answer.get("reason", ""), detail)
        if answer is not None:
            return self._observation(slot, op_id, float(answer), reason)
        return self._observation(slot, op_id, travel_mm, reason)

    def _observation(self, slot: int, op_id: str, travel_mm: Optional[float], reason: str = "") -> Observation:
        """A travel the simulator does not model (a stop mid-move, an assist, a native park) is reported
        rejected, never as a measured 0 mm, which the core would read as contact."""
        if self._caps.measures_travel and travel_mm is not None:
            return Observation(self.unit_id, self._session, slot, op_id, OBS_MEASURED,
                               float(travel_mm), "", {"simulated": True})
        if self._caps.measures_travel:
            return Observation(self.unit_id, self._session, slot, op_id, OBS_REJECTED,
                               None, reason, {"simulated": True})
        return Observation(self.unit_id, self._session, slot, op_id, OBS_UNMEASURED,
                           None, reason or "simulator travel measurement disabled", {"simulated": True})

    def _remember_stop(self, slot: int, op_id: str, delivery: str, confirmation: str) -> None:
        status = StopStatus(self.unit_id, self._session, slot, op_id, delivery, confirmation)
        self._stop_statuses[(self._session, slot, op_id)] = (status, self._clock.now())

    def _speed_error(self, op_id: str, speed_mm_s: Optional[int]) -> Optional[OpResult]:
        if speed_mm_s is None:
            return None
        caps = self._caps.speeds
        if caps is None:
            return OpResult(False, op_id, UNSUPPORTED)
        if not caps.min_mm_s <= speed_mm_s <= caps.max_mm_s:
            return OpResult(False, op_id, "range")
        return None
