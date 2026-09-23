"""ACE 2 (V2) FilamentUnit driver: identification, status, bounded motion.

What this driver claims, and what it refuses to claim:

  * A command acknowledgement proves the unit ACCEPTED a command and nothing else (`design.md:84`).
    A move is reported complete only from a status sample the driver requested AFTER the ack, and the
    completion event says whether the unit was ever actually observed moving -- so a unit that accepted
    a feed and never moved is distinguishable from one that ran the move.
  * Buffer assist requires explicit operator qualification. It has NO device-side distance/time
    bound or general stop-on-disconnect guarantee; rollback assist additionally requires the
    per-unit stop-race and per-source reverse qualification gates in the coordinator.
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

from ..interfaces.types import (Event, EventKind, OpResult, SlotSnapshot, UnitCapabilities,
                                UnitSnapshot)
from ..model.loaded import FilamentIdentity
from ..transport.session import Result
from .status import UNKNOWN, UnitStatus, normalize_v2
from .stop_guard import StopGuardMixin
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


@dataclass
class Ace2Config:
    """Per-unit driver settings. The two capability claims are OFF until hardware evidence exists."""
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


@dataclass(frozen=True)
class UnitIdentity:
    uid: Tuple[int, int, int]
    firmware: str
    boot: str
    usb_serial: Optional[str] = None

    def key(self) -> str:
        """What this identity can be compared BY, or "none" when it can be compared by nothing.

        A location-bound unit (`usb_path:`) legitimately has neither a firmware UID nor an adapter
        serial, and "serial:" -- an empty serial with a confident prefix -- would compare equal to
        every other such unit. "none" says what is true: this identity distinguishes nothing.
        """
        if any(self.uid):
            return "uid:%08x%08x%08x" % self.uid
        return "serial:%s" % self.usb_serial if self.usb_serial else "none"


@dataclass
class OpenReport:
    ok: bool
    reason: str = ""
    identity: Optional[UnitIdentity] = None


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


class Ace2Driver(TelemetryMixin, StopGuardMixin):
    supports_rollback_assist = True
    unit_id = ""
    requires_buffer_assist = True

    def __init__(self, unit_id: str, session, config: Optional[Ace2Config] = None,
                 now: Callable[[], float] = time.monotonic,
                 usb_serial: Optional[str] = None, location_bound: bool = False,
                 identity_for_slot: Optional[Callable[[int], Optional[FilamentIdentity]]] = None) -> None:
        self.unit_id = unit_id
        self.session = session
        self.config = config or Ace2Config()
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
        self._present = [False] * self.config.slots
        self._reported_presence = [None] * self.config.slots   # tri-state, as the last accepted sample said
        self._normalize = normalize_v2
        self._identities = {}         # type: Dict[int, FilamentIdentity]
        # Read configured identity live; persistence edits replace the store mapping.
        self._identity_for_slot = identity_for_slot or self._identities.get
        self._moves = {}              # type: Dict[int, _Move]
        # A stop is its own obligation with its own record (R42). Keeping it in `_moves` meant a
        # superseded feed's late callback could pop the entry the stop was waiting on, and the stop
        # would never be confirmed -- the unit would be left moving with nothing watching it.
        self._stops = {}              # type: Dict[int, _Move]
        self.stop_request_ids = {}    # type: Dict[str, int]   # op_id -> the request that carried it
        self._fault = None            # type: Optional[str]
        self._status_in_flight = False
        self._connected = False
        self._init_stop_guard()
        self._init_telemetry()

    # ------------------------------------------------------------------ connect / identify
    def open(self, on_done: Callable[[OpenReport], None]) -> None:
        """Connect, identify, take one status sample. Read-only: nothing here can move filament.

        `_identify` is the only generation-specific step (the V1 driver overrides it); everything below
        it -- status shape, motion bookkeeping, events -- is shared, because phase 1's V2 decoder
        already normalises ACE 2 status into the V1 vocabulary (`openace/protocol/v2.py:364`).
        """
        def opened(ok, reason):
            if not ok:
                self._connected = False
                self._fault = reason
                on_done(OpenReport(False, "cannot open %s: %s" % (self.unit_id, reason)))
                return
            self._connected = True
            self._fault = None
            self._identify(on_done)

        self.session.connect(opened)

    def _identify(self, on_done: Callable[[OpenReport], None]) -> None:
        def after_status(result):
            if not result.ok:
                self._finish_open(on_done, OpenReport(False, "status read failed: %s"
                                                      % (result.error or result.response.msg)))
                return
            self._apply_status(result.response.result)
            self._finish_open(on_done, OpenReport(True, "", self.identity))

        def after_info(result, uid):
            if not result.ok:
                self._finish_open(on_done, OpenReport(False, "get_info failed: %s" % result.error))
                return
            info = self._mapping(result, "get_info", on_done)
            if info is None:
                return
            identity = UnitIdentity(uid, str(info.get("firmware", "")), str(info.get("boot_version", "")),
                                    self._usb_serial)
            if not self._accept_identity(identity, on_done):
                return
            self._request("get_status", {}, after_status, on_done)

        def after_discover(result):
            if not result.ok:
                self._finish_open(on_done, OpenReport(
                    False, "unit %s: discover_device failed (%s); openACE will not bind a unit it cannot "
                           "identify" % (self.unit_id, result.error or result.response.msg)))
                return
            got = self._mapping(result, "discover_device", on_done)
            if got is None:
                return
            uid = self._uid(got, on_done)
            if uid is None:
                return
            if not any(uid) and not self._usb_serial and not self._location_bound:
                self._finish_open(on_done, OpenReport(
                    False, "unit %s: the device reports no firmware UID and the port exposes no USB "
                           "serial number, so its identity cannot be verified across a reconnect. "
                           "Bind it with usb_path: in [openace_unit %s] if binding the PORT is what "
                           "you want." % (self.unit_id, self.unit_id)))
                return
            self._request("get_info", {}, lambda r: after_info(r, uid), on_done)

        self._request("discover_device", {}, after_discover, on_done)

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
        return True

    def _finish_open(self, on_done, report):
        if not report.ok:
            self._connected = False
            self._fault = report.reason
            self.session.close("identification failed")
        on_done(report)

    def close(self, reason: str = "closed") -> None:
        self._telemetry_session_lost()
        self._connected = False
        self.session.close(reason)

    # ------------------------------------------------------------------ FilamentUnit
    def capabilities(self) -> UnitCapabilities:
        cfg = self.config
        return UnitCapabilities(feed_assist=cfg.assist_mode != ASSIST_DISABLED, rfid=True, dryer=True,
                                max_feed_mm=cfg.max_feed_mm, max_feed_s=cfg.max_feed_s,
                                concurrent_slots=cfg.concurrent_slots,
                                stop_survives_disconnect=(cfg.stop_survives_disconnect and cfg.assist_mode != ASSIST_BUFFER),
                                assist_device_bounded=self.assist_is_device_bounded(),
                                slots=cfg.slots, rollback_assist=self.supports_rollback_assist)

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
                 "has_identity": self._identity_for_slot(index) is not None,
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
        """
        slots = []
        for index in range(self.config.slots):
            entry = self._status.slot(index)
            identity = self._identity_for_slot(index)
            slots.append(SlotSnapshot(index, entry.present, identity is not None, entry.motion,
                                      identity, entry.firmware_identified,
                                      entry.filament_state, entry.filament_word))
        return UnitSnapshot(self.unit_id, self.session.session, self._seq,
                            self._connected and self.session.connected, slots, self._fault)

    def feed(self, slot: int, length_mm: int, timeout_s: float, op_id: str, speed: int = None) -> OpResult:
        """`speed` (mm/s, 1..100) overrides the configured feed speed for this one move: the fast
        first leg of a load over a known route (operator, 2026-09-20)."""
        return self._move("feed_filament", "feeding", slot, length_mm, timeout_s, op_id,
                          int(speed) if speed else self.config.feed_speed)

    def retract(self, slot: int, length_mm: int, timeout_s: float, op_id: str) -> OpResult:
        return self._move("unwind_filament", "rollback", slot, length_mm, timeout_s, op_id,
                          self.config.retract_speed)

    def stop(self, slot: int, op_id: str) -> OpResult:
        """Issue a stop. Confirmation comes later, from a status sample taken AFTER this command's
        completion barrier (R4) -- never from the ack, and never from a sample that was already in
        flight when the stop was sent. A stop uses the transport's reserved admission slot, so a
        saturated queue can never be the reason it was not sent (R7)."""
        if not self._usable(slot):
            return OpResult(False, op_id, self._unusable_reason(slot))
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
        stop = _Move(op_id, "stopping", self._now() + max(self.config.max_feed_s, self.config.request_timeout_s + 1.0), slot=slot,
                     stopping=True, stop_op=op_id)
        self._stop_obligations.add(slot)
        self._stops[slot] = stop
        self._prepare_stop_guard(slot)
        accepted = self.session.send("stop_feed_filament", {"index": slot},
                                     self.config.request_timeout_s,
                                     lambda r: self._stop_ack_for(slot, stop, r), op_id=op_id,
                                     parent_op=self.parent_of(op_id), priority=True)
        if not accepted.ok:
            return self._refuse_stop(slot, op_id, accepted.error)
        # Remember the submission HANDLE this stop went out under, so a shutdown can ask the transport
        # whether its bytes reached the wire (R39, R48). The handle survives V1's collision retry, which
        # replaces the request id. `OpResult` is a contract type and stays as it is.
        self.stop_request_ids[op_id] = accepted.handle
        if self.delayed_stop_guard:
            self._stop_diagnostics[slot]["immediate_handle"] = accepted.handle
        self.activity_callback()
        return OpResult(True, op_id)

    def _refuse_stop(self, slot: int, op_id: str, error: str) -> OpResult:
        """A stop's `send` was refused before it ever reached the wire.

        `_move` pops its tracking and returns on the same kind of refusal; a stop left its `_stops`
        record in place instead, fail-closed for up to `max_feed_s` with no event to explain why --
        `_busy_reason` would block the whole unit and `next_poll_interval` would stay fast for that
        whole window with nothing watching it. Faulting immediately, like a feed does, still leaves the
        coordinator with `stop_confirmed: False` (nothing here claims the motor stopped), but it stops
        pretending a request that never left the driver is still in flight.
        """
        self._stops.pop(slot, None)
        self.stop_request_ids.pop(op_id, None)
        self._stop_diagnostics.setdefault(slot, {})["failure_reason"] = "stop send refused: %s" % error
        self._emit(EventKind.MOTION_FAULT, op_id,
                   {"slot": slot, "reason": "the stop was not sent: %s" % error,
                    "stop_confirmed": False})
        return OpResult(False, op_id, "the stop was not sent: %s" % error)

    def _stop_ack_for(self, slot, stop, result):
        if self._stops.get(slot) is stop:
            self._on_stop_ack(slot, stop.stop_op, result)

    def _on_stop_ack(self, slot: int, op_id: str, result: Result) -> None:   # noqa: C901
        """The completion barrier for a stop. EVERY failure here leaves the stop unconfirmed (R4, R20).

        Transport failure, device rejection, timeout, a closed session: they differ in cause and in
        nothing else that matters. None of them is evidence that the motor stopped, so each ends the
        move with `stop_confirmed: False`, which is what the coordinator turns into stop_pending.
        """
        stop = self._stops.get(slot)
        if stop is None or stop.stop_op != op_id:
            return
        if result.ok:
            stop.stop_barrier = self._poll           # only samples requested after this may confirm
            return
        self._stops.pop(slot, None)
        self.stop_request_ids.pop(op_id, None)        # N2, fix round 1: nothing will read it now
        reason = result.error or (result.response.msg if result.response else "rejected")
        self._stop_diagnostics.setdefault(slot, {})["failure_reason"] = "stop acknowledgement failed: %s" % reason
        self._emit(EventKind.MOTION_FAULT, op_id,
                   {"slot": slot, "reason": "the stop was not acknowledged: %s" % reason,
                    "stop_confirmed": False})

    def assist(self, slot: int, on: bool, op_id: str, direction: str = "feed") -> OpResult:
        if direction not in ("feed", "rollback"):
            return OpResult(False, op_id, "assist direction must be feed or rollback")
        if on and direction == "rollback" and not self.supports_rollback_assist:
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
                                      else self._now() + self.config.max_feed_s), slot=slot, direction=direction)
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
        return ACTIVE_POLL_S if (active or self._stops) else IDLE_POLL_S

    def poll(self) -> None:
        """One status sample. Called from a reactor timer; never more than one in flight.

        This is also where the transport's reactor-side housekeeping runs, so request deadlines expire
        even when a writer is blocked on hardware flow control (R6).
        """
        self.session.tick()
        self._expire_moves()
        self.service_stops()
        if not self._connected or self._status_in_flight:
            return
        self._poll += 1
        poll_id = self._poll
        accepted = self.session.send("get_status", {}, self.config.request_timeout_s,
                                     lambda r: self._on_status(poll_id, r))
        if not accepted.ok:
            # A refusal (a saturated queue, a closed session) is not a status sample and not a fatal
            # error either: leave the in-flight flag clear so the NEXT tick tries again, and say why
            # rather than going quiet (R19).
            self._fault = "status request refused: %s" % accepted.error
            logging.info("openace: %s: %s", self.unit_id, self._fault)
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
        return bool(self._moves) or bool(self.stop_obligations()) or bool(self._captures)

    def on_connection(self, event) -> None:
        """Wired to the transport's connection callback by the binding.

        Both directions matter (R16): a reconnect clears the fault and lets the driver be polled again,
        and only a fresh identification (through `open`) makes the unit usable.
        """
        if event.connected:
            self._telemetry_session_lost()
            self._connected = True
            self._fault = None
            self._session_id = event.session          # the session this driver now believes it is on
            self._status = UnitStatus([])         # nothing observed on this session yet
            # The reported-presence comparison restarts with the status: the snapshot now says
            # unknown, so the first sample of the new session must announce whatever it says, even if it
            # equals the old session's last word. `_present` keeps its own insertion/removal semantics.
            self._reported_presence = [None] * self.config.slots
            self._last_start.clear()
            self._guards.clear()
            self._recent_stops.clear()
            self._unexpected_motion.clear()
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
        self._telemetry_session_lost()
        self._connected = False
        self._fault = event.reason or "connection lost"
        for slot, stop in list(self._stops.items()):
            self._stops.pop(slot, None)
            self._emit(EventKind.MOTION_FAULT, stop.stop_op,
                       {"slot": slot, "reason": "the connection was lost before the stop was confirmed",
                        "stop_confirmed": False})
        for slot, move in list(self._moves.items()):
            self._moves.pop(slot, None)
            self._emit(EventKind.MOTION_FAULT, move.op_id,
                       {"slot": slot, "reason": "connection lost during %s; the unit's own stopping "
                                                "behaviour is unverified, so motion is UNCERTAIN"
                                                % move.kind, "stop_confirmed": False})
        self._emit(EventKind.CONNECTION_LOST, None, {"reason": self._fault})

    # ------------------------------------------------------------------ internals
    def _move(self, method: str, kind: str, slot: int, length_mm, timeout_s, op_id: str,
              speed: int) -> OpResult:
        if not self._usable(slot):
            return OpResult(False, op_id, self._unusable_reason(slot))
        bad = self._validate(length_mm, timeout_s, speed)
        if bad:
            return OpResult(False, op_id, bad)
        busy = self._busy_reason(slot)
        if busy:
            return OpResult(False, op_id, busy)
        if not self._present[slot]:
            return OpResult(False, op_id, "slot %d reports no filament" % slot)
        bound = min(float(timeout_s), self.config.max_feed_s)
        self._moves[slot] = _Move(op_id, kind, self._now() + bound, slot=slot,
                                  direction="rollback" if kind == "rollback" else "feed")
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
            return "unit %s has unresolved stop obligations on slots %s; run OPENACE_RECOVER" % (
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
        # sent means it did not start, but a timeout, a closed session or a full queue mean only that
        # openACE does not know. Both leave the stop obligation with the coordinator.
        self._emit(EventKind.MOTION_FAULT, op_id,
                   {"slot": slot, "reason": "the unit rejected %s: %s" % (move.kind, reason),
                    "stop_confirmed": False})

    # Consecutive failed status polls tolerated before the unit is faulted and an assisting slot
    # gets a MOTION_FAULT. Live 2026-09-20: ONE 3 s timeout during an auto-advance load ended a
    # print; the ACE answered the next poll. Roughly STATUS_FAILURE_TOLERANCE x the poll period.
    STATUS_FAILURE_TOLERANCE = 3

    def _on_status(self, poll_id: int, result: Result) -> None:
        self._status_in_flight = False
        if not result.ok:
            for guard in self._guards.values():
                guard.samples, guard.first_idle = 0, None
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
        self._apply_status(result.response.result, poll_id)

    def _apply_status(self, status: dict, poll_id: int = 0) -> None:
        self._seq += 1
        self._fault = ("unexpected motion after stop; run OPENACE_RECOVER"
                       if self._unexpected_motion else None)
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
            if entry.present and not was_present:
                self._emit(EventKind.SLOT_INSERTED, None, {"slot": entry.index})
            elif was_present and not entry.present:
                self._identities.pop(entry.index, None)
                self._emit(EventKind.SLOT_REMOVED, None, {"slot": entry.index})
        for index in range(self.config.slots):
            self._settle_move(index, poll_id)

    def _settle_move(self, slot: int, poll_id: int) -> None:
        """Resolve what the latest sample says about this slot: first the stop, then the motion."""
        entry = self._status.slot(slot)
        stop = self._stops.get(slot)
        if stop is not None:
            # A stop is confirmed by a KNOWN non-moving state in a sample requested after the stop was
            # acknowledged (R4). Unknown, absent, malformed and `upgrading` fail both halves of that and
            # leave the stop unresolved, which is what the coordinator turns into stop_pending.
            if self._stop_sample(slot, stop, entry, poll_id):
                self._stop_obligations.discard(slot)
                self._stops.pop(slot, None)
                self._moves.pop(slot, None)
                self.stop_request_ids.pop(stop.stop_op, None)   # N2, fix round 1: resolved, done with it
                self._complete_motion(EventKind.MOTION_STOPPED, stop.stop_op,
                           {"slot": slot,
                            "evidence": "post-barrier sample reported %s" % entry.motion_word}, stop.deadline)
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
        self._complete_motion(EventKind.MOTION_DONE, move.op_id,
                   {"slot": slot, "observed_moving": move.observed_moving,
                    "evidence": "device reported not moving after the command was acknowledged"}, move.deadline)

    def _expire_moves(self) -> None:
        now = self._now()
        for slot, stop in list(self._stops.items()):
            if stop.deadline <= now:
                self._stops.pop(slot, None)
                self.stop_request_ids.pop(stop.stop_op, None)   # N2, fix round 1: resolved (expired)
                self._emit(EventKind.MOTION_FAULT, stop.stop_op,
                           {"slot": slot, "reason": "the stop was never confirmed within its bound",
                            "stop_confirmed": False})
        for slot, move in list(self._moves.items()):
            if move.deadline > now:
                continue
            self._moves.pop(slot, None)
            # `_moves` records never carry a `stop_op` -- only `_stops` records do -- so this is
            # always `move.op_id` (N5, fix round 1: the `or` read as copy-paste residue from before
            # the stop record was split out into its own map).
            self._emit(EventKind.MOTION_FAULT, move.op_id,
                       {"slot": slot, "reason": "%s did not finish within its bound" % move.kind,
                        "stop_confirmed": False})

    def _emit(self, kind: str, op_id: Optional[str], data: dict) -> None:
        if kind == EventKind.MOTION_FAULT and "slot" in data:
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
