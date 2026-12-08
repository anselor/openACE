"""Shared ACE FilamentUnit runtime: identification, status, and bounded motion.

What this driver claims, and what it refuses to claim:

  * A command acknowledgement proves the unit ACCEPTED a command and nothing else (`design.md:84`).
    A move is reported complete only from a status sample the driver requested AFTER the ack, and the
    completion event says whether the unit was ever actually observed moving -- so a unit that accepted
    a feed and never moved is distinguishable from one that ran the move.
  * Assist capabilities come from the selected generation profile. Buffer assist has no device-side
    distance/time bound or general stop-on-disconnect guarantee.
  * `stop_survives_disconnect` defaults to False. A host timeout is not proof that a disconnected unit
    stopped moving (`design.md:86`), so the coordinator reports an uncertain stop instead of a
    confirmed one until hardware evidence says otherwise.
  * Identity is verified on every connect. A unit whose firmware UID differs from the one recorded for
    this configured unit is REFUSED, not adopted.

**Three capability tiers, and bring-up stays in the first one.**

  1. *Observation* -- `discover_device`, `get_info`, `get_status`, `get_filament_info`, `get_temp`,
     `get_feed_info`. These read. `open()` issues exactly three of them and nothing else.
  2. *Device configuration* -- `set_feed_check`, `set_rfid_enable`, `set_dry_temp`, `set_fan_speed`,
     `drying`, `set_valve`, `assign_device_id`. These CHANGE the unit. openACE never issues one during
     identification or status polling. multiACE's `_open_ace` sends `set_feed_check` immediately after
     opening a V2 unit (`multiace@c4365cb:multiace/klipper/extras/ace.py`, `_open_ace`); copying that
     would make "read-only bring-up" a false description, so it is deliberately not copied. Each of
     these needs its own explicit operator command, and none is wired in this phase.
  3. *Motion* -- `feed_filament`, `unwind_filament`, `stop_feed_filament`, the assist pair. Gated by
     the binding's live checks, and assist additionally by `assist_mode`.

Everything below runs on the reactor thread: the transport marshals every result there first.
"""
import logging
import math
import time
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Tuple

from ..interfaces.types import ASSIST_BOUNDED as ASSIST_KIND_BOUNDED
from ..interfaces.types import ASSIST_BUFFER as ASSIST_KIND_BUFFER
from ..interfaces.types import (ASSIST_NONE, AssistCaps, AssistUse, CounterSamplingCaps, DeviceIdentity,
                                SpeedCaps, UNSUPPORTED)
from ..interfaces.types import (Event, EventKind, FailureClass, OpResult, SlotSnapshot,
                                UnitCapabilities, UnitSnapshot)
from ..transport.session import ERR_ENCODE, ERR_NO_ID, Result
from .profiles import OpenReport, UnitIdentity
from .dryer import DryerControl
from .sensor_log import (INTERVAL_S as LOG_INTERVAL_S, MINUTES as LOG_MINUTES, SESSION_CHANGED,
                         STOPPED as LOG_STOPPED, SensorLog)
from .burst_sampling import BurstSamplingMixin
from .status import UNKNOWN, UnitStatus
from .stop_engine import StopEngine
from .telemetry import TelemetryMixin

ASSIST_BUFFER = "buffer"
ASSIST_DISABLED = "disabled"
ASSIST_DEVICE_BOUNDED = "device_bounded"

DEFAULT_REQUEST_TIMEOUT_S = 3.0

# Cadence (Global Constraints). The idle heartbeat is background polling and stays at 0.5 Hz. While an
# operation is in flight on this unit, status polling is operation-scoped rather than background: it runs
# at up to 5 Hz, is bounded by that operation's deadline, and stops when the operation completes.
IDLE_POLL_S = 2.0
ACTIVE_POLL_S = 0.2

# The tiers above, as data, so a test can assert what bring-up is allowed to send.
OBSERVATION_METHODS = ("discover_device", "get_info", "get_status", "get_filament_info", "get_temp",
                       "get_feed_info", "get_key_state")
CONFIGURATION_METHODS = ("set_feed_check", "set_rfid_enable", "set_dry_temp", "set_fan_speed", "drying",
                         "drying_stop", "set_valve", "assign_device_id", "rfid_test",
                         "filament_identify")
MOTION_METHODS = ("feed_filament", "unwind_filament", "stop_feed_filament", "start_feed_assist",
                  "stop_feed_assist", "start_rollback_assist", "update_feeding_speed")


# The unit's fault while it reports motion after a confirmed stop: a filament-motion matter (a print
# feed), not a dryer fault (DRY-01 §1.10 leaves it out).
MOTION_AFTER_STOP_FAULT = "the unit moved after it was told to stop; check it, then try again"


@dataclass
class AceConfig:
    """Settings shared by the ACE protocol runtimes."""
    slots: int = 4
    # Buffer regulation is explicitly distinct from a device-encoded finite motion bound.
    assist_mode: str = ASSIST_DISABLED            # the binding passes the unit's configured mode (ace2 default: buffer)
    stop_survives_disconnect: bool = False
    concurrent_slots: bool = False                # serialize the whole unit until concurrency is verified
    max_feed_mm: int = 1500
    max_feed_s: float = 120.0
    feed_speed: int = 50                          # multiACE's ace.py:179 default, unverified for this unit
    retract_speed: int = 50
    request_timeout_s: float = DEFAULT_REQUEST_TIMEOUT_S


class _BadSpeed:
    """A per-move speed outside the declared range, carried to `_validate` for its refusal."""
    def __init__(self, value):
        self.value = value


@dataclass
class _Move:
    """One tracked motion operation on one slot. Assist is one of these: it moves filament (R11)."""
    op_id: str
    kind: str                                     # feeding | rollback | assisting
    deadline: float
    slot: int = 0
    acked: bool = False
    ack_poll: int = -1                            # the poll counter value when the ack landed
    observed_moving: bool = False
    stopping: bool = False
    stop_op: Optional[str] = None
    stop_barrier: int = -1                        # the poll counter when the STOP was acknowledged
    direction: str = "feed"
    superseded: bool = False                      # a stop took over; this record only cleans itself up
    clearing: bool = False                        # recovery move: an error sample before its ack is the OLD error
    origin: Optional[str] = None                  # a stop's: the motion it ended, kept even after that move's
                                                  # record is gone (its late ack drops a superseded move)
    assist_use: Optional[str] = None


@dataclass
class _HeldTail:
    """RB-31 B1: openACE stopped this slot while the unit was still feeding a spent spool, so the tail
    may be gripped in the feeder. Session-scoped; `done` is a release's MOTION_DONE awaiting the stop
    confirmation that drops the note (R2b)."""
    session: int
    done: bool = False
    release_op: Optional[str] = None


# The configured assist mode, as the unit contract's assist kind.
ASSIST_KINDS = {ASSIST_BUFFER: ASSIST_KIND_BUFFER, ASSIST_DEVICE_BOUNDED: ASSIST_KIND_BOUNDED,
                ASSIST_DISABLED: ASSIST_NONE}


class AceRuntime(BurstSamplingMixin, TelemetryMixin, StopEngine):
    profile = None
    unit_id = ""
    _sensor_log = None

    def __init__(self, unit_id: str, session, config: Optional[AceConfig] = None,
                 now: Callable[[], float] = time.monotonic,
                 usb_serial: Optional[str] = None, location_bound: bool = False,
                 slot_text: Optional[Callable[[int], str]] = None) -> None:
        self.unit_id = unit_id
        # 0-based slot -> "ACE A slot 2", for the stop log lines (TIP-02 §6 step 1).
        self.slot_text = slot_text
        self.session = session
        self.config = config or AceConfig()
        self._now = now
        self._usb_serial = usb_serial
        # The operator bound this unit to a PLACE with `usb_path:`, the approved fallback for a unit
        # that exposes no serial number (Global Constraint 6). Identification then has nothing to
        # verify and says so, rather than refusing a binding openACE itself offers; the limitation --
        # that a different unit in that port satisfies the binding -- is carried in status by
        # `IdentityRecord`, which is where it belongs.
        self._location_bound = bool(location_bound)
        self.identity = None          # type: Optional[UnitIdentity]
        self._subs = []               # type: List[Callable[[Event], None]]
        # The transport session this driver has been told it is on. Only a disconnect naming an EARLIER
        # session than this one is obsolete (I4); -1 until the first connect notice arrives.
        self._session_id = -1
        self._seq = 0
        self._poll = 0
        self._status = UnitStatus([])         # nothing observed yet: every slot is unknown
        self._present = [None] * self.config.slots  # no observed level yet: cold presence is not an insertion
        self._dryer = DryerControl(self)
        self._sensor_log = None       # type: Optional[SensorLog]   # DRY-02, at most one, never saved
        self._reported_presence = [None] * self.config.slots   # tri-state, as the last accepted sample said
        self._normalize = self.profile.normalize
        self._moves = {}              # type: Dict[int, _Move]
        # A stop is its own obligation with its own record (R42). Keeping it in `_moves` meant a
        # superseded feed's late callback could pop the entry the stop was waiting on, and the stop
        # would never be confirmed -- the unit would be left moving with nothing watching it.
        self._stops = {}              # type: Dict[int, _Move]
        self.stop_request_ids = {}    # type: Dict[str, int]   # op_id -> the request that carried it
        self._fault = None            # type: Optional[str]
        self._status_in_flight = False
        self._connected = False
        self._tail_watch = None       # type: Optional[Dict[str, Any]]   # RB-31: one spent slot per unit
        self._held_tails = {}         # type: Dict[int, _HeldTail]
        self._init_stop_engine()
        self._init_telemetry()
        self._init_burst_sampling()

    # ------------------------------------------------------------------ connect / identify
    def open(self, on_done: Callable[[OpenReport], None]) -> None:
        """Connect, identify, take one status sample. Read-only: nothing here can move filament.

        The profile's identity strategy is the only generation-specific workflow; status shape,
        motion bookkeeping and events are shared by the runtime.
        """
        def opened(ok, reason):
            if not ok:
                self._connected = False
                self._fault = reason
                on_done(OpenReport(False, "cannot open %s: %s" % (self.unit_id, reason)))
                return
            self._connected = True
            self._fault = None
            self.profile.identity.identify(self, on_done)

        self.session.connect(opened)

    def _mapping(self, result, method, on_done):
        """The reply's `result` as a dict, or a named refusal (I5).

        A device is not obliged to answer in the shape openACE expects, and the V1 codec passes
        `result` through unvalidated. Reading `.get(...)` off a list here raised straight out of a
        driver callback, which in production runs inside `reactor.register_async_callback` -- so the
        exception escaped into Klipper's reactor instead of failing the unit. The status path already
        answers "all unknown" to a non-dict (`openace/drivers/status.py`); identification refuses.
        """
        payload = result.response.result if result.response is not None else None
        if not isinstance(payload, dict):
            self._finish_open(on_done, OpenReport(
                False, "unit %s: the device answered %s with %s, not the object openACE expects; it "
                       "cannot be identified" % (self.unit_id, method, type(payload).__name__)))
            return None
        return payload

    def _uid(self, got, on_done):
        """The firmware UID triple, or a named refusal: a non-numeric UID is malformed data, not zero."""
        try:
            return (int(got.get("uid1", 0)), int(got.get("uid2", 0)), int(got.get("uid3", 0)))
        except (TypeError, ValueError):
            self._finish_open(on_done, OpenReport(
                False, "unit %s: the device reported a firmware UID openACE cannot read (%r, %r, %r); "
                       "it cannot be identified" % (self.unit_id, got.get("uid1"), got.get("uid2"),
                                                    got.get("uid3"))))
            return None

    def _request(self, method, params, on_result, on_done) -> None:
        """Send, and treat an immediate refusal as the failure it is rather than waiting for a reply
        that was never queued (R11)."""
        accepted = self.session.send(method, params, self.config.request_timeout_s, on_result)
        if not accepted.ok:
            self._finish_open(on_done, OpenReport(
                False, "unit %s: %s could not be sent: %s" % (self.unit_id, method, accepted.error)))

    def read_feed_counters(self, on_done: Callable[[Optional[List[Any]], str], None]) -> None:
        """Read-only diagnostic: the device's per-slot feed counters right now (`get_feed_info`), raw.

        Observation tier only; it never commands motion and never touches a move's telemetry record.
        `on_done(rows, error)` runs on the reactor with the device's rows (or None and a reason). It
        exists to learn whether the counters grow monotonically through one assist session
        (docs/design/2026-09-28-feed-retry.md)."""
        def finish(result):
            if result is None or not result.ok:
                on_done(None, getattr(result, "error", None) or "read failed")
                return
            payload = result.response.result
            rows = payload.get("feed_info") if isinstance(payload, dict) else None
            on_done(rows if isinstance(rows, list) else None, "" if isinstance(rows, list) else "no feed_info rows")
        accepted = self.session.send("get_feed_info", {}, self.config.request_timeout_s, finish)
        if not accepted.ok:
            on_done(None, accepted.error)

    def feed_progress(self, slot: int, on_done: Callable[[Any], None]) -> None:
        """The slot's filament encoder count right now: it changes while filament moves and holds
        still when it does not. Read-only (`get_feed_info`); None when the row is not usable."""
        def finish(rows, _error):
            row = rows[slot] if isinstance(rows, list) and 0 <= slot < len(rows) else None
            value = row.get("decoder") if isinstance(row, dict) else None
            ok = (isinstance(value, (int, float)) and not isinstance(value, bool)
                  and (row.get("fields_valid") or {}).get("decoder", True) is not False)
            on_done(float(value) if ok else None)
        self.read_feed_counters(finish)

    def _accept_identity(self, identity: UnitIdentity, on_done) -> bool:
        """Bind, or refuse a unit that is not the one recorded for this configured id."""
        if self.identity is not None and identity.key() != self.identity.key():
            self._finish_open(on_done, OpenReport(
                False, "unit %s: the device on this port identifies as %s but %s was bound here; "
                       "openACE refuses to adopt a different unit -- re-check the cabling, then "
                       "update [openace_unit %s]"
                       % (self.unit_id, identity.key(), self.identity.key(), self.unit_id)))
            return False
        self.identity = identity
        if self.profile.measures_travel and not self._probe_counters_qualified():
            logging.warning("openace: %s: %s", self.unit_id, self._probe_counter_status()["reason"])
        return True

    def _finish_open(self, on_done, report):
        if not report.ok:
            self._end_sensor_log("unit closed: identification failed")
            self._connected = False
            self._fault = report.reason
            self.session.close("identification failed")
        on_done(report)

    def close(self, reason: str = "closed") -> None:
        # A renewal closes and reopens the same unit: a new session, not a closed unit.
        self._end_sensor_log(SESSION_CHANGED if reason == "renewal" else "unit closed: %s" % reason)
        self._cancel_all_burst_windows(reason)
        self._telemetry_session_lost()
        self._connected = False
        self.session.close(reason)

    # ------------------------------------------------------------------ FilamentUnit
    def capabilities(self) -> UnitCapabilities:
        cfg = self.config
        return UnitCapabilities(rfid=self.profile.rfid, dryer=self.profile.dryer,
                                max_feed_mm=cfg.max_feed_mm, max_feed_s=cfg.max_feed_s,
                                concurrent_slots=cfg.concurrent_slots,
                                stop_survives_disconnect=(cfg.stop_survives_disconnect and cfg.assist_mode != ASSIST_BUFFER),
                                slots=cfg.slots,
                                measures_travel=self.profile.measures_travel,
                                assist_probe_travel=self._probe_counters_qualified(),
                                assist=AssistCaps(
                                    kind=ASSIST_KINDS.get(cfg.assist_mode, ASSIST_NONE),
                                    rollback=self.profile.assist_rollback,
                                    bounded=self.assist_is_device_bounded(),
                                    required_while_loading=self.profile.assist_required_while_loading),
                                speeds=SpeedCaps(self.SPEEDS_MM_S[0], self.SPEEDS_MM_S[1], int(cfg.feed_speed)),
                                recovers_errors=self.profile.recovers_errors,
                                feeds_unflagged=self.profile.feeds_unflagged,
                                counter_sampling=(CounterSamplingCaps(assist_bursts=True)
                                                  if self.profile.counter_sampling else CounterSamplingCaps()),
                                experimental=self.profile.experimental)

    def _probe_counters_qualified(self):
        if not self.profile.measures_travel:
            return False
        firmware = self.identity.firmware if self.identity is not None else ""
        return firmware in self.profile.unloaded_probe_firmware

    def _probe_counter_status(self):
        firmware = self.identity.firmware if self.identity is not None else ""
        qualified = self._probe_counters_qualified()
        reason = ("this unit does not measure travel" if not self.profile.measures_travel else "" if qualified else (
            "ACE firmware %s is not qualified for probe counters; run the burst experiment to requalify"
            % (firmware or "unknown")))
        return {"qualified": qualified, "firmware": firmware,
                "qualified_firmware": list(self.profile.unloaded_probe_firmware), "reason": reason}

    def assist_is_device_bounded(self) -> bool:
        """Always False for ACE 2, and not a configuration question (R21).

        This capability tells the coordinator it may leave assist running without a host watchdog. On
        ACE 2 there is no wire mechanism to leave it bounded: `start_feed_assist` encodes the length
        field as ZERO whatever is asked for -- `openace/protocol/v2.py:203-209` builds
        `pb_uint32(3, 0)`, which `tests/protocol/test_v2.py` asserts on the emitted bytes. Until a
        mechanism that actually carries a bound is demonstrated on the wire, a configuration option
        claiming one would be a lie the coordinator would act on.
        """
        return False

    def slot_report(self) -> List[Dict[str, Any]]:
        """Last status observation, with configured and firmware identities kept separate."""
        return [{"index": index, "present": entry.present,
                 "has_identity": False,
                 "firmware_identified": entry.firmware_identified,
                 "motion": entry.motion, "slot_state": entry.motion_word,
                 "filament_state": entry.filament_state, "filament": entry.filament_word,
                 "telemetry": self.telemetry_report(index)}
                for index in range(self.config.slots)
                for entry in (self._status.slot(index),)]

    def motion_diagnostics(self):
        return {str(slot): {"stop": dict(self._stop_diagnostics.get(slot, {})),
                            "direction": self._moves[slot].direction if slot in self._moves else None,
                            "armed": slot in self._moves and self._moves[slot].kind == "assisting",
                            "raw_slot_word": self._status.slot(slot).motion_word,
                            "start_written_at": getattr(self.session, "delivery_time", lambda h: None)(self._last_start.get(slot))}
                for slot in range(self.config.slots)}

    def snapshot(self) -> UnitSnapshot:
        """Unknown is reported as unknown (R4).

        Before this driver has a status sample, and for any slot the device did not describe, `motion` is
        `"unknown"` -- which `SlotSnapshot.known_idle` answers False for. A stop is confirmed only
        against `known_idle`, so an absent report can never be read as "it has stopped".

        REL-04 F1: the same object is handed back while nothing it is built from has changed: `_seq`
        (every sample and every event; `_status` is replaced only with a bump, and is compared by object
        as well), the transport session and its link, `_connected` and `_fault` (both can change without a
        bump), and the identity and config objects. Values are compared with `==`, objects with `is`.
        Its `slots` is a tuple, so a reader cannot change the shared snapshot.
        """
        session = self.session
        key = (self._seq, session.session, session.connected, self._connected, self._fault)
        cached = self.__dict__.get("_snapshot_cache")
        if (cached is not None and cached[0] == key and cached[1] is self.identity
                and cached[2] is self._status and cached[3] is self.config):
            return cached[4]
        snap = self._build_snapshot()
        self._snapshot_cache = (key, self.identity, self._status, self.config, snap)
        return snap

    def _build_snapshot(self) -> UnitSnapshot:
        """A fresh snapshot, never cached (`snapshot()` decides when one is needed)."""
        slots = []
        for index in range(self.config.slots):
            entry = self._status.slot(index)
            slots.append(SlotSnapshot(index, entry.present, False, entry.motion,
                                      None, entry.firmware_identified,
                                      entry.filament_state, entry.filament_word, tag=entry.tag,
                                      motion_word=entry.motion_word))
        return UnitSnapshot(self.unit_id, self.session.session, self._seq,
                            self._connected and self.session.connected, tuple(slots), self._fault,
                            self._device_identity())

    def _device_identity(self) -> Optional[DeviceIdentity]:
        identity = self.identity
        if identity is None:
            return None
        return DeviceIdentity(identity.key(), model=self.profile.model_name, firmware=identity.firmware or "",
                              serial=identity.usb_serial or "")

    def diagnostics(self) -> Dict[str, Any]:
        """Plain, JSON-safe device detail for status and logs (the unit contract). Never core logic."""
        return {"slots": self.slot_report(), "motion": self.motion_diagnostics(),
                "probe_counters": self._probe_counter_status()}

    def set_activity_listener(self, listener: Optional[Callable[[], None]]) -> None:
        self.activity_callback = listener if listener is not None else (lambda: None)

    SPEEDS_MM_S = (1, 100)     # what `feed_filament`/`unwind_filament` accept (`capabilities().speeds`)

    def feed(self, slot: int, length_mm: int, timeout_s: float, op_id: str,
             speed_mm_s: Optional[int] = None) -> OpResult:
        """`speed_mm_s` overrides the configured feed speed for this one move: the fast first leg of a
        load over a known route (operator, 2026-09-20)."""
        return self._move("feed_filament", "feeding", slot, length_mm, timeout_s, op_id,
                          self._speed(speed_mm_s, self.config.feed_speed))

    def feed_regardless(self, slot: int, length_mm: int, timeout_s: float, op_id: str,
                        speed_mm_s: Optional[int] = None) -> OpResult:
        """A tracked feed whatever the slot's filament flag says (OPENACE_UNIT_FEED): the unit accepts a feed
        on a slot it reads as empty, which pushes the last of a spool out of its gears. Registered and settled
        as any other move, so its status samples are this operation's motion, not motion after a stop
        (hardware 2026-12-07: an untracked feed was stopped as unexpected motion within a second)."""
        if not self.profile.feeds_unflagged:
            return OpResult(False, op_id, UNSUPPORTED)
        return self._move("feed_filament", "feeding", slot, length_mm, timeout_s, op_id,
                          self._speed(speed_mm_s, self.config.feed_speed), allow_empty=True)

    def retract(self, slot: int, length_mm: int, timeout_s: float, op_id: str,
                speed_mm_s: Optional[int] = None) -> OpResult:
        return self._move("unwind_filament", "rollback", slot, length_mm, timeout_s, op_id,
                          self._speed(speed_mm_s, self.config.retract_speed))

    def _speed(self, override, default):
        """The declared range, enforced: an override outside it is passed on as-is for `_move` to
        refuse, never silently replaced by the default."""
        if override is None:
            return default
        low, high = self.SPEEDS_MM_S
        if (isinstance(override, bool) or not isinstance(override, (int, float))
                or not math.isfinite(float(override)) or not low <= override <= high):
            return _BadSpeed(override)
        return int(override)

    CLEAR_ERROR_MM = 1
    # Errors a 1 mm retract may clear on its own. `motor_error` is left out on purpose: the motor
    # failed to make progress, and driving it again could worsen a mechanical fault (Codex, 2026-09-26).
    CLEARABLE_ERRORS = ("assist_error", "feed_error", "rollback_error", "preload_error")

    def recover_error(self, slot: int, op_id: str) -> OpResult:
        """The unit contract's error recovery (`capabilities().recovers_errors`)."""
        if not self.profile.recovers_errors:
            return OpResult(False, op_id, UNSUPPORTED)
        return self._clear_error(slot, op_id)

    def unload_to_park(self, slot: int, op_id: str) -> OpResult:
        """ACE units have no native unload-to-park operation (`capabilities().park`)."""
        return OpResult(False, op_id, UNSUPPORTED)

    def _clear_error(self, slot: int, op_id: str) -> OpResult:
        """Take a slot out of a latched error state (live 2026-09-26: slot 2 stuck in `assist_error`).

        The ACE 2 has no clear-error command, and a stop does NOT clear an error -- for `assist_error`
        it does nothing at all -- so a stop issued to an errored slot can never be confirmed, and
        recovery deadlocks until the unit is power-cycled. What does clear it is starting a new
        operation on the slot: a feed or rollback is admitted from any error state and overwrites it
        (ace2-pro-firmware-research docs/09 section 5). This sends the smallest one, a 1 mm rollback,
        tracked like any other move so its completion is observed.

        Admitted only when the device's latest status REPORTS this slot in error, and nothing else is
        moving or being captured on the unit. The slot's stop obligation is kept: the caller confirms
        a fresh stop on the now-ready slot, exactly as for any other stop."""
        if not self._usable(slot):
            return OpResult(False, op_id, self._unusable_reason(slot))
        entry = self._status.slot(slot)
        if entry.motion != "error":
            return OpResult(False, op_id, "slot %d is not in an error state (%s)" % (slot, entry.motion_word))
        if entry.motion_word not in self.CLEARABLE_ERRORS:
            return OpResult(False, op_id, "%s:%d reports %s, which openACE will not drive through; inspect "
                            "the unit, then power-cycle it" % (self.unit_id, slot, entry.motion_word))
        # Unexplained motion on THIS slot is usually the error itself (a slot that reported an error
        # after a confirmed stop); anywhere else on the unit it is unresolved work, and waits.
        if self._moves or self._captures or any(other != slot for other in self._unexpected_motion):
            return OpResult(False, op_id, "%s has motion, a capture or unexplained motion in flight"
                            % self.unit_id)
        if any(other != slot for other in self._stops):
            return OpResult(False, op_id, "another slot on %s is being stopped" % self.unit_id)
        why = self._supersede_acknowledged_stop(slot, op_id)
        if why:
            return OpResult(False, op_id, why)
        bound = min(self.config.request_timeout_s + 5.0, self.config.max_feed_s)
        self._moves[slot] = _Move(op_id, "rollback", self._now() + bound, slot=slot, direction="rollback",
                                  clearing=True)
        self._tail_slot_moved(slot, op_id, takeover=False)   # 1 mm does not free a gripped tail
        move = self._moves[slot]
        accepted = self.session.send("unwind_filament", {"index": slot, "length": self.CLEAR_ERROR_MM,
                                                         "speed": int(self.config.retract_speed)},
                                     self.config.request_timeout_s,
                                     lambda r: self._on_ack(slot, op_id, r), op_id=op_id,
                                     parent_op=self.parent_of(op_id))
        if not accepted.ok:
            self._moves.pop(slot, None)
            return OpResult(False, op_id, "the request was not sent: %s" % accepted.error)
        self.activity_callback()
        return OpResult(True, op_id)

    def _stop_runtime_prepare(self, slot):
        """Invalidate ordinary move state before StopEngine submits the safety stop."""
        # RB-31 A2: openACE stopping a spent slot is not the unit letting go of its tail.
        self._end_tail_watch(slot, "stopped by openACE", held=True)
        if not self._usable(slot):
            return None
        self._suspend_burst_slot(slot)
        if slot in self._captures:
            self._telemetry_invalidate(slot, "safety stop interrupted observation")
        move = self._moves.get(slot)
        if move is not None:
            # Invalidate this operation's UNSENT motion before the stop goes out (R29). A feed still
            # sitting in the queue behind a blocked writer would otherwise be written after the stop and
            # start the unit moving again -- the exact opposite of what a stop is for.
            cancelled = self.session.cancel_operation(move.op_id, reason="superseded_by_stop")
            if cancelled:
                logging.info("openace: %s: dropped %d unsent request(s) of %s before stopping",
                             self.unit_id, cancelled, move.op_id)
            move.superseded = True
        return move.op_id if move is not None else None

    def _new_stop_record(self, slot, op_id, origin):
        return _Move(op_id, "stopping",
                     self._now() + max(self.config.max_feed_s, self.config.request_timeout_s + 1.0),
                     slot=slot, stopping=True, stop_op=op_id, origin=origin)

    def assist(self, slot: int, on: bool, op_id: str, direction: str = "feed",
               purpose: Optional[str] = None) -> OpResult:
        if direction not in ("feed", "rollback"):
            return OpResult(False, op_id, "assist direction must be feed or rollback")
        if on and purpose not in (AssistUse.UNLOADED_PROBE, AssistUse.REGULATED_PULL):
            return OpResult(False, op_id, "assist purpose must be unloaded_probe or regulated_pull")
        if on and direction == "rollback" and not self.profile.assist_rollback:
            return OpResult(False, op_id, "rollback assist is unsupported on ACE V1")
        if on and self.config.assist_mode == ASSIST_DISABLED:
            return OpResult(False, op_id,
                            "feed assist is disabled on %s. Buffer regulation is not a length bound "
                            "or a stop-on-disconnect guarantee. Set "
                            "assist_mode in [openace_unit %s] once the hardware check has passed."
                            % (self.unit_id, self.unit_id))
        if not self._usable(slot):
            return OpResult(False, op_id, self._unusable_reason(slot))
        if on:
            busy = self._busy_reason(slot)
            if busy:
                return OpResult(False, op_id, busy)
            params = {"index": slot}
            # Buffer assist remains tracked until explicit confirmed off. Its request is deadline-
            # bounded, but the physical mode is not; a host timer must not cut off a printing head.
            self._moves[slot] = _Move(op_id, "assisting", (float("inf") if self.config.assist_mode == ASSIST_BUFFER
                                      else self._now() + self.config.max_feed_s), slot=slot,
                                      direction=direction, assist_use=purpose)
            self._tail_slot_moved(slot, op_id)
            move = self._moves[slot]
            self._telemetry_start(slot, move, None, None)
            accepted = self.session.send("start_feed_assist" if direction == "feed" else "start_rollback_assist", params, self.config.request_timeout_s,
                                         lambda r: self._on_ack(slot, op_id, r), op_id=op_id, parent_op=self.parent_of(op_id))
            if not accepted.ok:
                self._moves.pop(slot, None)
                self._telemetry_refused(slot, accepted.error)
                return OpResult(False, op_id, "the request was not sent: %s" % accepted.error)
            if self._telemetry_submitted(slot, move, accepted.handle):
                self._track_start(slot, accepted)
            return OpResult(True, op_id)
        pending_stop = self._stops.get(slot)
        if pending_stop is not None:
            # A stop is already unresolved on this slot (M4). Overwriting its record would make
            # `_on_stop_ack` and `_settle_move` ignore the first stop's ack and its confirmation
            # barrier -- the first caller would never hear either outcome, and the slot's only
            # evidence that motion ended would be the one that was thrown away.
            return OpResult(False, op_id,
                            "a stop is already in flight on %s:%d (%s) and has not been confirmed"
                            % (self.unit_id, slot, pending_stop.stop_op))
        return self.stop(slot, op_id)

    def subscribe(self, callback: Callable[[Event], None]) -> None:
        self._subs.append(callback)

    # ------------------------------------------------------------------ polling
    def next_poll_interval(self) -> float:
        """How long until this unit should be polled again.

        0.5 Hz is the background heartbeat. A unit with an operation in flight is not background work:
        it polls at 5 Hz until that operation completes or its deadline passes, and then falls back on
        its own. Acknowledged buffer assist uses background cadence even while its owner persists;
        start/stop requests retain their deadlines and active confirmation cadence.
        """
        # An UNRESOLVED STOP is in-flight work too (R47): the confirmation openACE is waiting for
        # arrives in a status sample, so slowing down here would be slowing down the very evidence.
        active = any(m.kind != "assisting" or not m.acked or self.config.assist_mode != ASSIST_BUFFER
                     for m in self._moves.values())
        if active or self._stops or self._burst_windows:
            return ACTIVE_POLL_S
        # A spent slot is watched closely enough to act within a few millimetres of printing.
        return 0.5 if getattr(self, "_tail_watch", None) is not None else IDLE_POLL_S

    def poll(self) -> None:
        """One status sample. Called from a reactor timer; never more than one in flight.

        This is also where the transport's reactor-side housekeeping runs, so request deadlines expire
        even when a writer is blocked on hardware flow control (R6).
        """
        self.session.tick()
        self._service_burst_sampling()
        self._expire_moves()
        self.service_stops()
        if self._sensor_log is not None:
            # Before the early return, so a log ends on time even while a status read is in flight.
            self._sensor_log.tick(self._now())
        if not self._connected or self._status_in_flight:
            return
        self._poll += 1
        poll_id = self._poll
        accepted = self.session.send("get_status", {}, self.config.request_timeout_s,
                                     lambda r: self._on_status(poll_id, r))
        if not accepted.ok:
            # Admission failure gives no observation, just like a failed response. Use the
            # same consecutive-failure policy; active assist cannot continue indefinitely
            # on cached readings merely because a heartbeat never reached the wire.
            self._fault = "status request refused: %s" % accepted.error
            logging.info("openace: %s: %s", self.unit_id, self._fault)
            self._on_status(poll_id, accepted)
            return
        self._status_in_flight = True

    @staticmethod
    def parent_of(op_id: Optional[str]) -> Optional[str]:
        """The operation token a sub-op id belongs to, parsed ONCE at submission (R46).

        Sub-ops are named `<operation>:<phase>`, so the token is everything before the first colon. It
        is stored on the request and matched by EQUALITY afterwards: comparing strings at cancel time
        would make `op-1` match `op-10`, and a cancel that takes the wrong request is worse than one
        that takes none.
        """
        if not op_id:
            return None
        return op_id.split(":", 1)[0]

    def cancel_pending(self, op_id: str) -> int:
        """Invalidate this operation's queued-but-unwritten requests (R28, R46).

        Matched on the parent token each request carries, so every phase of the operation is covered --
        the feed, its stop, its status reads -- and nothing belonging to another operation is.
        """
        for slot, capture in list(self._captures.items()):
            if self.parent_of(capture[2]) == self.parent_of(op_id):
                self._telemetry_invalidate(slot, "operation aborted")
        return self.session.cancel_operation(self.parent_of(op_id), reason="aborted")

    def has_active_operation(self) -> bool:  # noqa: D401
        """Is anything moving, or believed to be? Used to authorise a renewal (R16).

        Deliberately not "is anything outstanding": an acknowledged feed has nothing outstanding and is
        still moving, and that is exactly the case a renewal must not interrupt.
        """
        return (bool(self._moves) or bool(self.stop_obligations()) or bool(self._captures)
                or bool(self._burst_windows))

    def on_connection(self, event) -> None:
        """Wired to the transport's connection callback by the binding.

        Both directions matter (R16): a reconnect clears the fault and lets the driver be polled again,
        and only a fresh identification (through `open`) makes the unit usable.
        """
        if self._sensor_log is not None:
            self._sensor_log.on_connection(event)
        if event.connected:
            self._forget_tails("session changed")
            self._cancel_all_burst_windows("session changed")
            self._telemetry_session_lost()
            self._connected = True
            self._fault = None
            self._session_id = event.session          # the session this driver now believes it is on
            self._status = UnitStatus([])         # nothing observed on this session yet
            # The reported-presence comparison restarts with the status: the snapshot now says
            # unknown, so the first sample of the new session must announce whatever it says, even if it
            # equals the old session's last word. `_present` keeps its own insertion/removal semantics.
            self._reported_presence = [None] * self.config.slots
            self._reset_stop_session()
            self._status_in_flight = False
            self._emit(EventKind.CONNECTION_RESTORED, None, {"reason": event.reason})
            return
        # A disconnect names the session that ENDED (I4). It is obsolete only when this driver has
        # already been told about a LATER session: comparing against the transport's live counter
        # instead dropped the disconnect from a reconnect, because `connect()` closes and then bumps
        # the counter again before the marshalled notice ever runs -- leaving every move this driver
        # had in flight waiting on a session that was gone.
        if event.session < self._session_id:
            return                                    # an obsolete disconnect (R41)
        self._forget_tails("disconnected")
        self._telemetry_session_lost()
        self._cancel_all_burst_windows("connection lost")
        self._connected = False
        self._fault = event.reason or "connection lost"
        self._disconnect_stops(event.session)
        for slot, move in list(self._moves.items()):
            self._moves.pop(slot, None)
            doing = {"assisting": "feeding", "rollback": "pulling filament back",
                     "feeding": "feeding"}.get(move.kind, move.kind)
            self._possibly_executed(slot, move.op_id,
                                    "connection lost while the ACE was %s; it may have moved a little "
                                    "further before it stopped" % doing)
        self._emit(EventKind.CONNECTION_LOST, None, {"reason": self._fault})

    # ------------------------------------------------------------------ internals
    def _move(self, method: str, kind: str, slot: int, length_mm, timeout_s, op_id: str,
              speed: int, allow_empty: bool = False, tail_release: bool = False) -> OpResult:
        if not self._usable(slot):
            return OpResult(False, op_id, self._unusable_reason(slot))
        bad = self._validate(length_mm, timeout_s, speed)
        if bad:
            return OpResult(False, op_id, bad)
        busy = self._busy_reason(slot)
        if busy:
            return OpResult(False, op_id, busy)
        if not self._present[slot] and not allow_empty:
            return OpResult(False, op_id, "slot %d reports no filament" % slot)
        bound = min(float(timeout_s), self.config.max_feed_s)
        self._moves[slot] = _Move(op_id, kind, self._now() + bound, slot=slot,
                                  direction="rollback" if kind == "rollback" else "feed")
        self._tail_slot_moved(slot, op_id, release=tail_release)
        move = self._moves[slot]
        self._telemetry_start(slot, move, int(length_mm), None)
        accepted = self.session.send(method, {"index": slot, "length": int(length_mm),
                                              "speed": int(speed)},
                                     self.config.request_timeout_s,
                                     lambda r: self._on_ack(slot, op_id, r), op_id=op_id, parent_op=self.parent_of(op_id))
        if not accepted.ok:
            # An immediate refusal is the end of this operation: clear the tracking now rather than
            # leaving a move that nothing will ever complete (R11).
            self._moves.pop(slot, None)
            self._telemetry_refused(slot, accepted.error)
            return OpResult(False, op_id, "the request was not sent: %s" % accepted.error)
        if self._telemetry_submitted(slot, move, accepted.handle):
            self._track_start(slot, accepted)
        return OpResult(True, op_id)

    def _validate(self, length_mm, timeout_s, speed) -> str:
        """Finite, positive, within the configured bound (R11)."""
        if isinstance(speed, _BadSpeed):
            low, high = self.SPEEDS_MM_S
            return "speed must be %d..%d mm/s, got %r" % (low, high, speed.value)
        for name, value in (("length", length_mm), ("timeout", timeout_s), ("speed", speed)):
            if not isinstance(value, (int, float)) or isinstance(value, bool) \
                    or not math.isfinite(float(value)) or float(value) <= 0:
                return "%s must be a finite positive number, got %r" % (name, value)
        if float(length_mm) > self.config.max_feed_mm:
            return "length %s mm is outside 1..%d for %s" % (length_mm, self.config.max_feed_mm,
                                                             self.unit_id)
        return ""

    def _busy_reason(self, slot: int) -> str:
        """With `concurrent_slots` off the WHOLE UNIT serialises, not just the slot (R11).

        Concurrency across slots is a capability that has never been verified on either generation, so
        the default refuses a second motion command anywhere on the unit while one is outstanding.
        """
        if slot in self._captures or (self._captures and not self.config.concurrent_slots):
            return "per-move telemetry capture pending"
        if slot in self._unexpected_motion or (self._unexpected_motion and not self.config.concurrent_slots):
            return "unexpected motion after stop; recover before starting motion"
        if slot in self._stops:
            return "slot %d is being stopped under %s" % (slot, self._stops[slot].stop_op)
        if slot in self._moves:
            return "slot %d is already moving under %s" % (slot, self._moves[slot].op_id)
        if not self.config.concurrent_slots and self._stops:
            other = sorted(self._stops)[0]
            return ("unit %s has an unresolved stop on slot %d (%s); no slot may move until it is "
                    "confirmed" % (self.unit_id, other, self._stops[other].stop_op))
        if self._stop_obligations:
            return "unit %s has not confirmed that slots %s stopped; nothing may move until it does" % (
                self.unit_id, sorted(self._stop_obligations))
        if not self.config.concurrent_slots and self._moves:
            other = sorted(self._moves)[0]
            return ("unit %s serialises motion (concurrent slots unverified): slot %d is busy under %s"
                    % (self.unit_id, other, self._moves[other].op_id))
        return ""

    def _usable(self, slot: int) -> bool:
        return self._connected and self.session.connected and 0 <= slot < self.config.slots

    def _unusable_reason(self, slot: int) -> str:
        if not (0 <= slot < self.config.slots):
            return "slot %d does not exist on %s (%d slots)" % (slot, self.unit_id, self.config.slots)
        return "unit %s is not connected%s" % (self.unit_id, ": %s" % self._fault if self._fault else "")

    def _on_ack(self, slot: int, op_id: str, result: Result) -> None:
        """A motion command's acknowledgement. NEVER stop evidence (R41).

        A superseded feed's late callback touches only its own record, and only while that record is
        still the live one: it can neither pop nor fault the stop that superseded it (R42).
        """
        move = self._moves.get(slot)
        if move is None or move.op_id != op_id:
            return                                        # a superseded operation's ack
        if move.superseded:
            self._moves.pop(slot, None)                   # it was cancelled; nothing to report
            return
        if result.ok:
            # `move.op_id == op_id` is already established by the guard above; this branch runs only
            # for a live, non-superseded ack.
            move.acked, move.ack_poll = True, self._poll
            if move.kind == "assisting":
                self._emit(EventKind.ASSIST_READY, op_id, {"slot": slot})
            return
        self._moves.pop(slot, None)
        reason = result.error or (result.response.msg if result.response else "rejected")
        # A transport error is never evidence about the motor (R41): a rejection the unit actually
        # sent means it did not start, but a timeout, a lost session or an unknown delivery mean only
        # that openACE does not know -- and then the unit holds a stop obligation (track 1, I1).
        if self._not_submitted(result):
            self._emit(EventKind.MOTION_FAULT, op_id,
                       {"slot": slot, "reason": "the unit rejected %s: %s" % (move.kind, reason),
                        "stop_confirmed": False, "failure_class": FailureClass.NOT_SUBMITTED})
            return
        self._possibly_executed(slot, op_id, "the unit did not acknowledge %s: %s" % (move.kind, reason))

    def _not_submitted(self, result: Result) -> bool:
        """True only when the command definitely did not run: the unit answered with a refusal, or
        the transport never wrote it. Anything else -- a timeout after the write, a lost session, an
        unknown delivery -- is possibly executed."""
        if not result.error:
            return True                               # a real response with a non-success code
        if result.error == ERR_NO_ID or result.error.startswith(ERR_ENCODE):
            return True                               # refused by the transport before the write
        handle = getattr(result, "handle", 0)
        cancelled = getattr(self.session, "cancelled_before_write", None)
        return bool(handle) and cancelled is not None and bool(cancelled(handle))

    def _possibly_executed(self, slot: int, op_id: str, reason: str) -> None:
        """A motion the unit may have run, whose end nobody observed (track 1, I1). The stop obligation
        is installed BEFORE the fault is emitted, so no caller -- and no admission check -- can see the
        failure without it; only a confirmed stop on this slot clears it (`_settle_stop`)."""
        self._stop_obligations.add(slot)
        self._emit(EventKind.MOTION_FAULT, op_id,
                   {"slot": slot, "reason": reason, "stop_confirmed": False,
                    "failure_class": FailureClass.POSSIBLY_EXECUTED})

    # Consecutive failed status polls tolerated before the unit is faulted and an assisting slot
    # gets a MOTION_FAULT. Live 2026-09-20: ONE 3 s timeout during an auto-advance load ended a
    # print; the ACE answered the next poll. Roughly STATUS_FAILURE_TOLERANCE x the poll period.
    # 2026-11-27: the unit drops single replies routinely while an assist is feeding, and three in a
    # row (about 9 s) happened by chance and failed loads whose filament was moving fine.
    STATUS_FAILURE_TOLERANCE = 6

    def _on_status(self, poll_id: int, result: Result) -> None:
        self._status_in_flight = False
        if not result.ok:
            self._stop_status_failed()
            stats = getattr(self.session, "stats", None)       # REL-04 F6: counted per unit
            if stats is not None:
                stats.status_read_failed()
            self._status_failures = getattr(self, "_status_failures", 0) + 1
            if self._status_failures < self.STATUS_FAILURE_TOLERANCE:
                self._status_retry_hint = "status read failed: %s (%d/%d, retrying)" % (
                    result.error, self._status_failures, self.STATUS_FAILURE_TOLERANCE)
                return
            if result.error:
                self._fault = "status read failed: %s (%d consecutive)" % (result.error, self._status_failures)
            for slot, move in list(self._moves.items()):
                if move.kind == "assisting" and self.config.assist_mode == ASSIST_BUFFER:
                    self._emit(EventKind.MOTION_FAULT, move.op_id,
                               {"slot": slot, "reason": self._fault or "assist status unavailable",
                                "stop_confirmed": False})
            return
        self._status_failures = 0
        if self._sensor_log is not None:
            self._sensor_log.on_status(result.response, self._now())
        self._apply_status(result.response.result, poll_id)

    def dryer_status(self):
        return self._dryer.status()

    # ------------------------------------------------------------------ sensor log (DRY-02)
    def start_sensor_log(self, label: str, interval_s: int, minutes: int,
                         sink: Callable[[Dict[str, Any]], None], on_end: Callable[[str, int], None],
                         wall: Callable[[], float]) -> OpResult:
        """Record this unit's dryer sensors every `interval_s` for `minutes` (DRY-02 §1.2). `label` is
        the unit as a person reads it ("ACE B"); every refusal uses it."""
        if not getattr(self.profile, "dryer_humidity", False):
            return OpResult(False, "", "%s reports no humidity" % label)
        if not (self._connected and self.session.connected):
            return OpResult(False, "", "%s is not connected" % label)
        if self._sensor_log is not None:
            return OpResult(False, "", "%s is already recording its sensors" % label)
        for name, value, (low, high) in (("INTERVAL", interval_s, LOG_INTERVAL_S),
                                         ("MINUTES", minutes, LOG_MINUTES)):
            if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
                return OpResult(False, "", "%s must be a whole number from %d to %d" % (name, low, high))

        def ended(reason, samples):
            if self._sensor_log is log:
                self._sensor_log = None
            on_end(reason, samples)
        log = SensorLog(self, label, interval_s, minutes, sink, ended, wall)
        self._sensor_log = log
        log.begin()
        return OpResult(True, "")

    def stop_sensor_log(self, reason: str = LOG_STOPPED) -> bool:
        """End the running log (first reason wins). False when none runs."""
        log = self._sensor_log
        if log is None:
            return False
        log.end(reason)
        return True

    def sensor_log_running(self) -> bool:
        return self._sensor_log is not None

    def _end_sensor_log(self, reason: str) -> None:
        if self._sensor_log is not None:
            self._sensor_log.end(reason)

    def set_dryer(self, temperature_c, duration_minutes, on_done):
        """Start (or, with 0/0, stop) the dryer. Never rotates the spool."""
        return self._dryer.set(temperature_c, duration_minutes, on_done)

    TAIL_WATCH_S = 300.0
    # 10 mm was accepted by the unit but did not clear the tail (live 2026-11-27: the tangle switch
    # still tripped); the owner heard a 100 mm feed run on the emptied slot and asked for that. Once
    # the tail has left the gears the rest of the feed turns the feeder on nothing.
    TAIL_ADVANCE_MM = 100
    # RB-31 B2: a held tail's release. The worst case -- openACE stopped the slot the instant it read
    # empty -- is the whole run from the slot sensor to past the gear exit. PLACEHOLDER: about 80 mm to
    # let-go was seen on 2026-11-27, plus clearance; the RB-31 walk 3 measures it once (dev time).
    TAIL_WORST_MM = 90

    def _slot_label(self, slot: int) -> str:
        """The slot as a person names it ("A2"), for log lines; the host supplies it."""
        if self.slot_text is not None:
            try:
                return str(self.slot_text(slot))
            except Exception:
                pass
        return "%s slot %d" % (self.unit_id, slot + 1)

    def watch_spent_slot(self, slot: int) -> None:
        """The spool in `slot` has just run out while its assist feeds a printing head. The unit keeps
        assisting for a while and then lets go with the last of the filament still in its gears: the
        head then pulls against a stopped feeder and the printer's tangle switch pauses the print
        (live 2026-11-27, twice, each time ~80 mm of printing after the slot sensor cleared).

        From now each status sample's assist indicators are logged when they change, and when the unit
        ITSELF reports the assist disengaged the slot is advanced `TAIL_ADVANCE_MM` once, under the
        assist's token. Any stop or move openACE makes on the slot first ends the watch (RB-31): that
        disengage is openACE's own, and a stop leaves the tail held for `release_held_tail`."""
        old = self._tail_watch
        if old is not None:
            self._end_tail_watch(old["slot"], "another slot ran out", held=False)
        move = self._moves.get(slot)
        token = self.parent_of(move.op_id) if move is not None and move.kind == "assisting" else None
        self._tail_watch = {"slot": int(slot), "until": self._now() + self.TAIL_WATCH_S, "seen": None,
                            "engaged": False, "advanced": False, "token": token,
                            "session": self._session_id, "advance_op": None, "reply_poll": None}

    def _end_tail_watch(self, slot: int, why: str, held: bool) -> None:
        """RB-31 A2: openACE acted on the watched slot. The watch ends; an advance not yet written is
        cancelled; a slot stopped before its advance is known done is noted as holding its tail."""
        watch = self._tail_watch
        if watch is None or watch["slot"] != slot:
            return
        self._tail_watch = None
        if watch["advance_op"] is not None:
            try:
                if self.session.cancel_operation(watch["advance_op"], reason="superseded_by_stop") > 0:
                    logging.info("openace: %s: the tail advance was cancelled before it was written (%s)",
                                 self._slot_label(slot), why)
            except Exception:
                logging.exception("openace: cancelling the tail advance failed")
        if not watch["advanced"]:
            logging.info("openace: the watch on %s ended (%s) before the unit let go; the tail was not "
                         "advanced", self._slot_label(slot), why)
        if held and self.profile.feeds_unflagged:
            # A live watch's advance is never known done: that ends the watch (`_observe_tail`).
            self._held_tails[slot] = _HeldTail(self._session_id)
            logging.info("openace: %s: the end of the spool may be held in the unit's feeder; it is "
                         "pushed clear before that head extrudes again", self._slot_label(slot))

    def _tail_slot_moved(self, slot: int, op_id: str, release: bool = False, takeover: bool = True) -> None:
        """A tracked move was installed on `slot`. It ends the watch (openACE is moving the slot
        itself). A release restarts its note's completion; an error clear (`takeover=False`) keeps the
        note; any other move -- an unload, a person's feed -- takes the slot over and drops it."""
        self._end_tail_watch(slot, "openACE moved the slot", held=False)
        note = self._held_tails.get(slot)
        if note is None:
            return
        if release:
            note.done, note.release_op = False, op_id
        elif takeover:
            self._held_tails.pop(slot, None)
        else:
            note.done = False

    def _forget_tails(self, why: str) -> None:
        """A disconnect or a new session: nothing observed on the old session holds."""
        watch = self._tail_watch
        if watch is not None:
            self._end_tail_watch(watch["slot"], why, held=False)
        self._held_tails.clear()

    def _tail_advance_blocked(self, slot: int) -> str:
        """'own': openACE holds a stop on the slot; 'unit': another slot's work in flight (the unit
        serialises motion); '' when the advance may go out."""
        if (slot in self._stops or slot in self._stop_obligations or slot in self._unexpected_motion
                or slot in self._recent_stops):
            return "own"
        if not self.config.concurrent_slots:
            others = (set(self._stops) | set(self._stop_obligations) | set(self._unexpected_motion)
                      | set(self._moves) | set(self._captures)) - {slot}
            if others:
                return "unit"
        return ""

    def _observe_tail(self, status: dict, poll_id: int = 0) -> None:
        watch = self._tail_watch
        if watch is None:
            return
        slot = watch["slot"]
        if watch["session"] != self._session_id:
            self._end_tail_watch(slot, "session changed", held=False)
            return
        if self._now() > watch["until"] or self._present[slot]:
            self._tail_watch = None
            return
        rows = status.get("slots") or []
        word = rows[slot].get("slot_status") if slot < len(rows) and isinstance(rows[slot], dict) else None
        count, held = status.get("feed_assist_count"), status.get("cont_assist_time")
        seen = (word, count)
        if seen != watch["seen"]:
            watch["seen"] = seen
            logging.info("openace: %s: emptied slot %d: state %s, assist count %r, continuous assist time %r",
                         self.unit_id, slot, word, count, held)
        if watch["advanced"]:
            # Known done: the slot reads ready in a sample requested after the unit answered.
            if watch["reply_poll"] is not None and poll_id > watch["reply_poll"] and word == "ready":
                self._tail_watch = None             # known done: nothing is held
            return
        engaged = bool(count) or word in ("assisting", "feeding")
        if engaged:
            watch["engaged"] = True
            return
        if not watch["engaged"]:
            return
        blocked = self._tail_advance_blocked(slot)
        if blocked == "own":
            self._end_tail_watch(slot, "openACE holds a stop on the slot", held=True)
            return
        if blocked:
            return                                  # another slot is busy: the next sample tries again
        watch["advanced"] = True
        if not self.profile.feeds_unflagged:
            logging.info("openace: %s let go of the tail; this unit cannot feed a slot it reads as empty, so "
                         "it was not advanced", self._slot_label(slot))
            self._tail_watch = None
            return
        self._send_tail_advance(slot, watch)

    def _send_tail_advance(self, slot: int, watch: Dict[str, Any]) -> None:
        """`TAIL_ADVANCE_MM` on the slot whatever its filament flag says (the unit accepts it, live
        2026-11-27), under the assist's token so a stop or abort of the assist cancels it unwritten, and
        recorded as the slot's start so a stop waits out its setup window (RB-31 A4)."""
        token = watch["token"]
        op_id = ("%s:tail-advance" % token) if token else "tail-advance:%d:%d" % (slot, self._seq)
        length = int(self.TAIL_ADVANCE_MM)

        def answered(reply):
            logging.info("openace: %s: %d mm feed on slot %d regardless of its filament flag: %r",
                         self.unit_id, length, slot, reply)
            if self._tail_watch is watch and getattr(reply, "ok", False):
                watch["reply_poll"] = self._poll
        sent = self.session.send("feed_filament", {"index": slot, "length": length,
                                                   "speed": int(self.config.feed_speed)},
                                 self.config.request_timeout_s, answered, op_id=op_id,
                                 parent_op=self.parent_of(op_id) if token else None)
        if not sent.ok:
            logging.info("openace: %s: feed on slot %d was not sent: %s", self.unit_id, slot, sent.error)
            return
        watch["advance_op"] = op_id
        self._track_start(slot, sent)

    # ------------------------------------------------------------------ RB-31 B: a held tail
    def holds_tail(self, slot: int) -> bool:
        """Side-effect free: openACE stopped `slot` while the unit was still feeding a spent spool, in
        this session, and the tail has not been released yet."""
        note = self._held_tails.get(slot)
        return (note is not None and note.session == self._session_id and self.profile.feeds_unflagged
                and 0 <= slot < self.config.slots and self._present[slot] is not True)

    def release_held_tail(self, slot: int, timeout_s: float, op_id: str) -> OpResult:
        """Push a held tail clear: one tracked feed of `TAIL_WORST_MM` (completion and stop as `feed`).
        Refused when nothing is held. The note stays until a release's MOTION_DONE is followed by a
        confirmed stop on the slot (R2b)."""
        if not self.holds_tail(slot):
            return OpResult(False, op_id, "slot %d holds no tail" % slot)
        length = min(int(self.TAIL_WORST_MM), int(self.TAIL_ADVANCE_MM))
        return self._move("feed_filament", "feeding", slot, length, timeout_s, op_id,
                          self._speed(None, self.config.feed_speed), allow_empty=True, tail_release=True)

    def _apply_status(self, status: dict, poll_id: int = 0) -> None:
        self._seq += 1
        self._dryer.observe(status)
        self._observe_tail(status, poll_id)
        self._fault = MOTION_AFTER_STOP_FAULT if self._unexpected_motion else None
        self._status = self._normalize(status, self.config.slots)
        for entry in self._status.slots:
            if entry.present != self._reported_presence[entry.index]:
                # Tri-state, including valid -> unknown (an unreadable slot word) and the first sample.
                # Not a removal: `_present` and SLOT_REMOVED below keep their known-edge semantics.
                self._reported_presence[entry.index] = entry.present
                self._emit(EventKind.SLOT_PRESENCE_CHANGED, None, {"slot": entry.index, "present": entry.present})
            if entry.present is None:
                continue                              # the device said nothing about this slot
            was_present = self._present[entry.index]
            self._present[entry.index] = entry.present
            if entry.present is True and was_present is False:
                self._held_tails.pop(entry.index, None)      # a new spool: nothing is held any more
                self._emit(EventKind.SLOT_INSERTED, None, {"slot": entry.index})
            elif was_present is True and entry.present is False:
                self._emit(EventKind.SLOT_REMOVED, None, {"slot": entry.index})
        for index in range(self.config.slots):
            self._settle_move(index, poll_id)

    def _settle_move(self, slot: int, poll_id: int) -> None:
        """Resolve what the latest sample says about this slot: first the stop, then the motion."""
        entry = self._status.slot(slot)
        stop = self._stops.get(slot)
        if self._settle_stop(slot, entry, poll_id):
            note = self._held_tails.get(slot)
            # `_settle_stop` removes the stop record only when it confirms the stop (stop_engine.py
            # `_settle_stop`); every other end of a stop is a MOTION_FAULT, which clears `done` (`_emit`).
            if note is not None and note.done and self._stops.get(slot) is not stop:
                # R2b: the release ran its commanded length and the slot is confirmed stopped.
                self._held_tails.pop(slot, None)
            return
        move = self._moves.get(slot)
        if move is None:
            if slot in self._captures and (entry.moving or entry.motion == "error"):
                self._unexpected_motion.add(slot)
                self._emit(EventKind.MOTION_FAULT, self._captures[slot][2],
                           {"slot": slot, "reason": "motion/error during telemetry capture",
                            "stop_confirmed": False})
                return
            self._watch_stopped(slot, entry)
            return
        if entry.moving:
            move.observed_moving = True
            return
        if entry.motion == "error":
            if move.clearing and (not move.acked or poll_id <= move.ack_poll):
                # Requested before the unit acknowledged the clearing move: it still shows the error
                # this move is about to overwrite, not a new one (live suite race, 2026-09-27).
                return
            self._moves.pop(slot, None)
            self._emit(EventKind.MOTION_FAULT, move.op_id,
                       {"slot": slot, "reason": entry.motion_word, "stop_confirmed": False})
            return
        if move.kind == "assisting" and self.config.assist_mode == ASSIST_BUFFER:
            if not entry.known_idle:
                self._emit(EventKind.MOTION_FAULT, move.op_id,
                           {"slot": slot, "reason": "buffer assist motion status unavailable",
                            "stop_confirmed": False})
            return                                    # buffer full/idle is not assist disabled
        if not entry.known_idle:
            return                                    # unknown is not "finished"
        if not move.acked or poll_id <= move.ack_poll:
            # This sample was requested before the unit acknowledged the command, so "ready" here says
            # nothing about the move: it is the state from BEFORE the command landed.
            return
        self._moves.pop(slot, None)
        note = self._held_tails.get(slot)
        if note is not None and note.release_op == move.op_id:
            note.done = True                          # R2b: dropped once a stop is then confirmed
        self._complete_motion(EventKind.MOTION_DONE, move.op_id,
                   {"slot": slot, "observed_moving": move.observed_moving,
                    "evidence": "device reported not moving after the command was acknowledged"}, move.deadline, origin=move.op_id)

    def _expire_moves(self) -> None:
        now = self._now()
        self._expire_stops(now)
        for slot, move in list(self._moves.items()):
            if move.deadline > now:
                continue
            self._moves.pop(slot, None)
            # `_moves` records never carry a `stop_op` -- only `_stops` records do -- so this is
            # always `move.op_id` (N5, fix round 1: the `or` read as copy-paste residue from before
            # the stop record was split out into its own map).
            self._possibly_executed(slot, move.op_id, "%s did not finish within its bound" % move.kind)

    def _emit(self, kind: str, op_id: Optional[str], data: dict) -> None:
        if kind == EventKind.MOTION_FAULT and "slot" in data:
            note = getattr(self, "_held_tails", {}).get(data["slot"])
            if note is not None:
                note.done = False                     # R2b: a fault or an unconfirmed stop keeps the note
            # A fault poisons the slot's telemetry only when it belongs to the move that produced it.
            # Live 2026-09-19: a stale stop record from an earlier command expired during a later
            # 50 mm probe and invalidated that probe's valid 49/49 reading, aborting the swap.
            record = self._telemetry.get(data["slot"])
            current = record.get("op_id") if record is not None else None
            # An unconfirmed *stop* (a confirmation window that expired) says nothing about the
            # counters of a move that already reported completion; only faults of the move itself
            # poison its telemetry.
            stop_expiry = data.get("stop_confirmed") is False and "stop" in str(data.get("reason", ""))
            completed = record is not None and record.get("completion") == EventKind.MOTION_DONE
            if stop_expiry and completed:
                pass
            elif op_id is None or current is None or op_id == current or current.startswith(op_id) \
                    or op_id.startswith(current):
                self._telemetry_invalidate(data["slot"], "motion fault; attribution uncertain")
                record = self._telemetry.get(data["slot"])
                if record is not None:
                    record["attribution_failed"] = True
        self._seq += 1
        event = Event(kind, self.unit_id, self.session.session, self._seq, op_id, data)
        for callback in list(self._subs):
            callback(event)
