"""The OPENACE_SELECT flow (spec section 2). Reserve first, arm waiters before commands, correlate
events by source/session/freshness, distinct unload/load temperatures, final readiness on every
selection, confirmed stops, no guessing."""
import itertools
import json
import logging
import math
from functools import wraps
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional

from .wording import job_retry_words, retry_words
from ..interfaces import defaults as D
from ..interfaces.filament_unit import FilamentUnit
from ..interfaces.printer import Printer
from ..interfaces.pause import PauseState
from ..interfaces.types import AssistUse, Event, EventKind
from ..model.expectations import ExpectationSet, validate, selection_temperature
from ..interfaces.types import slot_presence_refusal
from ..model.lane_data import identity_key
from ..model.loaded import Evidence, FilamentIdentity, HeadLoad, LoadedRegistry
from ..model.maps import DefaultToolMap, JobMap, resolve
from ..model.topology import Destination, Topology
from .edge_feed import (CaptureFeedPlan, CaptureFeedPorts, EdgeFeedPlan, EdgeFeedPorts,
                        edge_feed, capture_feed)
from .unload import AutoUnloadMixin, StoppedAtTip, UnloadFailure
from .typed_failure import OutcomeClass as FC, TypedFailure, classes_of, shortfall, no_arrival_text
from .unload_only import UnloadOnlyMixin
from .tip_shaping import TipShapingMixin, default_tip_book
from .adaptive import AdaptiveSwapMixin
from .adaptive_flow import AdaptiveFlowMixin
from .purge import PurgeMixin
from .slot_distances import SlotDistanceMixin
from .pair_bounds import PairBoundsMixin, is_pair_stop
from .hub_check import HubCheckMixin, row_sums, tip_reach_near, tip_walk
from .assist import BufferAssistMixin
from .assist_state import ASSIST_ENABLED
from .recovery import RecoveryMixin
from .reservations import unit_keys
from .scheduler import Clock, Scheduler, Waiter, WaitPurpose
from .unit_caps import measures_travel
from .observations import ObservationMixin
from .head_identify import HeadIdentifyMixin
from .operations import Abort, Commit
from .motion_executor import MotionExecutor, MotionTimeouts
from .load_verification import VERIFY_FAILED, classify_load_verification, finish_load_report
from ..interfaces.types import ASSIST_NONE, STOP_CONFIRMATION_UNKNOWN, STOP_CONFIRMED, STOP_CONFIRMING


def _travel_high(result) -> float:
    """RB-34: an edge feed's travel by the larger count (`travel_high_mm`), never below its smaller count."""
    travel = float(getattr(result, "travel_mm", None) or 0.0)
    high = getattr(result, "travel_high_mm", None)
    return max(travel, float(high)) if isinstance(high, (int, float)) and math.isfinite(high) else travel


@dataclass
class CoordinatorConfig:
    adaptive_config_fingerprint: str = ""
    adaptive_timeout_s: float = 1800.0
    adaptive_probe_s: float = 30.0
    feed_stall_s: float = 10.0     # a feed slice ends once the filament has stood still this long (0 = off)
    adaptive_attempts: int = 300
    adaptive_corrections: int = 30
    adaptive_backoff_mm: int = 20
    adaptive_travel_mm: int = D.ADAPTIVE_TRAVEL_MM
    adaptive_clearance_mm: int = 3000
    adaptive_progress_mm: int = 50
    adaptive_probe_mode: str = 'assist'
    # The verified-load retry loop (`load_attempts`, `load_verify_fraction`) and the unload's.
    load_attempts: int = 5
    load_verify_fraction: float = 0.3
    unload_attempts: int = 5
    unload_retries: int = 4        # stuck unload: re-seat the filament in the head and try again this many times
    load_retries: int = 4          # stuck load: pull the filament back to where it started and try again this many times
    adaptive_arrival_margin_mm: int = 300    # incoming filament must arrive within the known route length + this
    adaptive_arrival_cap_mm: int = 2000      # ... or within this when no route length is known yet
    adaptive_auto_retract: bool = True       # over-distance without arrival: pull the fed length back before stopping
    fast_load_speed: int = D.FAST_LOAD_SPEED               # mm/s for the first leg of a load over a remembered route (0 = off)
    fast_load_fraction: float = D.FAST_LOAD_FRACTION         # that leg covers this fraction of the source's remembered arrival distance   # 'assist' = the ACE's auto-advance (holds on resistance); 'feed' = 50 mm checked chunks
    # PURGE-02: the printer target's minimum prime (every load, unscaled) and Orca's min_flush_vol.
    purge_minimum_mm3: float = 15.0
    min_flush_vol_mm3: float = 0.0
    # PURGE-02 (owner, 2026-12-05): openACE's own multiplier for the purge it computes (outside a print,
    # or a print change the slicer's table does not cover), per head; None = 1. Never applied to the
    # slicer's own table purge.
    purge_multiplier: Optional[Callable[[str], float]] = None
    temp_tolerance: int = D.TEMP_TOLERANCE
    max_temp: float = 300.0
    feed_to_sensor_mm: int = D.FEED_TO_SENSOR_MM
    feed_retry_mm: int = D.FEED_RETRY_MM
    path_clear_mm: Dict[str, int] = field(default_factory=dict)
    unload_modes: Dict[str, str] = field(default_factory=dict)
    source_settings: Dict[str, dict] = field(default_factory=dict)
    feed_timeout_s: float = 60.0
    retract_mm: int = D.RETRACT_MM
    # RB-25 per-slot distances: read(destination, fingerprint) -> (hub_mm, head_mm), each None when not
    # learned; save(destination, fingerprint, hub_mm, head_mm) persists both (the binding's store).
    read_slot_distances: Optional[Callable] = None
    save_slot_distances: Optional[Callable] = None
    # RB-25C: (destination, fingerprint) -> (clear_mm, reach_mm); (destination, fingerprint, clear_mm, reach_mm)
    read_slot_routes: Optional[Callable] = None
    save_slot_routes: Optional[Callable] = None
    # RB-34 (N2): (destination, fingerprint) -> head_hi_mm, the route by the larger ACE count (None when not
    # learned); written through `save_slot_distances(..., head_hi_mm=)`
    read_slot_head_hi: Optional[Callable] = None
    hub_margin_mm: int = D.HUB_MARGIN_MM
    shared_stall_band_mm: int = D.SHARED_STALL_BAND_MM   # RB-26: two slots' stalls this close: the shared tube
    source_label: Optional[Callable] = None     # destination -> "A2", for the learned-distance log lines
    slot_text: Optional[Callable] = None        # (unit id, 0-based slot) -> "ACE A slot 2", for log lines
    hub_backoff_step_mm: int = D.HUB_BACKOFF_STEP_MM
    withdraw_step_mm: int = D.WITHDRAW_STEP_MM
    rest_withdraw_fraction: float = D.REST_WITHDRAW_FRACTION
    runout_purge_mm: int = 100
    # Installation geometry (batch C): the hub merger's spring travel and the per-source identifying
    # withdrawal of unknown-position recovery; the assisted extruder reverse step.
    hub_spring_mm: int = D.HUB_SPRING_MM
    preclear_mm: int = D.PRECLEAR_MM
    assisted_reverse_step_mm: int = D.ASSISTED_REVERSE_STEP_MM
    retract_timeout_s: float = 60.0
    select_timeout_s: float = 60.0
    heat_timeout_s: float = 300.0
    # TIP-01: a tip shape that COOLS (PETG shapes at 235 after printing at 250) waits for the drop on a
    # parked head with no fan help; that can take over a minute.
    tip_cool_timeout_s: float = 180.0
    tip_identify_push_mm: int = 20      # RB-28 P1: see config_model
    tip_identify_moved_mm: int = 5
    tip_identify_step_mm: int = 5
    action_timeout_s: float = 120.0
    stop_confirm_s: float = 3.0
    # TIP-02 §3.3: a clear refused because the disarm's stop is not acknowledged yet is tried once more
    # after this long (the unit's request timeout).
    assist_clear_retry_s: float = 3.0
    assist_max_s: float = 180.0
    assist_fault: Optional[Callable[..., None]] = None   # (reason, faulting unit or None)
    # Told when a slot feeding a loaded head runs out (head, destination): information, not a fault.
    spool_spent: Optional[Callable[..., None]] = None
    console: Optional[Callable[[str], None]] = None      # a line a person reads (the binding relabels ids)
    print_active: Optional[Callable[[], bool]] = None   # ACE 2 buffer assist stays on only while this is true
    job_active: Optional[Callable[[], bool]] = None      # a print exists (printing OR paused)
    # Per ACE capture half-step (D6): fixed, not derived from the unit's unverified speed units. The
    # extruder half-step uses `action_timeout_s` like every other printer action.
    capture_step_timeout_s: float = 15.0
    ready_band_c: float = 2.0  # heater readiness band (current/target vs. the load/unload target); distinct from temp_tolerance, which is validation
    pump: Callable[[], None] = lambda: None
    # (event, value) for a screen's progress display: ("plan", [phase keys]), ("phase", key),
    # ("attempt", (n, of)). Reporting only; nothing may depend on it.
    progress: Optional[Callable] = None


RETRYABLE_LOAD_STAGES = ("feed", "capture", "assist", "finish_load")
MIN_STARVE_CHECK_MM = 60.0
# Less than this still out of the unit after a failed attempt is not worth a pull-back.
MIN_PULL_BACK_MM = 30.0
# A pull-back that ends this close to its target is complete (the motion tolerance used everywhere else).
PULL_BACK_TOLERANCE_MM = 10.0
# A long pull-back stops at this share of the measured feed and is never chased further. The ACE
# reads reverse travel a few percent short, so "all of it" by its own count is more than was fed, and
# every retry drifted the tip further back until the filament left the slot (live 2026-11-27: slot 4
# ejected on the second attempt; 2026-09-29: green and pink pulled nearly out). Ending a little short
# costs nothing: the next feed runs to the head's sensor, not to a distance.
PULL_BACK_FRACTION = 0.95
PULL_BACK_FULL_BELOW_MM = 200.0


class _LoadFailure:
    def __init__(self, stage, reason, pause=None):
        self.stage, self.reason, self.pause = stage, reason, pause


@dataclass(frozen=True)
class Selection:
    """Everything a selection needs, resolved ONCE by the binding and never re-resolved (R1).

    The binding owns routing: it holds the job map, the frozen default fallback and the configuration
    revision, and it is the only thing that may turn a sliced tool into a destination. Handing the
    coordinator a tool number instead would create a second routing authority that could disagree with
    the first -- which is how a filament change ends up at the head the other one meant.

    `tool` stays here because purge provenance is LOGICAL: the purge matrix is indexed by sliced tool
    ids, not by the physical head or slot the tools happen to resolve to (R1-amended).
    """
    tool: int
    destination: Destination
    expectations: ExpectationSet
    routing_revision: int
    purge_from_tool: Optional[int] = None


# PERF-01: the stage of a same-tool T<n> that had nothing to do (typed: the binding skips its standby on it).
ALREADY_LOADED = "already_loaded"


@dataclass(frozen=True)
class Outcome:
    ok: bool
    stage: str
    reason: str
    op_id: str


@dataclass(frozen=True)
class ManualLoadResult:
    ok: bool
    primed_mm: int
    reason: str
    loaded: bool


# One bounded plain feed when the auto-advance will not move a filament sitting short of the inlet
# (live 2026-09-27). Covers the ~88 mm an unload can leave behind.
ASSIST_NUDGE_MM = 100
# Commands of a plain/assist load's budget kept for the pull-back a contact needs (review F7).
LOAD_PULL_BACK_RESERVE = 1
# Owner (2026-11-27): a stalled feed first backs off a little and pushes again, this many times, before
# the whole length is pulled back -- a tip catching on an edge often gets past on a second run at it.
SHORT_REPUSH_MM = 50
SHORT_REPUSH_TRIES = 2
# RB-25 (review round 3): the fast leg stops at least this far before the expected sensor point, and is
# skipped when less than this much is left to travel.
FAST_LEG_MARGIN_MM = 150
FAST_LEG_MIN_REMAINING_MM = 300


class Coordinator(PurgeMixin, ObservationMixin, SlotDistanceMixin, PairBoundsMixin, HubCheckMixin, AdaptiveFlowMixin, AdaptiveSwapMixin, TipShapingMixin, HeadIdentifyMixin, AutoUnloadMixin, UnloadOnlyMixin, BufferAssistMixin, RecoveryMixin):
    @property
    def paused(self):
        return self._pause_port.get_pause() if self._pause_port is not None else self._local_pause

    @paused.setter
    def paused(self, value):
        if self._pause_port is not None:
            self._pause_port.set_pause(value)
        else:
            self._local_pause = value

    def bind_pause_state(self, state: PauseState):
        """Composition injects the binding-owned pause view; standalone coordinators keep a local one."""
        previous = self.paused
        self._pause_port = state
        self._local_pause = None
        if previous is not None:
            state.set_pause(previous)

    def __init__(self, topology: Topology, default_map: DefaultToolMap, loaded: LoadedRegistry,
                 identities: Dict[str, FilamentIdentity], units: Dict[str, FilamentUnit],
                 printer: Printer, clock: Clock, config: CoordinatorConfig) -> None:
        self.topology = topology
        self.default_map = default_map
        self.loaded = loaded
        self.identities = identities
        self.units = units
        self.printer = printer
        self.clock = clock
        self.config = config
        self._feed_at = {}             # head -> the feed position a load has left it at (0 = purge position)
        # TIP-01: the tip profiles and selections; the binding replaces this with its own book (the one
        # its commands edit and its saved state restores). `tip_last` is the last tip shape, for status.
        self.tip_book = default_tip_book()
        self.tip_last = None
        # head -> the last positive target the running print set for it, or None (binding-supplied)
        self.last_print_target = None
        self.scheduler = Scheduler(clock)
        self.job = None  # type: Optional[JobMap]
        self.expectations = ExpectationSet()
        self.current_tool = None  # type: Optional[int]
        self._head_tool = {}  # type: Dict[str, Optional[int]]  # per-head: logical tool whose filament is in that head
        self._purge_plan = None   # PURGE-02: this selection's resolved purge (`resolve_purge`)
        self.last_note = ""   # type: str  # non-failure diagnostic surfaced on the next successful Outcome.reason
        # Always present so the Klipper status object has a stable live field before, during and
        # after a swap.  A completed/failed run remains here until the next selection replaces it.
        self._pause_port = None
        self._local_pause = None
        self.adaptive_status = {"state": "idle", "attempts": [], "source": None,
                                "learned": None, "reason": ""}
        self.load_verify = None
        self.preheated = {}  # type: Dict[str, float]
        self._ids = itertools.count(1)
        self._init_recovery()
        self._init_buffer_assist()
        self._init_observations()
        self.motion_executor = MotionExecutor(
            self.scheduler, self.config.pump, self.printer, self.operation_manager,
            MotionTimeouts(self.config.action_timeout_s, self.config.heat_timeout_s,
                           self.config.stop_confirm_s, self.config.ready_band_c),
            self._observation, self._mark_stop_pending,
            lambda predicate, timeout, token, purpose: self._arm(
                predicate, timeout, token, purpose=purpose),
            slot_text=self._slot_text)
        # NOT `scheduler.deliver` directly: motion evidence has to be recorded before the waiter
        # machinery gets a chance to drop the event (see `on_printer_event`).
        printer.subscribe(self.on_printer_event)
        for uid, unit in units.items():
            self._subscribe_unit(uid, unit)

    def replace_unit(self, unit_id: str, unit) -> None:
        """Re-point at the driver object a reopened unit now uses (C1).

        `UnitRuntime.open` builds a NEW driver every time it runs, so a port handover or any
        other reopen leaves this table holding the previous, closed one: motion through that unit is
        refused for the life of the process while status reports the unit ready, and the new driver's
        events never reach the scheduler, so no waiter on the unit can ever be satisfied. The binding
        calls this with whatever driver the runtime now holds, and the two subscriptions `__init__`
        made are made again, on the object that will actually emit.
        """
        if self.units.get(unit_id) is unit or unit is None:
            return
        self.units[unit_id] = unit
        self._subscribe_unit(unit_id, unit)

    def _subscribe_unit(self, unit_id, unit):
        def active(callback):
            @wraps(callback)
            def deliver(event):
                if self.units.get(unit_id) is unit:
                    callback(event)
            return deliver
        unit.subscribe(active(self._record_observation))
        unit.subscribe(active(self.scheduler.deliver))
        unit.subscribe(active(self.on_unit_event))

    def remove_unit(self, unit_id):
        """Detach an idle registration; events from its retired port are ignored."""
        self.units.pop(unit_id, None)

    # ----- job -----
    def set_job(self, job: Optional[JobMap], expectations: ExpectationSet) -> None:
        previous = self.job
        same = (job is previous) or (job is not None and previous is not None
                                     and job.assigned() == previous.assigned())
        self.job = job
        self.expectations = expectations
        # Logical tool ids are job-scoped: an old job's T0 must never index the new job's purge
        # matrix, so per-head provenance recorded under the previous job is dropped -- and so is a
        # pause recorded under it.
        self._head_tool = {}
        if not same:
            self.paused = None
            self._tip_shaped = {}       # UX-07 R3: a shaped tip is remembered within one job only

    def clear_job(self) -> None:
        self.job = None
        self.expectations = ExpectationSet()
        self.preheated = {}
        self._head_tool = {}
        self.paused = None          # a pause belongs to the job that ended
        self._tip_shaped = {}       # UX-07 R3: and so does a remembered shaped tip

    @property
    def active_head(self) -> Optional[str]:
        return self.printer.snapshot().active_head

    # ----- preheat (spec: speculative; skips are ok=True with a reason, errors are ok=False) -----
    def preheat(self, tool: int, target: float) -> Outcome:
        """Resolve here and delegate. The binding calls `preheat_destination` instead (R36)."""
        d = resolve(tool, self.job, self.default_map)
        if d is None:
            return Outcome(False, "resolve", "T%d is unassigned" % tool, self._op("preheat"))
        return self.preheat_destination(Selection(tool, d, self.expectations, 0), target)

    def preheat_destination(self, selection: "Selection", target: float) -> Outcome:
        """Heat the head the BINDING resolved (R36).

        Re-resolving here would use the coordinator's own maps, which are not the job's frozen ones: a
        job that maps T0 to another head would preheat the head the default map names instead -- the
        wrong nozzle, which is the whole failure this indirection exists to prevent.
        """
        op = self._op("preheat")
        tool, d = selection.tool, selection.destination
        self.expectations = selection.expectations
        if not isinstance(target, (int, float)) or not math.isfinite(target) or target < 0 or target > self.config.max_temp:
            return Outcome(False, "heat", "target %r outside 0..%.0f" % (target, self.config.max_temp), op)
        ident = self.identities.get(identity_key(d))
        v = validate(tool, self.expectations, ident, self.printer.capabilities().heads[d.head].nozzle, self.config.temp_tolerance)
        if not v.ok:
            return Outcome(False, "validate", v.reason, op)
        if ident is not None and ident.nozzle_temp and abs(target - ident.nozzle_temp) > self.config.temp_tolerance:
            return Outcome(False, "validate", "preheat target %.0f is outside %d of %s's %d" % (target, self.config.temp_tolerance, d, ident.nozzle_temp), op)
        active = self.active_head
        if active is None:
            return Outcome(True, "done", "skipped: no active head known", op)
        if d.head == active:
            return Outcome(True, "done", "skipped: same head; active temperature unchanged", op)
        if not self.printer.capabilities().heads[d.head].heat_while_parked:
            return Outcome(True, "done", "skipped: head %s cannot heat while docked" % d.head, op)
        holder = self.operation_manager.holder("head:%s" % d.head)
        if holder is not None:
            return Outcome(True, "done", "skipped: head %s busy with %s" % (d.head, holder), op)
        r = self.printer.set_temp(d.head, float(target), op)
        if not r.ok:
            return Outcome(False, "heat", "set_temp rejected: %s" % r.reason, op)
        self.preheated[d.head] = float(target)
        return Outcome(True, "done", "", op)

    # ----- select -----
    def select_tool(self, tool: int) -> Outcome:
        """Resolve here and then delegate. Kept for the phase-1 contract tests and for callers that
        have no binding; the Klipper binding always calls `select_destination` instead (R1)."""
        d = resolve(tool, self.job, self.default_map)
        if d is None:
            return Outcome(False, "resolve", "T%d is unassigned; run OPENACE_MAP_TOOL" % tool,
                           self._op("select"))
        return self.select_destination(Selection(tool, d, self.expectations, 0,
                                                 self._head_tool.get(d.head)))

    def prepare_direct(self, head: str, temperature: float) -> Outcome:
        """Mount, park and heat a hand-fed head, without claiming filament was loaded.

        A person performs the insertion between this operation and the explicit DONE
        command. Printer receipts, aborts and unresolved motion use the ordinary
        executor and operation lifecycle; no unit is involved.
        """
        op = self._op("manual_prepare")
        if head not in self.topology.heads:
            return Outcome(False, "preflight", "head %s is not configured" % head, op)
        if not math.isfinite(temperature) or not 0 < temperature <= self.config.max_temp:
            return Outcome(False, "preflight", "no temperature for head %s" % head, op)
        conflict = self._source_conflict(Destination(head), self.loaded.get(head))
        if conflict:
            return Outcome(False, "preflight", conflict, op)
        if self.operation_manager.blocks_submission():
            return Outcome(False, "reserve", "another operation is in progress; wait for it to finish, then try again", op)
        problems = self.printer.preflight(("change_tool", "park"))
        if problems:
            return Outcome(False, "preflight", "; ".join(problems), op)
        operation = self.operation_manager.open(
            op, head, "manual_prepare", ("head:%s" % head, "printer:motion"))
        if operation is None:
            return Outcome(False, "reserve", "another operation is in progress; wait for it to finish, then try again", op)
        try:
            operation.begin_printer(self._printer_operation_horizon())
            selected = self.motion_executor.printer_event(
                EventKind.HEAD_SELECTED, op + ":select", self.config.select_timeout_s,
                lambda sub: self.printer.select_head(head, sub),
                verify=lambda: (self.printer.snapshot().active_head == head
                                and self.printer.snapshot().mounted.get(head, False)),
                operation_id=op)
            if not selected.ok:
                return self._fail("select_head", "head %s selection failed: %s" % (head, selected.reason), op, head)
            parked = self._park(head, op)
            if not parked.ok:
                return self._fail("park", "park did not complete: %s" % parked.reason, op, head)
            heated = self.motion_executor.heater_ready(
                head, temperature, op + ":heat", self.config.heat_timeout_s, self.config.ready_band_c)
            if not heated.ok:
                return self._fail("heat", "head %s did not reach %.0f: %s" % (head, temperature, heated.reason), op, head)
            held = operation.finish(Commit())
            return Outcome(not bool(held), "done" if not held else "held", held, op)
        except Exception as original:
            critical = self.operation_manager.cleanup_exception(
                op, original, lambda: self.abort(op, "internal error during manual preparation", head),
                "manual preparation")
            if critical is not None:
                raise critical from original
            raise

    def complete_direct(self, head: str, prime_mm: int, step_mm: int) -> ManualLoadResult:
        """Record an operator's insertion and prime through correlated printer actions.

        A refused prime can leave known hand-fed filament in the head. Unconfirmed
        motion cannot: it keeps its normal recovery hold and an unknown load record.
        """
        d = Destination(head)
        op = self._op("manual_complete")
        if (not isinstance(prime_mm, int) or prime_mm < 0
                or not isinstance(step_mm, int) or step_mm <= 0):
            return ManualLoadResult(False, 0, "invalid prime distance or step", False)
        if head not in self.topology.heads:
            return ManualLoadResult(False, 0, "head %s is not configured" % head, False)
        reason = self._source_conflict(d, self.loaded.get(head))
        if reason:
            return ManualLoadResult(False, 0, reason, False)
        if self.operation_manager.blocks_submission():
            return ManualLoadResult(False, 0, "another operation is in progress; wait for it to finish, then try again", False)
        caps = self.printer.capabilities().heads[head]
        if caps.toolhead_sensor and self.printer.read_presence(head) is not True:
            return ManualLoadResult(False, 0, "head %s inlet does not confirm filament" % head, False)
        snap = self.printer.snapshot()
        if prime_mm and (snap.active_head != head or not snap.mounted.get(head, False)):
            return ManualLoadResult(False, 0, "head %s is not mounted; prepare the manual load first" % head, False)
        operation = self.operation_manager.open(
            op, head, "manual_complete", ("head:%s" % head, "printer:motion"))
        if operation is None:
            return ManualLoadResult(False, 0, "another operation is in progress; wait for it to finish, then try again", False)
        primed, reason = 0, ""
        try:
            operation.begin_printer(self._printer_operation_horizon())
            while primed < prime_mm:
                mm = min(step_mm, prime_mm - primed)
                result = self._action("extrude", head, op,
                                      lambda sub: self.printer.extrude(head, mm, sub),
                                      sub=op + ":prime:%d" % primed)
                if not result.ok:
                    reason = result.reason or "the extruder refused the move"
                    # Accepted is not completed. A lost terminal event, or a
                    # failure without explicit stopped evidence, retains the
                    # same printer-motion hold as an unconfirmed barrier.
                    if result.issued and not (self._closed(op) or self._aborting(op)) and (
                            result.event is None or
                            (result.event.kind != EventKind.ACTION_DONE
                             and result.event.data.get("motion") != "stopped")):
                        operation.hold_motion(result.evidence.submission_id,
                                              "manual prime motion unconfirmed: " + reason)
                    break
                primed += mm
            if self._closed(op) or self._aborting(op):
                return ManualLoadResult(False, primed, self.abort(op, "manual load aborted", head), False)
            if self.operation_manager.motion_holds(op):
                self.loaded.mark_uncertain(head, d, moved=True, identity=self.identities.get(head))
                operation.finish(Abort(reason))
                return ManualLoadResult(False, primed, reason or "printer motion is unconfirmed", False)
            if caps.toolhead_sensor and self.printer.read_presence(head) is not True:
                self.loaded.mark_uncertain(head, d, moved=True, identity=self.identities.get(head))
                operation.finish(Abort("inlet does not confirm filament after priming"))
                return ManualLoadResult(False, primed, "inlet does not confirm filament after priming", False)
            identity = self.identities.get(head) or FilamentIdentity()
            if not caps.toolhead_sensor:
                self.loaded.mark_uncertain(head, d, moved=True, identity=identity)
                operation.finish(Abort(self._no_sensor_text(head, caps)))
                return ManualLoadResult(False, primed, self._no_sensor_text(head, caps), False)
            self.loaded.commit_load(head, HeadLoad.loaded(d, identity, Evidence.TOOLHEAD_SENSOR))
            operation.finish(Abort(reason) if reason else Commit())
            return ManualLoadResult(not bool(reason), primed, reason, True)
        except Exception as original:
            critical = self.operation_manager.cleanup_exception(
                op, original, lambda: self.abort(op, "internal error during manual completion", head),
                "manual completion")
            if critical is not None:
                raise critical from original
            raise

    def load_gripped(self, head: str, gripped_mm: float, temperature: float = 0.0) -> Outcome:
        """PRELOAD-01: load a hand-fed head whose filament the screen already gripped `gripped_mm`
        past its sensor: mount, park at the purge position, heat, push the rest of the way, purge, wipe
        and record it loaded. `temperature` overrides the filament's own (0: the identity's).

        Every check runs before anything moves or heats. The record goes in transit, saved, after the
        sensors are quieted and before the push: a stop or failure from then on leaves the head in
        transit, and the same call is the retry. The purge and the wipe are the printer's `finish_load`,
        the ACE load's own call; nothing here extrudes anywhere else."""
        d = Destination(head)
        op = self._op("preload")
        self.preload_opened = False         # whether the checks passed and the operation opened
        if head not in self.topology.heads:
            return Outcome(False, "preflight", "head %s is not configured" % head, op)
        if self.topology.feed(head) != "direct":
            units = sorted({u for (u, _s), h in self.topology.wiring.items() if h == head})
            return Outcome(False, "preflight", "head %s is fed from %s; load it from its slot"
                           % (head, " and ".join(units)), op)
        load = self.loaded.get(head)
        if load.destination is not None and not load.destination.is_direct:
            # Any state: an in-transit or uncertain record of a unit slot is that slot's filament too.
            return Outcome(False, "preflight", "head %s holds filament from %s, or may; unload it first"
                           % (head, "%s:%d" % (load.destination.unit, load.destination.slot)), op)
        caps = self.printer.capabilities().heads[head]
        measured = caps.sensor_to_nozzle_mm
        if (isinstance(gripped_mm, bool) or not isinstance(gripped_mm, (int, float))
                or not math.isfinite(gripped_mm) or gripped_mm < 0
                or (measured and gripped_mm > float(measured) - 1)):
            return Outcome(False, "preflight", "GRIPPED=%s must be a length from 0 to %s mm" % (
                gripped_mm, ("%g" % (float(measured) - 1)) if measured else "the head's push length"), op)
        identity = self.identities.get(head) or FilamentIdentity()
        t_new = float(temperature or 0) or float(getattr(identity, "nozzle_temp", 0) or 0)
        if not math.isfinite(t_new) or not 0 < t_new <= self.config.max_temp:
            return Outcome(False, "preflight", "head %s has no filament temperature; set its filament first"
                           % head, op)
        present = self.printer.read_presence(head)
        if present is False:
            return Outcome(False, "sensor", self._preload_clear_text(head), op)
        if present is not True:
            return Outcome(False, "sensor", self._preload_unreadable_text(head), op)
        if self.operation_manager.blocks_submission():
            return Outcome(False, "reserve", "another operation is in progress; wait for it to finish, then try again", op)
        plan = self.resolve_purge(head, identity, False, t_new=t_new, incoming=d)
        problems = list(self.printer.preflight(("change_tool", "park", "purge", "wipe")))
        if not math.isfinite(plan.mm3) or plan.mm3 < 0:
            problems.append("purge volume %r for head %s is not a finite, non-negative number of mm^3"
                            % (plan.mm3, head))
        preflight_load = getattr(self.printer, "preflight_load", None)
        if preflight_load is not None and not problems:
            problems += list(preflight_load(head, plan.t_new, plan.mm3, capture_mm=0))
        if problems:
            return Outcome(False, "preflight", "; ".join(problems), op)
        operation = self.operation_manager.open(op, head, "preload", ("head:%s" % head, "printer:motion"))
        if operation is None:
            return Outcome(False, "reserve", "another operation is in progress; wait for it to finish, then try again", op)
        self.preload_opened = True
        try:
            operation.begin_printer(self._printer_operation_horizon())
            self._progress("plan", ["position", "heat", "purge"])
            self._progress("phase", "position")
            snap = self.printer.snapshot()
            if snap.active_head != head or not snap.mounted.get(head, False):
                self._progress("step", ("pick_up", None))
                selected = self.motion_executor.printer_event(
                    EventKind.HEAD_SELECTED, op + ":select", self.config.select_timeout_s,
                    lambda sub: self.printer.select_head(head, sub),
                    verify=lambda: (self.printer.snapshot().active_head == head
                                    and self.printer.snapshot().mounted.get(head, False)),
                    operation_id=op)
                if not selected.ok:
                    return self._fail("select_head", "head %s could not be picked up: %s"
                                      % (head, selected.reason or "no reason given"), op, head)
            parked = self._park(head, op)
            if not parked.ok:
                return self._fail("park", "head %s could not move to the purge position: %s"
                                  % (head, parked.reason or "no reason given"), op, head)
            self._progress("phase", "heat")
            heated = self.motion_executor.heater_ready(
                head, plan.t_high, op + ":heat", self.config.heat_timeout_s, self.config.ready_band_c)
            if not heated.ok:
                return self._fail("heat", self._closed(op) or "head %s did not reach %.0f °C"
                                  % (head, plan.t_high), op, head)
            if self._closed(op):
                return self._fail("heat", self._closed(op), op, head)
            # Before the push: the filament is still there, the watch is armed, the sensors are quiet,
            # and only then does the record say filament is moving (a quiet failure leaves it as it was).
            present = self._presence(head, caps)
            if present is not True:
                return self._fail("sensor", (self._preload_clear_text(head) + "; nothing was pushed")
                                  if present is False else self._preload_unreadable_text(head), op, head)
            self._watch_inlet(head)
            quiet_problem = self._quiet_sensor(head, op)
            if quiet_problem:
                return self._fail("quiet", quiet_problem, op, head)
            if self.loaded.mark_in_transit(head, d, identity) is False:
                return self._fail("persist", "head %s's record could not be saved; nothing was pushed" % head,
                                  op, head)
            self._progress("phase", "purge")
            self._purge_log(head, plan)
            push = self._push_mm(head, caps, past_sensor_mm=float(gripped_mm))
            step_down = plan.t_new if plan.t_new and plan.t_high > plan.t_new else None
            finished = self._action(
                "finish_load", head, op,
                lambda sub: self.printer.finish_load(
                    head, plan.mm3, sub, push_mm=push, step_down_c=step_down,
                    prime_mm3=self.config.purge_minimum_mm3,
                    on_step=lambda key: self._progress("step", (key, None))))
            self._purge_done(head, plan, finished)          # RB-35 §2
            if self._closed(op):
                return self._fail("finish_load", self._closed(op), op, head)
            if not finished.ok:
                return self._fail("finish_load", "loading head %s did not finish: %s. Its filament may be "
                                  "part way in; check the head" % (head, finished.reason or "the purge failed"),
                                  op, head)
            lost = self._inlet_continuity_lost(d, caps)
            if lost:
                if "cannot be read" in lost:
                    lost = self._preload_unreadable_text(head)
                else:
                    lost = ("head %s's filament sensor read clear during the load, so it is not confirmed. "
                            "The filament may have slipped or broken, or the sensor may not be reporting; "
                            "check the head" % head)
                return self._fail("finish_load", lost, op, head)
            if self._closed(op):
                return self._fail("finish_load", self._closed(op), op, head)
            if self.loaded.commit_load(head, HeadLoad.loaded(d, identity, Evidence.TOOLHEAD_SENSOR)) is False:
                return self._fail("persist", "head %s is loaded, but the record could not be saved" % head, op, head)
            step = (getattr(finished, "data", None) or {}).get("step_down")
            if isinstance(step, dict) and step.get("done") is False:
                # RB-35: said once, in the purge's own console line
                logging.warning("openace: head %s is loaded and purged, but cooling to %.0f C for the last prime "
                                "did not finish (%s)", head, float(step.get("target") or 0.0),
                                step.get("reason") or "no reason given")
            note = self.operation_manager.restore_quieted(op)
            held = operation.finish(Commit())
            if held:
                return Outcome(False, "held", held, op)
            return Outcome(True, "done", note or "", op)
        except Exception as original:
            critical = self.operation_manager.cleanup_exception(
                op, original, lambda: self.abort(op, "internal error during the preload", head), "preload")
            if critical is not None:
                raise critical from original
            raise

    @staticmethod
    def _preload_unreadable_text(head):
        """Outside a print there is no Resume: the person checks the sensor and presses Load again."""
        return "head %s's filament sensor cannot be read; check it, then try again" % head

    @staticmethod
    def _preload_clear_text(head):
        return ("head %s reads no filament at its sensor. The filament may have slipped out, or the sensor "
                "may not be reporting. Insert it until the head grips it, then try again" % head)

    def _purge_tail(self, head, op, total_mm, temp, stop_on_clear, step_mm=10, check_park=False):
        """Push `total_mm` through `head` in `step_mm` extruder steps at `temp` (the head is at the
        purge position already). `stop_on_clear`: stop at the head sensor's clear edge. `check_park`
        (UNLOAD-01): confirm the head is still at the purge spot before every step. Returns
        (pushed_mm, cleared, reason)."""
        if total_mm and temp and not self.motion_executor.heater_ready(
                head, temp, op + ":tail_heat", self.config.heat_timeout_s, self.config.ready_band_c).ok:
            return 0, False, "head %s did not reach %.0f to purge the tail" % (head, temp)
        caps = self.printer.capabilities().heads[head]
        pushed = 0
        while pushed < total_mm and not self._closed(op) and not self._aborting(op):
            if stop_on_clear and self._presence(head, caps) is False:
                return pushed, True, ""
            if check_park:
                why = self._purge_spot_problem(head)
                if why:
                    return pushed, False, ("head %s left the purge spot after %d mm of purge (%s); the purge "
                                           "stopped; %s" % (head, pushed, why, retry_words(self)))
            mm = min(int(step_mm), int(total_mm) - pushed)
            result = self._action("extrude", head, op, lambda sub, mm=mm: self.printer.extrude(head, mm, sub),
                                  sub="%s:tail:%d:%d" % (op, int(total_mm), pushed))
            if not result.ok:
                return pushed, False, "%s; %s" % (result.reason or "the extruder refused the move",
                                                  retry_words(self))
            pushed += mm
        if self._closed(op) or self._aborting(op):
            return pushed, False, "tail purge aborted; %s" % retry_words(self)
        return pushed, self._presence(head, caps) is False, ""

    @staticmethod
    def _is_retained(why) -> bool:
        """The pull-back ended with filament still at the head (RB-28 P2's trigger): typed RETAINED,
        or the reverse envelope's no-progress once its re-seat retries are spent."""
        from .typed_failure import OutcomeClass
        return (OutcomeClass.RETAINED in getattr(why, "classes", ())
                or bool(getattr(why, "detail", {}).get("retained")))

    @staticmethod
    def _retained_failure(alert, evidence=""):
        from .typed_failure import OutcomeClass, TypedFailure
        text = alert + (" (what openACE saw: %s)" % evidence if evidence else "")
        return TypedFailure({OutcomeClass.INSPECT, OutcomeClass.RETAINED}, text)

    @staticmethod
    def _unload_pause_stage(why):
        """The pause stage a screen keys on (never the text): P2's alert after the purge is
        `retained`, an unreadable head sensor `sensor_unreadable`, anything else `unload`."""
        from .typed_failure import OutcomeClass
        classes = getattr(why, "classes", ())
        if (getattr(why, "detail", None) or {}).get("held"):
            return "held"                  # UNLOAD-01 case (c): nothing was pushed forward
        if OutcomeClass.RETAINED in classes and OutcomeClass.INSPECT in classes:
            return "retained"
        if OutcomeClass.SENSOR_UNREADABLE in classes:
            return "sensor_unreadable"
        return "unload"

    def _retained_text(self, head, source, purged):
        """RB-28 P2's alert: a physical problem and what to check; never a question."""
        return ("head %s still reads filament after pulling %s back and purging %d mm. There may be "
                "broken filament in head %s's tube, or head %s's filament sensor may be faulty. Check "
                "them, then %s" % (head, self._label(source) if source is not None and
                                    not source.is_direct else "its filament", purged, head, head, job_retry_words(self)))

    def _purge_spot_problem(self, head):
        """'' when the head is at the target's purge position, else why not."""
        at_park = getattr(self.printer, "at_park", None)
        if at_park is None:
            return "the printer cannot report the purge position"
        ok, why = at_park(head)
        return "" if ok else (why or "not at the purge position")

    def _settle_retained(self, head, op, source, temp, why, recipe, purge_recipe=None):
        """UNLOAD-01 (owner OD1): an unload that ended with the head sensor still reading filament.
        (a) the slot reads empty: purge to clear plus `runout_purge_mm`, bounded by the slot's distance
        to the head; (b) the encoder says the strand end should have cleared: the same purge, capped at
        RETAINED_PURGE_MAX_MM; (c) anything else: pause before any forward motion. Pairs mode keeps
        today's purge (out of scope). Returns (failure or '', purged)."""
        case = self._retained_case(recipe, why)
        if case == "c":
            logging.info("openace: unload of %s held, not purged: %s", source, why)
            return self._held_failure(head, source), False
        alert = self._purge_retained(head, op, source, temp, broken=not why.detail.get("released"),
                                     recipe=purge_recipe, case=case)
        failure = alert and self._retained_failure(alert, str(why))
        return failure, not failure

    def _retained_case(self, recipe, why):
        from .unload import UNLOAD_SLACK_MM
        if (recipe or {}).get("mode") != "rollback_assist":
            return None                    # pairs mode keeps today's purge (UNLOAD-01 scope)
        if why.detail.get("released"):
            return "a"
        totals = self.unload_status.setdefault("totals", {"tries": 0, "ext_commanded_mm": 0,
                                                          "ext_completed_mm": 0, "ace_encoder_mm": 0.0,
                                                          "unmeasured_tries": 0})
        loose = 0.0
        try:
            loose = float(recipe["recipe"]["remainders"].get(recipe["tip"]["profile"].name) or 0.0)
        except (KeyError, TypeError, AttributeError):
            loose = 0.0
        totals["loose_mm"], totals["slack_mm"] = loose, UNLOAD_SLACK_MM
        # The largest single try, never the sum: buffer slack re-taken on every try against a held
        # strand would add up past the threshold. The total stays for the report.
        if loose > 0 and float(totals.get("ace_encoder_max_mm") or 0.0) >= loose + UNLOAD_SLACK_MM:
            return "b"
        return "c"

    def _held_failure(self, head, source):
        """UNLOAD-01 case (c): the evidence, the possible causes, nothing pushed (stage `held`)."""
        totals = self.unload_status.get("totals") or {}
        tries = int(totals.get("tries") or 0)
        unmeasured = int(totals.get("unmeasured_tries") or 0)
        label = self._label(source)
        def n(count):
            return "%d %s" % (count, "try" if count == 1 else "tries")
        if tries and unmeasured >= tries:
            encoder = "%s's encoder gave no reading on %s" % (label, n(unmeasured))
        elif unmeasured:
            encoder = "%s's encoder measured %.0f mm and gave no reading on %s" % (
                label, float(totals.get("ace_encoder_mm") or 0.0), n(unmeasured))
        else:
            encoder = "%s's encoder measured %.0f mm" % (label, float(totals.get("ace_encoder_mm") or 0.0))
        text = ("head %s could not unload %s: the filament did not come back. The extruder pulled back %g mm "
                "over %s, %s, and head %s's filament sensor read filament the whole time. Possible causes: "
                "filament held at the nozzle (a blob or swollen tip), filament held in the tube between %s "
                "and head %s, the extruder slipping on the filament, or head %s's filament sensor. Nothing "
                "was pushed forward. Check head %s and %s's tube, then %s"
                % (head, label, totals.get("ext_completed_mm", 0), n(tries), encoder, head, label, head, head,
                   head, label, retry_words(self)))
        self.unload_status["held"] = True
        return TypedFailure({FC.INSPECT}, text, {"held": True})

    def _retained_bound(self, source, case):
        """(search_mm, words): how far the clear-edge search may push. (a): the slot's own distance to
        the head (learned, else configured); (b) and the fallback: RETAINED_PURGE_MAX_MM less the
        past-clear purge; pairs mode: `runout_purge_mm`."""
        from .unload import RETAINED_PURGE_MAX_MM
        past = int(self.config.runout_purge_mm)
        if case is None:
            return past, ""
        if case == "a" and source is not None and not source.is_direct:
            # RB-34 (#99): the tail must be cleared from the whole route: the route by the larger count
            head_mm = self._head_hi(source)
            if head_mm is None:
                head_mm = self.config.path_clear_mm.get("%s:%d" % (source.unit, source.slot))
            if head_mm:
                # The head distance runs from the ACE's resting position, which sits well past the
                # feeder grip, and a configured path_clear_mm is a clearance withdrawal: a tail can be
                # longer than either. One more `runout_purge_mm`, and never less than the fallback.
                search = max(int(math.ceil(float(head_mm))) + past, RETAINED_PURGE_MAX_MM - past)
                return search, ", %s's full distance to head %s," % (self._label(source), source.head)
        return max(1, RETAINED_PURGE_MAX_MM - past), ""

    def _retained_cap_text(self, head, source, case, pushed, words):
        label = self._label(source) if source is not None and not source.is_direct else "its filament"
        if case == "a":
            seen = "%s reads empty: its spool has run out or let go" % label
            causes = "filament the purge did not push out of head %s, or head %s's filament sensor" % (head, head)
        else:
            totals = self.unload_status.get("totals") or {}
            seen = ("%s's encoder measured %.0f mm coming back on one try (%.0f mm would have cleared the head, "
                    "allowing for slack)" % (label, float(totals.get("ace_encoder_max_mm") or 0.0),
                                   float(totals.get("loose_mm") or 0.0) + float(totals.get("slack_mm") or 0.0)))
            causes = ("a broken piece of filament in head %s that the purge did not push out, or head %s's "
                      "filament sensor" % (head, head))
        return ("head %s still reads filament after purging %d mm%s at the purge spot. %s. Possible causes: %s. "
                "Check head %s, then %s" % (head, pushed, words, seen, causes, head, retry_words(self)))

    def _purge_retained(self, head, op, source, temp, broken, recipe=None, case=None):
        """RB-28 P2: filament the slot does not pull back. Purge `runout_purge_mm` watching the head
        sensor; if it clears, purge one more `runout_purge_mm` (the tail between sensor and nozzle) and
        record the head empty. `broken` (the pull-back trigger, where `source` still grips the
        spool-side piece): that slot is then localized forward to the now-empty head's sensor and taken
        home, before anything else moves. Returns '' (head empty, carry on) or the alert text."""
        total = int(self.config.runout_purge_mm)
        if self.buffer_owners.get(head) is not None and not self._stop_buffer(head):
            return "the feed assist on head %s could not be confirmed off before the purge; %s" % (
                head, retry_words(self))
        search, words = self._retained_bound(source, case)
        checked = case is not None
        if checked and self._purge_spot_problem(head):
            # UNLOAD-01: forward purges happen only at the purge spot.
            park = self._park(head, op)
            if not park.ok or self._purge_spot_problem(head):
                return ("head %s still reads filament and could not reach the purge spot, so nothing was "
                        "pushed forward; %s" % (head, retry_words(self)))
        pushed, cleared, reason = self._purge_tail(head, op, search, temp, stop_on_clear=True,
                                                   check_park=checked)
        if checked:
            self.unload_status["purge"] = {"case": case, "purged_mm": pushed,
                                           "cleared_at_mm": pushed if cleared else None}
        if reason:
            self._tail_purge_said(head, source, pushed, "it did not pull back")     # RB-35 §3 (the alert has the reason)
            return reason
        if not cleared:
            self._tail_purge_said(head, source, pushed, "it did not pull back")             # RB-35 §3
            if checked:
                return self._retained_cap_text(head, source, case, pushed, words)
            return self._retained_text(head, source, pushed)
        more, _cleared, reason = self._purge_tail(head, op, total, temp, stop_on_clear=False,
                                                  check_park=checked)
        if checked:
            self.unload_status["purge"]["purged_mm"] = pushed + more
        if reason:
            self._tail_purge_said(head, source, pushed + more, "it did not pull back")  # RB-35 §3 (the alert has it)
            return reason
        self.loaded.set(head, HeadLoad.empty(Evidence.TOOLHEAD_SENSOR))
        self._head_tool.pop(head, None)
        # RB-35 §3: one console line after the purge, and the same labelled words in the note
        said = self._tail_purge_said(head, source, pushed + more, "it did not pull back")
        if said:
            self.last_note = (self.last_note + "; " if self.last_note else "") + said
        if broken and source is not None and not source.is_direct:
            # The spool-side piece is still gripped by its slot, its tip anywhere below the hub: find it
            # forward (the head is empty, so its sensor stops it) and take it home before another slot
            # moves into that hub (hub-jam rule). On a fixed-path route too (review): the incoming load's
            # normal initial rollback would otherwise pull it back the full retract_mm blind. A unit
            # that cannot measure its moves cannot be localized: the change ends in the alert instead.
            unit = self.units.get(source.unit)
            if unit is None or not measures_travel(unit):
                return self._broken_strand_text(head, source)
            if not self._rb25(source):
                return self._find_fixed_path_strand(head, source, op, recipe)
            self.loaded.set_parked(source, None)
            why = self._localize(source, op, 0.0, None, home=True)
            if why:
                return why
            if recipe is not None and self._position(source)[0] == "rest":
                # It is home: the incoming load must not roll it back again as the outgoing source.
                record = self.loaded.parked(source) or {}
                # RB-34 (#105): the clearance credit is far-side: the record's smaller count (`back_mm`)
                recipe["clearance_observed_mm"] = max(float(recipe.get("clearance_observed_mm", 0.0) or 0.0),
                                                      float(record.get("back_mm") or 0.0), 1.0)
        return ""

    def _find_fixed_path_strand(self, head, source, op, recipe):
        """P2 broken strand on a fixed-path route (path_clear_mm configured): feed the spool-side piece
        forward to the now-empty head's sensor, then withdraw it the route's configured clearance -- the
        same known withdrawal a normal unload of this route makes. Never the blind retract_mm the
        incoming load would otherwise roll it back from an unknown point."""
        key = "%s:%d" % (source.unit, source.slot)
        clearance = int(self.config.path_clear_mm.get(key) or 0)
        fed = self._edge_feed(source, op + ":p2find")
        caps = self.printer.capabilities().heads[head]
        if not fed.ok or self._presence(head, caps) is not True or clearance <= 0:
            return self._broken_strand_text(head, source)
        frozen = self._adaptive_freeze(source)
        back = self._stage_withdraw(source, op, "p2:clear", clearance, frozen)
        if back is None or self._presence(head, caps) is not False:
            return self._broken_strand_text(head, source)
        if recipe is not None:
            # It is clear of the hub by its route's own clearance: the incoming load must not roll it
            # back again as the outgoing source.
            # RB-34 (#106): credited by the withdrawal's smaller count
            recipe["clearance_observed_mm"] = max(float(recipe.get("clearance_observed_mm", 0.0) or 0.0),
                                                  float(back[0]), 1.0)
        return ""

    def _p3_probe(self, d, op, lost):
        """RB-28 P3: a strand no slot grips may sit in the head's tube. The incoming slot is probed
        forward with the RB-25 localization (measured chunks; on contact it backs off margin + spring)
        before the load: contact -> the alert, with no feed retries against a loose strand at the hub;
        arrival or a clear path -> the load goes on."""
        unit = self.units.get(d.unit)
        if unit is None or not measures_travel(unit):
            return ""                             # nothing measures the path; the load's own checks apply
        self.loaded.set_parked(d, None)
        why = self._localize(d, op, 0.0, None, home=True)
        if why:
            return why
        status = getattr(self, "localize_status", {}) or {}
        if status.get("result") == "head":
            self.loaded.clear_strand(d.head)      # filament reached the sensor: the tube is clear
        if status.get("result") == "contact":
            what = ("%s's filament may still be in it" % self._label(lost) if lost.unit
                    else "a loose strand may still be in it")
            return ("something blocks head %s's tube about %.0f mm from %s's spool (%s). Check head %s's feed "
                    "tube, then %s"
                    % (d.head, float(status.get("forward_mm") or 0.0), self._label(d), what, d.head, job_retry_words(self)))
        if self._position(d)[0] != "rest" and status.get("result") != "head":
            self.loaded.clear_parked(d)
        return ""

    def _say_console(self, text):
        console = getattr(self.config, "console", None)
        if console is None:
            return
        try:
            console(text)
        except Exception:
            logging.exception("openace: a console line could not be shown")

    def _broken_strand_text(self, head, source):
        return ("head %s is clear, but %s's filament broke and the piece it still holds could not be found "
                "safely. There may be broken filament in head %s's tube; check it, then %s"
                % (head, self._label(source), head, job_retry_words(self)))

    def purge_runout_tail(self, head: str, step_mm: int = 10) -> Outcome:
        """The spool feeding `head` ran out and its tail has passed the head sensor (operator,
        2026-11-26): at the purge position, push `runout_purge_mm` through to clear the tail, and
        record the head empty. The print is already paused; RESUME loads the replaced spool."""
        op = self._op("runout")
        load = self.loaded.get(head)
        if load.state != "loaded" or load.destination is None or load.destination.is_direct:
            return Outcome(False, "preflight", "head %s does not hold an ACE-fed filament" % head, op)
        caps = self.printer.capabilities().heads[head]
        if not caps.toolhead_sensor or self.printer.read_presence(head) is not False:
            return Outcome(False, "preflight", "head %s sensor does not read clear" % head, op)
        if self.operation_manager.blocks_submission():
            return Outcome(False, "reserve", "an operation is in progress", op)
        operation = self.operation_manager.open(op, head, "runout", ("head:%s" % head, "printer:motion"))
        if operation is None:
            return Outcome(False, "reserve", "resources busy", op)
        total = int(self.config.runout_purge_mm)
        temp = float(load.identity.nozzle_temp) if load.identity and load.identity.nozzle_temp else 0.0
        pushed, reason = 0, ""
        try:
            operation.begin_printer(self._printer_operation_horizon())
            if self.buffer_owners.get(head) is not None:
                self._stop_buffer(head)
            park = self._park(head, op)
            if not park.ok:
                reason = "could not reach the purge position%s" % (": %s" % park.reason if park.reason else "")
            else:
                pushed, _cleared, reason = self._purge_tail(head, op, total, temp, stop_on_clear=False,
                                                            step_mm=step_mm)
                # RB-35 §3: the purge said once, after it, with labels
                self._tail_purge_said(head, load.destination, pushed, "runout tail", reason)
            if self._closed(op) or self._aborting(op):
                return self._fail("runout", "tail purge aborted", op, head)
            # Whatever was pushed, the source is gone from the head's sensor: the head is empty of it.
            self.loaded.set(head, HeadLoad.empty(Evidence.TOOLHEAD_SENSOR))
            self._head_tool.pop(head, None)
            operation.finish(Abort(reason) if reason else Commit())
            return Outcome(not reason, "done" if not reason else "runout",
                           reason or "purged %d mm of tail" % pushed, op)
        except Exception as original:
            critical = self.operation_manager.cleanup_exception(
                op, original, lambda: self.abort(op, "internal error during the runout purge", head), "runout purge")
            if critical is not None:
                raise critical from original
            raise

    def _source_conflict(self, d: Destination, load) -> str:
        """Why `d` cannot be selected over the KIND of filament in the head right now, in plain words
        (RB-28 P4: never a question). A selection resolves these itself (`_resolve_kind_change`); this
        text is for the checks that cannot move anything (print submission, the hand-load flow).

          * hand-fed filament in the head, ACE tool wanted: openACE has no motor behind it; it is freed
            and the person pulls it out;
          * ACE filament in the head, hand-fed tool wanted: it is unloaded first.
        Returns "" when there is none."""
        if load.state != "loaded" or load.destination is None or load.destination == d:
            return ""
        if load.destination.is_direct and not d.is_direct:
            return self._hand_out_text(d.head, d)
        if d.is_direct and not load.destination.is_direct:
            return "head %s holds filament from %s; unload it first" % (d.head, self._label(load.destination))
        return ""

    def _resolve_kind_change(self, tool, d, load, caps):
        """RB-28 P4 inside a selection. Returns (load, None) to carry on, or (load, Outcome) to stop."""
        if (load.destination is not None and load.destination.is_direct and load.state == "loaded"
                and caps.toolhead_sensor and self._presence(d.head, caps) is False):
            # P0: the hand-fed filament was pulled out; the sensor clearing settles the head empty.
            load = HeadLoad.empty(Evidence.TOOLHEAD_SENSOR)
            self.loaded.set(d.head, load)
            self._head_tool.pop(d.head, None)
            self.__dict__.setdefault("_hand_freed", set()).discard(d.head)
            return load, None
        if (not d.is_direct and load.state == "loaded" and load.destination is not None
                and load.destination.is_direct):
            out = self.free_hand_filament(d.head, load, self._op("handout"), d)
            if out.ok:
                return self.loaded.get(d.head), None
            self._pause(tool, d, out.stage, out.reason)
            return load, out
        if (d.is_direct and load.destination is not None and not load.destination.is_direct
                and load.state in ("loaded", "unknown")):
            # ACE filament, a hand-fed tool wanted: it is unloaded to rest, then the hand-load flow.
            out = self.unload_head(d.head, cool=False)
            if not out.ok:
                self._pause(tool, d, out.stage, out.reason)
                return load, out
            return self._corroborate_persisted(d.head, caps, requested=d), None
        return load, None

    def select_destination(self, selection: "Selection") -> Outcome:
        """Carry out an already-resolved selection. This never re-resolves routing (R1)."""
        self._rb25_replan = False
        self._replan_pass = False
        out = self._select_destination_once(selection)
        if not out.ok and out.stage == "replan" and getattr(self, "_rb25_replan", False):
            # RB-25 (review rounds 3/4): another slot's filament was found at this head's sensor while
            # clearing the path; the head's record now names it, so the same request is planned again,
            # in the same command, as a change from that slot (no second press).
            self._rb25_replan = False
            self._replan_pass = True
            try:
                out = self._select_destination_once(selection)
            finally:
                self._replan_pass = False
        return out

    def same_tool_noop(self, selection: "Selection", paused=None) -> bool:
        """PERF-01 Part A: whether this selection is a T<n> for the tool already loaded, selected and mounted, with
        nothing to do (no heat, no tool change, no assist change). Pure: it reads and never writes or yields.
        `paused`: the pause record as it was before any supersede (review A1)."""
        try:
            tool, d = selection.tool, selection.destination
            if d is None or d.is_direct:
                return False                      # a hand-fed head keeps `_confirm_direct`
            if tool != self.current_tool or self._head_tool.get(d.head) != tool:
                return False                      # (after a restart current_tool is None: the full path, once)
            if paused and (paused.get("job") is None or paused.get("job") == selection.routing_revision):
                return False
            load = self.loaded.get(d.head)
            if not (load.state == "loaded" and load.verified and load.destination == d):
                return False
            snap = self.printer.snapshot()
            if snap.active_head != d.head or not snap.mounted.get(d.head, False):
                return False
            caps = self.printer.capabilities().heads[d.head]
            if caps.toolhead_sensor and self._presence(d.head, caps) is not True:
                return False
            if not validate(tool, selection.expectations, self.identities.get(identity_key(d)), caps.nozzle,
                            self.config.temp_tolerance).ok:
                return False                      # (review M1) the full path pauses on the mismatch
            if self.operation_manager.blocks_submission() or self.operation_manager.recovery_obligations():
                return False
            unit = self.units.get(d.unit)
            if unit is None or unit.stop_obligations():
                return False
            active = self.config.print_active
            if self._print_assist(d):
                owner = self.buffer_owners.get(d.head)
                if active is None or active():
                    if (owner is None or owner.destination != d or owner.state != ASSIST_ENABLED
                            or owner.direction != "feed" or owner.session != unit.snapshot().session):
                        return False
                elif owner is not None:
                    return False                  # at idle the full path switches it off
            if self._on_tail(d):
                return False                      # RB-31 B4: a re-select releases a held tail
            return True
        except Exception:
            logging.exception("openace: the same-tool check failed; taking the full selection")
            return False

    def select_noop(self, selection: "Selection", op: Optional[str] = None) -> Outcome:
        """PERF-01 Part A: record a same-tool selection that has nothing to do. No operation, no heater, no motion."""
        tool, d = selection.tool, selection.destination
        op = op or self._op("select")
        self.expectations = selection.expectations
        self._selection_from_tool = (d.head, self._head_tool.get(d.head), selection.routing_revision)
        self.job_key = selection.routing_revision
        self.current_tool = tool
        self._head_tool[d.head] = tool
        return Outcome(True, ALREADY_LOADED, "already loaded", op)

    def _select_destination_once(self, selection: "Selection") -> Outcome:
        op = self._op("select")
        self.operation_manager.request_abort("", ())
        self._stop_window = self._deferred_stop = self._tip_window = None   # a held stop never outlives its operation
        tool, d = selection.tool, selection.destination
        self.expectations = selection.expectations
        paused = getattr(self, "paused", None)
        if paused and paused.get("job") is not None and paused.get("job") != selection.routing_revision:
            self.paused = None          # a pause from a previous job is meaningless now
            paused = None
        paused_record = paused          # PERF-01 (review A1): as it was BEFORE `_supersede_pause` clears it
        if paused:
            # An earlier failure is a record, not a gate: whoever asks for a selection now gets it,
            # and every physical check below still applies. What a paused print needs afterwards is
            # kept by the binding's resume record, not by this admission view.
            self._supersede_pause("selecting T%s" % tool)
        stop_refusal = self._settle_stops(*self.units)
        if stop_refusal:
            return Outcome(False, "preflight", stop_refusal, op)
        if selection.purge_from_tool is not None:
            self._head_tool.setdefault(d.head, selection.purge_from_tool)
        # Provenance for a pause is captured HERE, in the selection's own context, before any failure
        # path can drop it; it is job-scoped through `set_job`.
        self._selection_from_tool = (d.head, self._head_tool.get(d.head), selection.routing_revision)
        self.job_key = selection.routing_revision
        ident = self.identities.get(identity_key(d))
        caps = self.printer.capabilities().heads[d.head]
        if d.is_direct and (self.job is not None or
                            (self.config.job_active is not None and self.config.job_active())):
            problems = self._manual_identity_problems(d.head)
            if problems:
                return Outcome(False, "validate", "; ".join(problems), op)
        v = validate(tool, self.expectations, ident, caps.nozzle, self.config.temp_tolerance)
        if not v.ok:
            return Outcome(False, "validate", v.reason, op)
        self._in_transit_recycle = None
        self._in_transit_reseat = None
        self._in_transit_blocked = None
        # RB-25: where the requested slot's filament is before anything changes, for `head_mm` learning
        # (only a first attempt from rest may set it) and for the arrival bound of a hub-parked slot.
        self._rb25_start = None
        self._rb25_attempt = self._rb25_pending_head = self._rb25_pending_hub = None
        self._found_in_tube = self._guard_refusal = self._rb25c_last_stall = self._pair_refusal = None
        if self._rb25(d):
            kind, out = self._position(d)
            self._rb25_start = (d, kind, out, self._rest_kind(d), self._rest_info(d))
            # RB-25C: the count that put it where it starts (a parked record is cleared once it loads)
            self._rb25c_sel_back = {d: (self.loaded.parked(d) or {}).get("back_mm")}
        load = self._corroborate_persisted(d.head, caps, requested=d)
        blocked = self._in_transit_blocked
        self._in_transit_blocked = None
        if blocked is not None and blocked[0] == d.head:
            # Nothing moves into a path another slot's filament may still occupy (review 2026-11-29).
            self._pause(tool, d, "path", blocked[1])
            return Outcome(False, "path", blocked[1], op)
        if self._needs_identify(d.head, load, caps):
            # RB-28 P1: filament openACE did not load, at a head with two or more ACE routes. It is
            # identified before anything heats; nobody is asked what it is.
            found, why = self.identify_occupant(d.head)
            if not found:
                self._pause(tool, d, "identify", why)
                return Outcome(False, "identify", why, op)
            load = self._corroborate_persisted(d.head, caps, requested=d)
        if d.is_direct and self._in_transit_reseat == d.head:
            # A hand-fed tool cannot be loaded over an ACE strand left in the tube: withdraw it as
            # OPENACE_UNLOAD does, then select the tool on the now empty head.
            self._in_transit_reseat = self._in_transit_recycle = None
            out = self.unload_head(d.head, cool=False)
            if not out.ok:
                self._pause(tool, d, out.stage, out.reason)
                return out
            load = self._corroborate_persisted(d.head, caps, requested=d)
        recycle = self._in_transit_recycle == d.head
        if self._in_transit_reseat == d.head and load.destination == d:
            # The filament left in the tube is the one being asked for: it is simply fed on to the head.
            self._in_transit_reseat = None
            recycle = False
            load = HeadLoad.empty(Evidence.TOOLHEAD_SENSOR)
        load, stopped = self._resolve_kind_change(tool, d, load, caps)
        if stopped is not None:
            return stopped
        needs_change = (not d.is_direct) and (recycle or not (load.state == "loaded" and load.destination == d and load.verified))
        if not needs_change and not recycle and self.same_tool_noop(selection, paused_record):
            return self.select_noop(selection, op)
        old = load.destination if (needs_change and load.state == "loaded" and load.verified and load.destination and not load.destination.is_direct) else None
        adaptive_sources = self._adaptive_sources(d) if needs_change else []
        if old is None and load.verified_empty:
            # A head whose sensor reads clear is loaded by moving the requested spool and nothing else.
            # Live 2026-11-27: the hub arbitration that used to run here pulled every other spool on
            # the hub back 50 mm per attempt and cycled a bystander to the head to test the path; two
            # RESUMEs wound Green out of its slot twice. A spool left in the hub by an interrupted
            # change is on record (`in_transit_out`) and is dealt with before this point.
            adaptive_sources = []
        if adaptive_sources and old is not None and old not in adaptive_sources:
            return Outcome(False, "preflight", "previous source is unavailable for adaptive clearance", op)
        self._selection_adaptive_sources = adaptive_sources
        self._selection_adaptive_deadline = None
        keys = ["head:%s" % d.head, "printer:motion"]
        for candidate in adaptive_sources:
            keys += unit_keys(candidate.unit, candidate.slot, self.units[candidate.unit].capabilities())
        if not d.is_direct:
            keys += unit_keys(d.unit, d.slot, self.units[d.unit].capabilities())
        if old is not None:
            keys += unit_keys(old.unit, old.slot, self.units[old.unit].capabilities())
        unload_recipe = None
        if old is not None:
            unload_recipe, problems = self._unload_recipe(old, load, adaptive=bool(adaptive_sources))
            if problems:
                return Outcome(False, "preflight", "; ".join(problems), op)
        if unload_recipe is not None and adaptive_sources and self._rb25(old):
            # RB-25 (spec S0): the departing slot's withdrawal is frozen here from ITS distances: to just
            # behind the hub, to rest, or (neither known) the normal rollback inside the unload.
            self._plan_withdrawal(unload_recipe, old, "swap")
            unload_recipe["stage"] = self._plan_stage(unload_recipe, d, adaptive_sources)
        if unload_recipe is not None and not unload_recipe.get("rb25"):
            # Freeze this decision BEFORE unload measures any travel. A saved route follows
            # unload -> saved clearance -> load. Only a missing route enters distance learning;
            # measured progress during that learning must not masquerade as a saved distance.
            unload_recipe["clearance_known"] = unload_recipe["path_clear_mm"] > 0
        self._selection_unload_recipe = unload_recipe
        if needs_change and self._rb25(d):
            keys += self._reservation_keys_for_parked(d.head)
        keys = list(dict.fromkeys(keys))
        why = next((problem for candidate in adaptive_sources
                    for problem in [self._buffer_preflight(candidate)] if problem), "")
        why = why or self._buffer_preflight(d)
        if why:
            return Outcome(False, "preflight", why, op)
        # PURGE-02 §B: resolved once per selection; the preflight and the load use the same plan.
        outgoing = load.destination if load.state == "loaded" and load.destination != d else None
        self._purge_plan = self.resolve_purge(d.head, ident, self._slicer_change(), tool,
                                              selection_temperature(ident, self.expectations.get(tool)),
                                              outgoing=outgoing, incoming=d,
                                              outgoing_identity=load.identity if outgoing is not None else None)
        if self.buffer_owners or self._buffer_required(d):
            exp = self.expectations.get(tool)
            temp = selection_temperature(ident, exp)
            problems = self._preflight(d, caps, needs_change, old is not None, temp, self._purge_plan.mm3)
            if problems:
                return Outcome(False, "preflight", "; ".join(problems), op)
            self._preparing_select = op
            try:
                why = self._prepare_buffer_selection(d, needs_change, op, keys)
            finally:
                self._preparing_select = None
            if why:
                # R-e: nothing has moved yet; the record before the selection still stands.
                self._finish_abort(op)
                return Outcome(False, "reserve", why, op)
        operation = self.operation_manager.open(op, d.head, "select", keys)
        if operation is None:
            busy = [k for k in keys if self.operation_manager.holder(k) not in (None, op)]
            self._lease_buffer(d.head)
            return Outcome(False, "reserve", "resources busy: %s" % busy, op)
        exp = self.expectations.get(tool)
        load_temp = selection_temperature(ident, exp)
        # PREFLIGHT before anything moves (R34): every printer action this change will need, checked
        # while refusing is still free. Discovering mid-change that the purge macro is unqualified
        # leaves filament half-loaded in a hot nozzle. Every load NUMBER is checked here too
        # (R-preflight): the capture distance and step, the gate, the purge volume and, through the
        # adapter, the target temperature and the extrude-only distance.
        problems = self._preflight(d, caps, needs_change=needs_change, unloading=old is not None,
                                   load_temp=load_temp, purge_mm3=self._purge_plan.mm3)
        if problems:
            operation.finish(Abort("; ".join(problems)),
                             after_release=lambda: self._lease_buffer(d.head))
            return Outcome(False, "preflight", "; ".join(problems), op)
        operation.begin_printer(self._printer_operation_horizon())
        self.last_note = ""
        self._progress("plan", ["position"] + (["heat", "unload"] if needs_change and old is not None else [])
                       + (["feed", "capture", "purge"] if needs_change else ["heat"]))
        self._progress("phase", "position")
        try:
            # Step 3 (spec section 2): start heating early so it overlaps the physical select/park/unload
            # work below. When an old filament must first be unloaded, heat to the unload target (the
            # currently loaded identity's nozzle_temp, falling back to the new tool's load_temp) rather
            # than skipping -- `_change_filament` still waits for readiness at its own pace.
            if needs_change and old is not None:
                early_temp = float(load.identity.nozzle_temp) if load.identity and load.identity.nozzle_temp else load_temp
                if early_temp:
                    r = self.printer.set_temp(d.head, early_temp, op + ":heat")
                    if not r.ok:
                        return self._fail("heat", "set_temp rejected: %s" % r.reason, op, d.head)
            elif load_temp:
                # PURGE-02 §C: a load heats to T_high (the hotter of the old and new filaments).
                heat = self._purge_plan.t_high if needs_change else load_temp
                r = self.printer.set_temp(d.head, heat, op + ":heat")
                if not r.ok:
                    return self._fail("heat", "set_temp rejected: %s" % r.reason, op, d.head)
            snap = self.printer.snapshot()
            if snap.active_head != d.head:
                self._progress("step", ("pick_up", None))
                if not self.motion_executor.printer_event(
                        EventKind.HEAD_SELECTED, op + ":select", self.config.select_timeout_s,
                        lambda sub: self.printer.select_head(d.head, sub),
                        verify=lambda: self.printer.snapshot().active_head == d.head,
                        operation_id=op).ok:
                    return self._fail("select_head", "head %s selection failed" % d.head, op, d.head)
            elif not snap.mounted.get(d.head, False):
                # The head is the active extruder but sits in its dock (a restart or a manual tool
                # change left it there). Operator rule (2026-09-20): mount it ourselves through the
                # vendor tool change instead of refusing. Nothing else moves until the printer
                # reports it mounted.
                self._progress("step", ("pick_up", None))
                if not self.motion_executor.printer_event(
                        EventKind.HEAD_SELECTED, op + ":mount", self.config.select_timeout_s,
                        lambda sub: self.printer.select_head(d.head, sub),
                        verify=lambda: self.printer.snapshot().mounted.get(d.head, False),
                        operation_id=op).ok:
                    return self._fail("select", "head %s is the active extruder but is not mounted and "
                                                "could not be: %s" % (d.head, self._mount_evidence(d.head)),
                                      op, d.head)
            if self._closed(op):        # I4 (F1): head selection and mount yield to the reactor
                return self._fail("select", self._closed(op), op, d.head)
            if needs_change:
                self._purge_log(d.head, self._purge_plan)
                out = self._change_filament(tool, d, ident, load, old, self._purge_plan.t_high or load_temp, op)
                if not out.ok:
                    return out
            elif d.is_direct:
                out = self._confirm_direct(d, ident, op)
                if not out.ok:
                    return out
            if load_temp and not self.motion_executor.heater_ready(
                    d.head, load_temp, op + ":ready", self.config.heat_timeout_s,
                    self.config.ready_band_c).ok:
                return self._fail("ready", "head %s did not reach %.0f" % (d.head, load_temp), op, d.head)
            if self._closed(op):
                return self._fail("ready", self._closed(op), op, d.head)
            # ACE 2 feed assist feeds WITHOUT BOUND when nothing pulls the filament (live incident,
            # 2026-09-19): the persistent owner runs only while a print is active. Outside a print the
            # head stays loaded with assist off; the print's own selection turns it on.
            active = self.config.print_active
            if self._print_assist(d) and (active is None or active()):
                why = self._start_buffer(d, op, release_tail=True)    # this head extrudes next (RB-31)
                if why:
                    return self._fail("assist", why, op, d.head)
            elif self._print_assist(d) and d.head in self.buffer_owners:
                if not self._stop_buffer(d.head):
                    return self._fail("assist", "the feed assist could not be confirmed off after the load; %s" % retry_words(self), op, d.head)
            if self._closed(op):
                # Closed across the assist start or stop: the abort's interrupted-unknown stands and
                # an owner started across it is switched off again.
                if d.head in self.buffer_owners:
                    self._stop_buffer(d.head)
                return self._fail("assist", self._closed(op), op, d.head)
            self.current_tool = tool
            self._head_tool[d.head] = tool
            # A late stop fault may arrive after the load itself succeeded.  Do not leave an assist
            # owner borrowed from a workflow that is about to become recovery-held.
            if self.operation_manager.has_obligations(op) and d.head in self.buffer_owners:
                self._stop_buffer(d.head)
            held_reason = operation.finish(
                Commit(self.last_note), after_release=lambda: self._lease_buffer(d.head))
            if self.operation_manager.is_held(op):
                return Outcome(False, "held", held_reason or
                               "the change completed but the unit has not confirmed every stop; %s" % retry_words(self),
                               op)
            return Outcome(True, "done", self.last_note, op)
        except Exception as original:
            critical = self.operation_manager.cleanup_exception(
                op, original, lambda: self.abort(op, "internal error during select", d.head), "selection",
                completed_cleanup=lambda: self._cleanup_unhanded_assist(op))
            if critical is not None:
                raise critical from original
            raise
        # Every terminal path above goes through the operation handle or `_fail`'s typed abort
        # decision. There is deliberately no second cleanup `finally`: the manager balances the
        # printer operation and lease exactly once.

    def busy_resources(self) -> Dict[str, Dict[str, str]]:
        """What a configuration edit may not touch, and why, as `{"heads": {...}, "units": {...}}`.

        Two things make a resource busy, and both outlive the command that created them:

          * a RESERVATION the coordinator still holds. An operation that failed and left a unit
            unconfirmed keeps its reservations on purpose (`recovery.abort`), so "no command is
            running" is not the same as "nothing is held".
          * an UNRESOLVED STOP. It is in-flight work (R47): openACE is still waiting for the status
            sample that would confirm the unit stopped, and re-wiring or unmapping underneath that
            wait would change where the answer applies.

        The binding turns units into the heads they feed and hands the result to the Editor guards.
        """
        heads = {}  # type: Dict[str, str]
        units = {}  # type: Dict[str, str]
        for key in sorted(self.operation_manager.reservation_keys()):
            op_id = self.operation_manager.holder(key)
            why = "is in use by a filament change in progress"   # the operation id stays out of user text (owner rule 7)
            if key.startswith("head:"):
                heads.setdefault(key[len("head:"):], why)
            elif key.startswith("unit:"):
                unit_id = key[len("unit:"):].split(":slot:")[0]
                units.setdefault(unit_id, why)
        for obligation in self.operation_manager.recovery_obligations():
            for unit_id in obligation.unresolved_units:
                units[unit_id] = ("has a stop that openACE could not confirm (try again once it is "
                                  "connected)")
        return {"heads": heads, "units": units}

    def _mount_evidence(self, head: str) -> str:
        """The adapter's own words for what the mount evidence is, when it has any to give.

        Optional on the Printer protocol: an adapter that does not implement it still gets a refusal,
        just a less specific one.
        """
        describe = getattr(self.printer, "mount_evidence", None)
        if describe is None:
            return "the printer target reports head %s not mounted (it gives no further evidence)" % head
        return str(describe(head))

    def _corroborate_persisted(self, head: str, caps, requested: Optional[Destination] = None) -> HeadLoad:
        """A record remembered across a restart, read against the live inlet sensor (the same rule
        OPENACE_RECOVER applies, operator 2026-09-20: a restart must not turn into a refusal). A
        persisted load with the inlet present is a verified load; a persisted empty with the inlet
        clear is a verified empty. Anything contradicted by the sensor stays as it is.

        `requested` is the source a selection is about to load (None for an unload): an incoming
        filament cut short in the tube is in the way of any OTHER source of this head."""
        load = self.loaded.get(head)
        if load.state == "empty" and caps.toolhead_sensor and self._presence(head, caps) is True:
            # AUD-05 A12: filament at a head recorded empty. The sensor is trusted: a head with one
            # route holds that route's filament (RB-28 P0); at a hub head which slot is unknown, so the
            # record goes sourceless and the change identifies it (P1) before anything feeds.
            single = self._single_route(head)
            if single is None or not self._settle_from_route(head, single):
                self.loaded.mark_unknown(head, interrupted=True)
            return self.loaded.get(head)
        if load.moving and caps.toolhead_sensor and load.destination is not None:
            # The record names the only source that can be in the head; the sensor says whether it is.
            # Present: that filament is there but was never proven loaded to the nozzle (the change was
            # cut short), so the caller pulls it back and loads again -- the saved record stays
            # in-transit until that finishes. Clear: the head is empty.
            present = self._presence(head, caps)
            if present is True:
                self._in_transit_recycle = head
                return HeadLoad.loaded(load.destination, load.identity or FilamentIdentity(),
                                       Evidence.TOOLHEAD_SENSOR)
            if present is False:
                # A clear sensor speaks for the head only, never for the tube behind it. A change cut
                # short leaves its filament there, whichever way it was moving (live 2026-11-27: Green,
                # outgoing, sat above the sensor, was recorded empty, and Teal was fed into it; live
                # 2026-11-29: Stop pressed while A2 fed Head 2, the next print fed A1 into A2 past the
                # hub and A2 was dropped from the record). Never lose track of filament in a shared path:
                #   * selecting that same INCOMING source simply feeds it on;
                #   * while its slot can still move it (`_strand_hold` "grips"), the caller brings it to
                #     the sensor and unloads it clear of the hub first (an unload, a hand-fed tool, any
                #     other source of this head);
                #   * its unit disconnected: refused before motion until it is back;
                #   * nothing can move it any more ("lost"): the first press warns (and records that it
                #     did); the next press, the sensor still clear, is the person's word that it is out.
                held = load.destination
                if held.is_direct or (load.evidence == Evidence.IN_TRANSIT and requested == held):
                    load = HeadLoad.empty(Evidence.TOOLHEAD_SENSOR)
                    self.loaded.set(head, load)
                    return load
                hold = self._strand_hold(held)
                if hold == "grips":
                    self._in_transit_recycle = head
                    self._in_transit_reseat = head
                    # Why it is in transit (a failed load or an interrupted change), for the reseat's words.
                    self._in_transit_cause = (head, getattr(load, "cause", None))
                    return HeadLoad.loaded(held, load.identity or FilamentIdentity(), Evidence.TOOLHEAD_SENSOR)
                if hold == "lost":
                    # RB-28 P3: a strand short of the head that no slot grips any more. The head is
                    # empty (its sensor reads clear); the strand's slot, if the route still exists,
                    # keeps an unknown-position record. The incoming filament is fed forward with its
                    # measured contact check: arrival means the path is clear; contact is reported
                    # with where it stopped. Nobody is asked to pull anything by hand.
                    # No parked record for it: nothing grips it, so nothing could move it to look for
                    # it, and a spool put back in that slot starts at rest. The probe below finds the
                    # strand if it is in the way.
                    if self.topology.has_destination(held):
                        self.loaded.clear_parked(held)
                    load = HeadLoad.empty(Evidence.TOOLHEAD_SENSOR)
                    self.loaded.set(head, load)
                    # The marker is saved: every incoming load on this head is probed forward first
                    # until filament reaches the head's sensor (review: never the edge feed's re-pushes
                    # against a loose strand at the hub, on any press, across a restart).
                    if self.loaded.set_strand(held) is False:
                        logging.warning("openace: the loose-strand marker for %s could not be saved", head)
                        self._say_console(
                            "openace: head %s may have a loose strand from %s in its tube, but that could "
                            "not be saved; after a restart its next load will not be probed first. Check "
                            "the printer's storage (save_variables)" % (head, held))
                    return load
                self._in_transit_blocked = (head, self._stranded_path_text(head, held, hold))
                return self.loaded.get(head)
            return load
        if load.evidence != Evidence.PERSISTED or not caps.toolhead_sensor:
            return load
        present = self._presence(head, caps)
        slot_ok = (load.destination is not None and load.destination.unit in self.units
                   and not slot_presence_refusal(load.destination.unit, load.destination.slot,
                                                 self.units[load.destination.unit].snapshot().slots))
        if load.state == "loaded" and present is True and slot_ok:
            load = HeadLoad.loaded(load.destination, load.identity, Evidence.TOOLHEAD_SENSOR,
                                   load.run_mm, load.start_back_mm)      # RB-25C: where its load started
            self.loaded.set(head, load)
        elif load.state == "empty" and present is False:
            load = HeadLoad.empty(Evidence.TOOLHEAD_SENSOR)
            self.loaded.set(head, load)
        return load

    def _strand_hold(self, held: Destination) -> str:
        """Whether an ACE slot can still move a strand it fed: "grips" (connected, and the slot does
        not read empty: an unknown reading is no refusal, the reseat feed is the evidence),
        "disconnected", or "lost" (the slot reads empty, the unit is gone, or the slot no longer feeds
        that head). The one predicate selection, unload and recovery share."""
        unit = self.units.get(held.unit)
        if unit is None or not self.topology.has_destination(held):
            return "lost"
        snap = unit.snapshot()
        if not snap.connected:
            return "disconnected"
        if held.slot >= len(snap.slots) or snap.slots[held.slot].present is False:
            return "lost"
        return "grips"

    def _in_print(self) -> bool:
        return self.job is not None or (self.config.job_active is not None and bool(self.config.job_active()))

    def _stranded_path_text(self, head: str, held: Destination, hold: str) -> str:
        """The plain words for a strand openACE cannot bring back now (ids; the binding relabels them).
        No command names: the next press is the way on (owner: no recovery ceremony)."""
        where = "%s:%d's filament may still be in head %s's path from an interrupted change" % (
            held.unit, held.slot, head)
        return "%s, and %s is disconnected; reconnect it, then %s" % (
            where, held.unit, job_retry_words(self))

    def _preflight(self, d: Destination, caps, needs_change, unloading, load_temp, purge_mm3):
        """Ask the printer adapter for everything this change will need, before it starts (R34), and
        check every load number (R-preflight) while refusing is still free."""
        problems = []
        if needs_change:
            presence_error = self._load_presence_refusal(d)
            if presence_error:
                problems.append(presence_error)
        preflight = getattr(self.printer, "preflight", None)
        if preflight is not None:
            actions = ["change_tool"]
            if needs_change:
                actions += ["park", "purge", "wipe"]
            problems += list(preflight(tuple(actions)))
        if needs_change and caps.toolhead_sensor:
            # Only a sensor-guided ACE load captures (D6). Direct heads and sensorless heads keep
            # their existing rules: nothing here applies to them.
            problems += self._preflight_capture(d.head, caps, load_temp, purge_mm3)
        return problems

    def resume_destination_problems(self, d: Destination, check_thermal: bool = True) -> List[str]:
        """Fresh, non-moving proof that the required tool may be handed back to a print.

        A selection/replay outcome does not replace current evidence. In particular, a heat replay
        can succeed while the head is empty, and a sensor or stop can change after selection.
        check_thermal=False separates source/mount/stop/assist proof from the
        repeatable thermal prerequisite.
        """
        if d.head not in self.topology.heads:
            return ["head %s is not configured" % d.head]
        problems = []
        if self.operation_manager.blocks_submission():
            problems.append("an operation or printer-motion hold is still in progress")
        load = self.loaded.get(d.head)
        if not load.verified or load.destination != d:
            problems.append("%s is not the verified load in head %s" % (d, d.head))
        if load.identity is None or not load.identity.material:
            problems.append("material is not set for head %s" % d.head)
        caps = self.printer.capabilities().heads[d.head]
        present = self._presence(d.head, caps)
        if caps.toolhead_sensor and present is None:
            problems.append(self._unreadable_text(d.head))
        elif (caps.toolhead_sensor and present is not True) or (caps.sensor_reports_presence and present is False):
            problems.append("head %s's inlet reports %r; its required load is not established; check the filament and inlet sensor" % (d.head, present))
        snap = self.printer.snapshot()
        if snap.active_head != d.head or not snap.mounted.get(d.head, False):
            problems.append("head %s is not verified mounted and selected (active=%r, mounted=%r)" % (
                d.head, snap.active_head, snap.mounted.get(d.head)))
        if check_thermal:
            current, target = snap.temps.get(d.head, (None, None))
            readable = all(isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)
                           for v in (current, target))
            if not readable or target <= 0 or abs(current - target) > self.config.ready_band_c:
                problems.append("head %s is not ready at its requested temperature (current=%r, target=%r)" % (
                    d.head, current, target))
            ready = getattr(self.printer, "verify_print_ready", None)
            if ready is None:
                problems.append("head %s's extrusion readiness cannot be verified on this target" % d.head)
            else:
                ok, reason = ready(d.head)
                if not ok:
                    problems.append(reason)
        if not d.is_direct:
            if self._unit_stop_refusal(d.unit):
                # Resume's own recovery confirms the stop; the person only has to press it again.
                problems.append("unit %s has a stop that is not confirmed yet; %s" % (d.unit, retry_words(self)))
            presence = "" if self._on_tail(d) else self._load_presence_refusal(d)
            if presence:
                problems.append(presence)
            if self._buffer_required(d) and not self._on_tail(d):
                owner = self.buffer_owners.get(d.head)
                if (owner is None or owner.state != ASSIST_ENABLED or owner.destination != d
                        or owner.direction != "feed"
                        or owner.session != self.units[d.unit].snapshot().session):
                    problems.append("the feed assist for %s did not start; %s" % (d, retry_words(self)))
        return problems

    def _manual_identity_problems(self, head: str) -> List[str]:
        """Print admission requires a declared material; handling outside a job does not."""
        identity = self.identities.get(head)
        problems = []
        if identity is None or not identity.material:
            problems.append("material is not set for head %s; use OPENACE_SET_FILAMENT" % head)
        if identity is None or not isinstance(identity.nozzle_temp, (int, float)) \
                or not math.isfinite(identity.nozzle_temp) or identity.nozzle_temp <= 0:
            problems.append("no load temperature for head %s; set TEMP with OPENACE_SET_FILAMENT" % head)
        return problems

    def preflight_destination(self, d: Destination, load_temp) -> List[str]:
        """Everything a selection of `d` would need, checked WITHOUT moving (job submission, 2026-09-22):
        the same action-specific checks `select_destination` makes at entry. `load_temp` is the
        temperature the load would use (identity or expectation), 0 when none is known."""
        problems = []  # type: List[str]
        if d.head not in self.topology.heads:
            return ["head %s is not configured" % d.head]
        if self.operation_manager.blocks_submission():
            problems.append("an operation is in progress; wait for it to finish")
        if self.operation_manager.unit_pending(d.unit):
            problems.append("unit %s has not confirmed that it stopped; %s" % (d.unit, retry_words(self)))
        load = self.loaded.get(d.head)
        conflict = self._source_conflict(d, load)
        if conflict:
            # Nothing past here means anything while the head's source is in dispute -- and the unload
            # recipe below would otherwise be built for a hand-fed load it cannot unload (Codex).
            problems.append(conflict)
            return problems
        already = load.state == "loaded" and load.destination == d
        unloading = load.state == "loaded" and load.destination is not None and load.destination != d
        if d.is_direct:
            caps = self.printer.capabilities().heads[d.head]
            head = self.topology.heads[d.head]
            problems += self._manual_identity_problems(d.head)
            if head.toolhead_sensor and not caps.toolhead_sensor:
                problems.append("head %s: its presence sensor %r is not a usable object on the printer"
                                % (d.head, head.toolhead_sensor))
            elif caps.toolhead_sensor:
                present = self.printer.read_presence(d.head)
                if present is not True:
                    problems.append("head %s: inlet sensor reads %s; load filament before printing"
                                    % (d.head, present))
            else:
                problems.append(self._no_sensor_text(d.head, caps))
            problems += self.printer.preflight(("change_tool",))
            return problems
        caps = self.printer.capabilities().heads[d.head]
        head = self.topology.heads[d.head]
        if head.toolhead_sensor and not caps.toolhead_sensor:
            problems.append("head %s: its presence sensor %r is not a usable object on the printer"
                            % (d.head, head.toolhead_sensor))
        # The slot the change would use, and the slot the head is recorded loaded from, must both be
        # positively present: an already-loaded selection pulls nothing, but its record must still be true.
        for role, source in (("source", d), ("loaded-from", load.destination if load.state == "loaded" else None)):
            if source is None or source.is_direct or (role == "loaded-from" and source == d):
                continue
            why = self._load_presence_refusal(source)
            if why:
                problems.append("%s %s: %s" % (role, source, why))
        problems += self._preflight(d, caps, needs_change=not already, unloading=unloading,
                                    load_temp=load_temp, purge_mm3=0.0)
        if unloading:
            # The same recipe the swap builds (live 2026-09-27: without the hub flag this demanded a
            # configured per-slot path_clear_mm that a hub head never has, and refused a print whose
            # swaps work -- the swap itself unloads with the head's learned clearance).
            # Derived from the REQUESTED destination, exactly as the selection derives it (Codex).
            adaptive_sources = self._adaptive_sources(d)
            if adaptive_sources and load.destination not in adaptive_sources:
                problems.append("departing %s: previous source is unavailable for adaptive clearance"
                                % load.destination)
            _recipe, errors = self._unload_recipe(load.destination, load, adaptive=bool(adaptive_sources))
            problems += ["departing %s: %s" % (load.destination, e) for e in errors]
        # `_preflight` checks presence only for a change; an already-loaded selection was covered above.
        seen = set()
        return [p for p in problems if not (p in seen or seen.add(p))]

    def _load_presence_refusal(self, d):
        snap = self.units[d.unit].snapshot()
        if not snap.connected:
            return "unit %s is not connected" % d.unit
        return slot_presence_refusal(d.unit, d.slot, snap.slots)

    @staticmethod
    def _whole(value) -> bool:
        return isinstance(value, int) and not isinstance(value, bool)

    def _preflight_capture(self, head: str, caps, load_temp, purge_mm3):
        """The capture numbers and the capture gate, checked by name (R-D6, R-preflight).

        `capture_mm` is operator-measured and there is no default that could be right, so an unset
        value is a refusal naming the option, never a guess. The step is bounded 1..10 (a whole
        millimetre count both motors are commanded together).
        """
        problems = []
        if not isinstance(load_temp, (int, float)) or not math.isfinite(load_temp) or load_temp <= 0:
            # The extruder half-steps run below nothing: a load with no temperature to capture at is
            # refused here rather than waiting on a heater set to zero.
            problems.append("no load temperature for head %s (%r): set the filament identity "
                            "(OPENACE_SET_FILAMENT) or a slicer temperature before loading" % (head, load_temp))
        option = "[openace_head %s] capture_mm" % head
        if not self._whole(caps.capture_mm) or caps.capture_mm <= 0:
            problems.append("%s is not set (%r): measure the inlet switch to gear nip distance and set "
                            "capture_mm for head %s in [openace_head %s]"
                            % (option, caps.capture_mm, head, head))
        if not self._whole(caps.capture_step_mm) or not 1 <= caps.capture_step_mm <= 10:
            problems.append("[openace_head %s] capture_step_mm must be a whole number of millimetres in "
                            "1..10, not %r" % (head, caps.capture_step_mm))
        if not isinstance(purge_mm3, (int, float)) or isinstance(purge_mm3, bool) \
                or not math.isfinite(purge_mm3) or purge_mm3 < 0:
            problems.append("purge volume %r for head %s is not a finite, non-negative number of mm^3"
                            % (purge_mm3, head))
        if getattr(self.printer, "extrude", None) is None:
            problems.append("the %s printer adapter has no extrude, so it cannot capture filament on "
                            "head %s (capture_mm is set); loads on this head need an adapter that "
                            "implements it" % (type(self.printer).__name__, head))
        preflight_load = getattr(self.printer, "preflight_load", None)
        if preflight_load is not None:
            problems += [str(p) for p in preflight_load(head, load_temp, purge_mm3,
                                                        capture_mm=caps.capture_mm)]
        return problems

    def _quiet_sensor(self, head: str, op: str) -> str:
        """Quiet the destination head's runout sensor for the filament manipulation that follows
        (R-runout). "" when quiet, else why the operation must fail before any feed.

        Recorded BEFORE the adapter is asked, so a partial setup (disabled, but the delayed pause could
        not be cancelled) is restored on the same path as a complete one: every exit of the operation
        runs `_restore_quieted`, through `abort()` and the success path of `_change_filament`.
        """
        return self.operation_manager.ensure(op).quiet_sensor(head)

    def _printer_operation_horizon(self):
        horizon = self.config.feed_timeout_s + self.config.heat_timeout_s
        if getattr(self, "_selection_adaptive_sources", None):
            horizon += 2 * self.config.adaptive_timeout_s + self.config.action_timeout_s
        return horizon

    def _begin_printer_operation(self, op=None):
        """Tell the adapter an operation has started, so its operation-scoped sampling runs (R34)."""
        horizon = self._printer_operation_horizon()
        if op is None:
            begin = getattr(self.printer, "begin_operation", None)
            if begin is not None:
                begin(horizon)
        else:
            self.operation_manager.begin_printer(op, horizon)

    def _end_printer_operation(self, op=None):
        if op is None:
            end = getattr(self.printer, "end_operation", None)
            if end is not None:
                end()
        else:
            self.operation_manager.end_printer(op)

    # ----- phases -----
    def _confirm_direct(self, d: Destination, ident: Optional[FilamentIdentity], op: str) -> Outcome:
        caps = self.printer.capabilities().heads[d.head]
        load = self.loaded.get(d.head)
        # A sensor proves filament is present, never where it came from. Recording a different source's
        # filament as hand-fed is how the state model used to go quietly wrong (Codex, 2026-09-24).
        conflict = self._source_conflict(d, load)
        if conflict:
            return self._fail("preflight", conflict, op, d.head)
        if caps.toolhead_sensor:
            present = self.printer.snapshot().sensors.get(d.head)
            if present is not True:
                return self._fail("feed", "no filament on direct head %s (sensor %s)" % (d.head, present), op, d.head)
            if (load.state == "unknown" and load.destination is None
                    and len([x for x in self.topology.destinations() if x.head == d.head]) > 1):
                # Presence never says WHICH filament: sourceless filament at a head with other routes
                # is not recorded as hand-fed. RB-28 P1 identifies it; until then it is reported.
                return self._fail("preflight", self._unloaded_filament_text(d.head), op, d.head)
            self.loaded.set(d.head, HeadLoad.loaded(d, ident or FilamentIdentity(), Evidence.TOOLHEAD_SENSOR))
            return Outcome(True, "done", "", op)
        return self._fail("feed", self._no_sensor_text(d.head, caps), op, d.head)

    @staticmethod
    def _no_sensor_text(head, caps):
        """RB-28 (Q3): every head has a filament sensor. One that cannot report presence right now
        (a motion sensor, or a configured switch that is not on the printer) refuses by name."""
        name = getattr(caps, "sensor_name", "") or ""
        return ("head %s's filament sensor%s cannot report whether filament is there; check it, "
                "then try again" % (head, " (%s)" % name if name else ""))

    def _begin_load_verification(self, unit, d, op):
        """Open a correlated regulated-assist counter window, without changing load decisions."""
        context = {"unit": unit, "destination": d, "op": op, "window": None,
                   "ready": False, "reason": "", "session": unit.snapshot().session,
                   "device": self._unit_identity(unit), "owner_id": None}
        if self.config.load_verify_fraction == 0:
            context["reason"] = "disabled"
            return context
        caps = unit.capabilities().counter_sampling
        if not caps.assist_bursts:
            context["reason"] = "unsupported"
            return context
        owner = self.buffer_owners.get(d.head)
        if (owner is None or owner.destination != d or owner.state != "enabled"
                or owner.session != context["session"] or owner.direction != "feed"):
            context["reason"] = "regulated assist owner is unavailable or changed"
            return context
        context["owner_id"] = owner.owner_id
        window = "%s:load-verify:1" % op
        context["window"] = window
        answered = []
        def ready(ok, reason):
            context["ready"] = bool(ok)
            context["reason"] = str(reason or "")
            answered.append(True)
        reply = unit.begin_assist_window(d.slot, owner.owner_id + ":start", window, "feed",
                                         caps.min_interval_s, ready)
        if not reply.ok:
            context["window"] = None
            context["reason"] = "sampling start refused: " + (reply.reason or "unknown reason")
            return context
        deadline = self.clock.now() + min(5.0, self.config.action_timeout_s)
        while not answered and self.clock.now() < deadline:
            self.config.pump()
        if not answered or not context["ready"]:
            unit.cancel_assist_window(window, context["reason"] or "baseline was not accepted")
            context["window"] = None
            context["reason"] = context["reason"] or "baseline was not accepted before finish_load"
        return context

    def _finish_load_verification(self, context, action, attempt=1):
        unit, d = context["unit"], context["destination"]
        target = finish_load_report(action)
        sampler = None
        unavailable = context["reason"]
        window = context.get("window")
        if window is not None:
            completed = []
            required = (self.config.load_verify_fraction * target.extruded_mm
                        if target is not None and target.extruded_mm is not None else 0.0)
            caps = unit.capabilities().counter_sampling
            reply = unit.finish_assist_window(window, min(.5, caps.max_interval_s), required,
                                              completed.append)
            if not reply.ok:
                unavailable = reply.reason or "assist counter window could not close"
                unit.cancel_assist_window(window, unavailable)
            else:
                deadline = self.clock.now() + min(5.0, self.config.action_timeout_s)
                while not completed and self.clock.now() < deadline:
                    self.config.pump()
                if completed:
                    candidate = completed[0]
                    snap = unit.snapshot()
                    owner = self.buffer_owners.get(d.head)
                    correlated = (candidate.unit == d.unit and candidate.slot == d.slot
                                  and candidate.session == context["session"]
                                  and candidate.device == context["device"]
                                  and candidate.assist_op_id == context["owner_id"] + ":start"
                                  and candidate.direction == "feed" and snap.connected
                                  and snap.session == context["session"]
                                  and self._unit_identity(unit) == context["device"]
                                  and owner is not None and owner.owner_id == context["owner_id"]
                                  and owner.destination == d and owner.state == "enabled")
                    if correlated:
                        sampler = candidate
                    else:
                        unavailable = "assist counter window correlation changed"
                else:
                    unit.cancel_assist_window(window, "assist counter window did not settle")
                    unavailable = "assist counter window did not settle"
        verification = classify_load_verification(
            attempt, self.config.load_attempts, self.config.load_verify_fraction,
            target, sampler, unavailable)
        self.load_verify = verification.status()
        if sampler is not None:
            raw = sampler.status()
            samples = raw.get("samples", [])
            # Logs retain bounded raw evidence; status receives only the compact DTO above.
            raw["samples"] = samples[:64]
            raw["samples_omitted"] = max(0, len(samples) - 64)
            logging.info("openace: load verification samples %s",
                         json.dumps(raw, sort_keys=True, separators=(",", ":")))
        logging.info("openace: load verification %s",
                     json.dumps(self.load_verify, sort_keys=True, separators=(",", ":")))
        return verification

    def _change_filament(self, tool: int, d: Destination, ident: Optional[FilamentIdentity], load: HeadLoad,
                         old: Optional[Destination], load_temp: float, op: str) -> Outcome:
        self.load_verify = None
        unit = self.units[d.unit]
        adaptive_sources = self._selection_adaptive_sources
        if not adaptive_sources and (load.state == "unknown" or (load.state == "empty" and not load.verified_empty) \
                or (load.state == "loaded" and not load.verified)):
            return self._fail("unload", "head %s's contents are not confirmed by its filament sensor yet; %s"
                              % (d.head, retry_words(self)), op, d.head)
        if adaptive_sources and old is None and \
                self._presence(d.head, self.printer.capabilities().heads[d.head]) is not False:
            # Backstop: P1 identified any sourceless filament before this point; nothing feeds into a
            # head whose contents are still not identified.
            why = self._unattributed_head_refusal(d.head, adaptive_sources)
            self._pause(tool, d, "identify", str(why))
            return self._fail("identify", str(why), op, d.head)
        # From here on filament may move. The disk says "unknown" for this head until the change
        # completes: a crash or shutdown midway cannot resurrect the old
        # load, and recovery does not depend on a successful save during the shutdown itself.
        park = self._park(d.head, op)
        if not park.ok:
            # The adapter's own evidence (D5: "no longer mounted after park: <dock/hall>") is the
            # reason the operator needs, when it gave one.
            why = park.reason
            return self._fail("park", "park did not complete%s" % (": %s" % why if why else ""), op, d.head)
        # After selection and park, before tip shaping, retract and feed (R-runout): the vendor's
        # sensor-enable effects are in place, and a quiet failure is a refusal before any motion.
        quiet_problem = self._quiet_sensor(d.head, op)
        if quiet_problem:
            return self._fail("quiet", quiet_problem, op, d.head)
        lost = self.loaded.strand(d.head)
        if lost is not None and old is None:
            why = self._p3_probe(d, op, lost)
            if why:
                self._pause(tool, d, "path", why)
                return self._fail("path", why, op, d.head)
            start = getattr(self, "_rb25_start", None)
            if start is not None and start[0] == d:
                # The probe moved it (forward and back about what it was fed): it starts from wherever it is
                # now, never from the rest planned before the probe (int-2 review: a 1400 mm route was
                # learned as 1430 from that stale rest).
                kind, out = self._position(d)
                self._rb25_start = (d, kind, out, None, None)
                self._rb25c_sel_back = {d: (self.loaded.parked(d) or {}).get("back_mm")}
        if adaptive_sources:
            self._selection_adaptive_deadline = self.clock.now() + self.config.adaptive_timeout_s
        if self._rb25(d):
            # RB-25 hub-jam rule: another slot of this head that openACE left out toward the hub goes
            # home before anything here moves (a staged slot of an interrupted swap, on RESUME).
            # A pull-back: a stop pressed during it lets it finish, then stops (as the unload's).
            self._stop_window = op
            self._rb25_may_replan = True
            try:
                why = self._clear_path_for(d.head, op, requested=d)
            finally:
                self._rb25_may_replan = False
            held = self._take_deferred_stop(op)
            if why:
                self._rb25_replan = False
                if not self._is_idle_refusal(why):
                    self._pause(tool, d, "unload", why)     # §3.0.1: an idle refusal leaves no pause behind
                return self._fail("unload", why, op, d.head)
            if held is not None:
                # A held stop is obeyed first (rule 4): never a re-plan over it. A slot found at the head
                # stays on the head's record; the next press settles it from there.
                self._rb25_replan = False
                self._pause(tool, d, "stopped", held, stopped=True)
                return self._fail("stopped", held, op, d.head)
            if getattr(self, "_rb25_replan", False):
                return self._fail("replan", "another slot's filament was found at the head", op, d.head)
            start = getattr(self, "_rb25_start", None)
            if start is not None and start[0] == d and start[1] != "rest":
                # The requested slot may have been taken back: it starts from wherever it is now.
                kind, out = self._position(d)
                self._rb25_start = (d, kind, out, None, None)
                self._rb25c_sel_back = {d: (self.loaded.parked(d) or {}).get("back_mm")}
        if old is not None:
            unload_temp = float(load.identity.nozzle_temp) if load.identity and load.identity.nozzle_temp else load_temp
            self._progress("phase", "heat")
            if not self.motion_executor.heater_ready(
                    d.head, unload_temp, op + ":unload_heat", self.config.heat_timeout_s,
                    self.config.ready_band_c).ok:
                return self._fail("unload", "head %s did not reach unload temperature %.0f" % (d.head, unload_temp), op, d.head)
            # Filament moves from here: the disk says so first, naming the outgoing source as the only
            # one that can be in the head until its unload completes.
            if self.loaded.mark_in_transit(d.head, old, load.identity, outgoing=True) is False:
                return self._fail("persist", "could not record the change on disk before moving filament; "
                                  "fix persistence (save_variables) and retry", op, d.head)
            self._progress("phase", "unload")
            self._progress("step", ("unload", "%s:%d" % (old.unit, old.slot)))   # the outgoing slot
            # A filament an interrupted change left in the tube is fed FORWARD to the sensor first. That
            # is before the window: a stop pressed during it is immediate (review 2026-11-29: a held
            # stop must never wait through forward motion).
            why = self._reseat_stranded(d.head, old, load, unload_temp, op)
            # The pull-back begins: a stop that asks to let it finish (`request_stop`) is held from
            # here until this one unload attempt ends, one way or the other.
            self._stop_window = op
            recipe = self._selection_unload_recipe
            if not why and recipe is not None and self._shaped_tip_target(old) is None:
                # UX-07 (owner, 2026-12-07): this unload shapes a tip first. A stop held during the tip
                # lets the tip finish, then stops before the pull-back (the checkpoint after
                # `run_tip_shape`). The step says so from here, so the stop is worded "after the tip".
                self._tip_window = op
                self._progress("step", ("tip_shape", None))
            why = why or self._unload_and_withdraw(recipe, op)
            self._tip_window = None
            if isinstance(why, StoppedAtTip):
                # The stop taken at the tip (or before it, during the tip heat). Not a failure: no
                # retry, no settle, no fault wording. The outgoing filament stays in the head on its
                # in-transit record; Resume pulls it back (without shaping it again) and finishes.
                self._take_deferred_stop(op)
                self._pause(tool, d, "stopped", str(why), stopped=True)
                return self._fail("stopped", str(why), op, d.head)
            retry_reasons = []
            while why and self._unload_retryable(why, old.unit) and len(retry_reasons) < self.config.unload_retries \
                    and not self._aborting(op) and not self._closed(op) \
                    and not self.stop_deferred() and not self._unload_stalled() \
                    and (self._unload_needs_reseat(old) or self._selection_unload_recipe.get("adaptive")):
                # (a held stop waits for ONE pull-back, never for a retry: a retry re-seats the filament
                # forward and can run for minutes; review 2026-11-29)
                # (a non-adaptive clearance stall has no measured progress to resume from: pause instead)
                # Operator (2026-09-20): a stuck unload is re-seated (filament advanced back into the
                # head) and tried again, up to unload_retries; only then does openACE pause.
                retry_reasons.append(str(why))
                if self._unload_needs_reseat(old):
                    reseat = self._reseat_for_unload(old, load, unload_temp, op)
                    if reseat:
                        why = why.amended("%s; re-seat failed: %s" % (why, reseat))
                        break
                    why = self._unload_and_withdraw(self._selection_unload_recipe, op, retry=True)
                else:
                    why = self._automatic_unload(self._selection_unload_recipe, op, retry=True,
                                                 clearance_only=True)
            if retry_reasons:
                self.unload_status["retries"] = retry_reasons
            retained = bool(why) and self._is_retained(why)
            if retained and not self._aborting(op) and not self._closed(op):
                # RB-28 P2: the pull-back left filament the slot does not pull back. Purge it; the
                # change carries on with an empty head, or pauses with the alert.
                why, _purged = self._settle_retained(d.head, op, old, unload_temp, why,
                                                     self._selection_unload_recipe,
                                                     purge_recipe=self._selection_unload_recipe)
            elif not why:
                self._record_withdrawal(self._selection_unload_recipe)
            # The unload is over: nothing more can be held for it. Taken once, here, for every way
            # the unload ended (an exception out of it is cleared by `abort`).
            stop_after_unload = self._take_deferred_stop(op)
            if why:
                pause_stage = self._unload_pause_stage(why)
                why = str(why)                     # status and pause carry plain JSON text
                self.unload_status["state"] = "failed"
                self.unload_status["reason"] = why
                if stop_after_unload is not None and not self._aborting(op):
                    # A stop was waiting, but the pull-back failed on its own (no abort was raised):
                    # that is a real fault, and the person must be told so, not "was stopped"
                    # (review 2026-11-29: a stuck inlet was hidden behind stop wording and Resume
                    # repeated the same motion). The print still pauses; the stop is honoured by not
                    # going on.
                    stop_after_unload = None
                    self.operator_stop = False
                # A stop that caused the failure (the insisting second press, or an immediate one) is
                # worded as that stop, never as a fault.
                self._pause(tool, d, pause_stage, why, stopped=stop_after_unload is not None)
                return self._fail("unload", why, op, d.head)
        else:
            stop_after_unload = None
        # I4 (F1): every yielding step below is followed by this check; an abort that ran inside an
        # event callback finished the operation and cleared its own flag.
        if self._closed(op):
            return self._fail("heat", self._closed(op), op, d.head)
        if stop_after_unload is not None:
            # THE decision point of a stop that waited for the pull-back (owner, 2026-11-29: "finish").
            # The old filament is clear of the head and the hub and nothing of the new one has moved:
            # record what a standalone unload records at this point, then stop as an operator stop does.
            self.loaded.set(d.head, HeadLoad.empty(Evidence.TOOLHEAD_SENSOR))
            self._progress("phase_done", "unload")       # it finished; the stop is not its failure
            self._pause(tool, d, "stopped", stop_after_unload, stopped=True)
            return self._fail("stopped", stop_after_unload, op, d.head)
        # The head is empty of the outgoing filament (or was empty): from here the incoming one is the
        # only source that can reach it.
        self.__dict__.setdefault("_tip_shaped", {}).pop(d.head, None)   # new filament: nothing shaped yet
        self._hub_note_start(d)          # RB-26: its start range, from its parked record, before it is cleared
        if self.loaded.mark_in_transit(d.head, d, ident) is False:
            return self._fail("persist", "could not record the change on disk before moving filament; "
                              "fix persistence (save_variables) and retry", op, d.head)
        if self._rb25(d):
            # The head's record names it now; its parked position (if any) was captured at the start.
            self._clear_parked(d)
            self._consume_clean_rest(d)
        attempt = 0
        retries = []
        head_misses = 0
        self._feed_at = {}
        # RB-26 hub stall check: at most once per selection (hub_check.py).
        hub_checked = False
        self._hub_check_begin(d)
        while True:
            attempt += 1
            result = self._load_attempt(tool, d, ident, old, load_temp, op, unit, adaptive_sources, attempt,
                                        alt=self._alternate_feed_position(d, head_misses))
            if isinstance(result, Outcome):
                if retries:
                    self.last_note = (self.last_note + "; " if self.last_note else "") + \
                        "loaded on attempt %d of %d" % (attempt, self.config.load_attempts)
                found = self._hub_found_text() if result.ok else ""
                if found:
                    # Only what was seen: a slot reached the head and was taken home (no claim of cause).
                    self.last_note = found + ("; " + self.last_note if self.last_note else "")
                    result = Outcome(result.ok, result.stage, self.last_note, result.op_id)
                return result
            reason = str(result.reason)
            # Read before the pull-back settles this attempt's feed records.
            hub_stall = None if hub_checked else self._hub_stall(d, result)
            # Owner, 2026-11-29 (B1 into Head 4, a first load with no learned route: the filament was
            # in the head, the tube sat at an angle at the purge position, and every retry stayed
            # there): every failed feed attempt moves on round the alternate feed positions, as the
            # feed-retry rule says. Moving the head costs seconds; judging "at the head" from a
            # learned length left a new route with no lap at all.
            if result.stage in RETRYABLE_LOAD_STAGES:
                head_misses += 1
            if result.stage == "feed":
                # Say where the feed stopped, measured from the unit (live 2026-11-27: five attempts all
                # ~70 mm out, against a broken piece jammed in the hub). Information only: every
                # attempt is still made, because a later try can succeed (owner, 2026-11-27).
                stalled = self._feed_stall_mm()
                if stalled is not None:
                    self._rb25c_last_stall = stalled
                if stalled is not None and "Possible causes:" not in reason:
                    # (a reason that already names every possible cause, with what each record says, stands
                    # alone: never behind the generic text)
                    reason = ("the filament stopped about %d mm from the unit; check that part of the "
                              "path for a broken piece, a kink or a blocked hub. %s" % (round(stalled), reason))
            # Every feeding error (operator, 2026-09-28): pull the filament back and try again, up to
            # load_attempts; only then pause, and RESUME starts the count afresh.
            if (attempt < int(self.config.load_attempts) and result.stage in RETRYABLE_LOAD_STAGES
                    and not self._closed(op) and not self._aborting(op)
                    and not self._unit_stop_refusal(d.unit)):
                logging.info("openace: load of %s attempt %d of %d failed at %s: %s; pulling back to retry",
                             d, attempt, self.config.load_attempts, result.stage, reason)
                retries.append("%s: %s" % (result.stage, reason))
                self.load_retry_status = {"source": str(d), "attempt": attempt + 1,
                                          "of": int(self.config.load_attempts), "retries": list(retries)}
                self._progress("detail", "pull_back")
                met = result.stage == "feed" and self._rb25(d) and self._feed_met_resistance(d)
                why = self._pull_back_for_retry(d, ident, load_temp, op, adaptive_sources, result.stage)
                if not why and met and not self._closed(op) and not self._aborting(op):
                    # RB-25C: a sibling parked by its learned clearance that nothing has passed since may be what
                    # this feed met: stepped back once (within its bound) before the retry.
                    self._rb25c_step_unproven(d, op)
                incoming = (self._incoming_behind_hub(d, hub_stall)
                            if hub_stall is not None and not why and not self._closed(op)
                            and not self._aborting(op) else None)
                if incoming is not None:
                    # RB-26: the stalled filament is back behind its hub; each other slot of the head is
                    # probed, one at a time, before the next attempt (owner, 2026-11-29).
                    hub_checked = True
                    # Its pull-backs are pull-backs: a stop pressed during the check lets the slot being
                    # moved come back first, then stops (owner, 2026-11-29), as `_clear_path_for` does.
                    self._stop_window = op
                    try:
                        outcome, hub_why = self._hub_check(d, op, hub_stall, incoming, ident)
                    finally:
                        held = self._take_deferred_stop(op)
                    self._feed_settled()
                    if held is not None and outcome in ("done", "stopped", "replan"):
                        # A held stop is obeyed first (RB-25 rule 4): never a re-plan over it. A slot found
                        # at the head stays on the head's record; the next press unloads it first.
                        self._rb25_replan = False
                        home = self._feed_home(d, op)
                        if home:
                            held = "%s; %s" % (held, home)
                        self._pause(tool, d, "stopped", held, stopped=True)
                        return self._fail("stopped", held, op, d.head)
                    if outcome == "replan":
                        home = self._feed_home(d, op)
                        if home:
                            self._rb25_replan = False
                            self._pause(tool, d, "feed", home)
                            return self._fail("feed", home, op, d.head)
                        return self._fail("replan", "another slot's filament was found at the head", op, d.head)
                    if outcome == "failed":
                        reason = "%s; %s" % (reason, hub_why)
                        home = self._feed_home(d, op)
                        if home:
                            reason = "%s; %s" % (reason, home)
                        self._pause(tool, d, result.pause or result.stage, reason)
                        return self._fail(result.stage, reason, op, d.head)
                    verdict = self.hub_check_status.get("verdict")
                    if verdict:
                        # Several slots stopped at about the same place short of the head: no more feeding
                        # into the blocked tube (as RB-28 P3 on contact). A pause, never a cancel.
                        reason = "%s; %s" % (verdict, reason)
                        home = self._feed_home(d, op)
                        if home:
                            reason = "%s; %s" % (reason, home)
                        self._pause(tool, d, "path", reason)
                        return self._fail("path", reason, op, d.head)
                if not why and not self._closed(op) and not self._aborting(op):
                    continue
                # Refusal audit 2026-11-28: a pull-back that did not complete used to end every
                # remaining attempt. With the head's sensor reading clear and the unit able to stop,
                # the filament is somewhere in the tube short of the head, and the next attempt feeds
                # it to the sensor from wherever it is: that is still a retry worth making.
                caps = self.printer.capabilities().heads[d.head]
                if (why and not self._closed(op) and not self._aborting(op)
                        and caps.toolhead_sensor and self._presence(d.head, caps) is False
                        and not self._unit_stop_refusal(d.unit)):
                    logging.info("openace: the pull-back before retrying %s did not complete (%s); the head "
                                 "reads clear, so the next attempt feeds from where the filament is", d, why)
                    retries[-1] += "; pull-back incomplete: %s" % why
                    self._feed_settled()
                    continue
                reason = "%s; the pull-back before retrying did not complete: %s" % (reason, why or "aborted")
            elif retries:
                reason = "%s (attempt %d of %d)" % (reason, attempt, self.config.load_attempts)
            current = self.loaded.get(d.head)
            if (retries and current.destination == d and current.moving and not self._closed(op)
                    and not self._aborting(op)):
                # rb26-review: this record now stands for a load that used its attempts, not an interrupted
                # change, so the next press words it as that.
                self.loaded.mark_in_transit(d.head, d, ident, cause="failed_load")
            stall = getattr(self, "_rb25c_last_stall", None)
            evidence = (self._resistance_text(d.head, d, "fed about %d mm from its unit toward head %s and met resistance"
                                              % (round(stall), d.head))
                        if result.stage == "feed" and stall is not None and self._rb25(d) else None)
            if evidence:
                # RB-25C §3.0.3: a sibling may be what it met; every candidate named, with what its record says.
                reason = evidence
            seen = self._hub_failure_text(d)
            if seen:
                reason = "%s; %s" % (seen, reason)
            home = self._feed_home(d, op)
            if home:
                reason = "%s; %s" % (reason, home)
            self._settle_failed_load(d, op)    # UX-11: pulled back, sensor clear -> the head is empty
            if result.pause or retries:
                self._pause(tool, d, result.pause or result.stage, reason)
            return self._fail(result.stage, reason, op, d.head)

    def _feed_home(self, d, op, tag="home") -> str:
        """Bring the head back to the purge position if a feed left it at an alternate one. '' or why."""
        if not self._feed_at.get(d.head, 0):
            return ""
        self._progress("detail", "return")
        back = self._action("feed_position", d.head, op,
                            lambda sub: self.printer.feed_position(d.head, 0, sub),
                            sub="%s:feed_position:%s" % (op, tag))
        if not back.ok:
            return "the head could not be returned to the purge position%s" % (
                ": %s" % back.reason if back.reason else "")
        self._feed_at[d.head] = 0
        return ""

    def _alternate_feed_position(self, d, head_misses) -> int:
        """Which of the printer's alternate feed positions the next attempt uses: none (0) until an
        attempt has failed AT THE HEAD, then each in turn. A stall elsewhere in the path is not helped
        by moving the head, so it does not count."""
        if not head_misses:
            return 0
        try:
            count = int(self.printer.feed_positions(d.head) or 0)
        except Exception:
            count = 0
        # One lap, with the tries along the way (owner, 2026-11-27): purge position, then each
        # alternate in turn, then the purge position again -- the head only ever travels forward
        # round its loop, and never goes home and out again between two attempts.
        return head_misses % (count + 1) if count > 0 else 0

    def _missed_at_head(self, result, d) -> bool:
        """The attempt failed where the head's position can matter: capturing the filament in the
        extruder, or a feed that stopped within the last stretch before the head."""
        if result.stage == "capture":
            return True
        if result.stage == "finish_load" and ("inlet sensor reads clear" in str(result.reason)
                                               or "not being pulled through" in str(result.reason)):
            return True                  # it arrived, and was then lost at the head or never gripped
        if result.stage != "feed":
            return False
        stalled = self._feed_stall_mm()
        learned = self._distances(d)[1]
        return bool(stalled is not None and learned and stalled >= 0.85 * float(learned))

    def _feed_rows(self, d=None):
        """The feed and pull-back records of the attempt in hand: only rows not already settled by a
        pull-back, and only this source's. Refusal audit 2026-11-28 (missing limit): the list was
        never reset, so an attempt that failed before feeding, or one that followed a full unload,
        was "pulled back" by the previous attempt's 1.4 m, on a filament already home."""
        rows = (getattr(self, "adaptive_status", None) or {}).get("attempts", [])
        mark = getattr(self, "_feed_mark", None)
        if mark is not None and mark[0] is rows:
            rows = rows[mark[1]:]            # everything before the mark has been dealt with
        if d is None:
            return list(rows)
        return [row for row in rows if row.get("source") in (None, str(d))]

    def _feed_settled(self) -> None:
        """What has been fed so far has been dealt with (pulled back or unloaded): later sums start
        after it. Tied to the list itself, so a fresh feed record is never hidden by an old mark."""
        rows = (getattr(self, "adaptive_status", None) or {}).get("attempts")
        self._feed_mark = (rows, len(rows)) if isinstance(rows, list) else None

    def _fed_mm(self) -> float:
        """Everything the last attempt's feed pushed forward, by the unit's own count (RB-34 #60: the smaller)."""
        return row_sums(self._feed_rows())[0]

    def _fed_hi_mm(self) -> float:
        """RB-34 (#60): `_fed_mm` by the larger count."""
        return row_sums(self._feed_rows())[1]

    def _fed_and_not_returned_mm(self, d, stage) -> float:
        """How much of the last attempt's feed is still out of the unit: what the feed pushed forward,
        less what it pulled back itself, plus the capture's own feed when the attempt got that far. RB-34 (#61): it
        sizes a pull-back, so it is near-side: the forward's smaller count less the reverse's larger."""
        fwd_lo, _fwd_hi, _rev_lo, rev_hi = row_sums(self._feed_rows(d))
        out = fwd_lo - rev_hi
        if stage != "feed":
            try:
                out += float(self.printer.capabilities().heads[d.head].capture_mm or 0)
            except Exception:
                pass
        return max(0.0, out)

    def _feed_stall_mm(self):
        """How far the last feed attempt got from the unit before it stopped, when that was measured."""
        status = getattr(self, "adaptive_status", None) or {}
        total, seen = 0.0, False
        for row in status.get("attempts", []):
            for key in ("fast_leg", "probe", "nudge"):
                part = row.get(key)
                travel = part.get("travel_mm") if isinstance(part, dict) else None
                if isinstance(travel, (int, float)) and math.isfinite(travel):
                    total += max(0.0, float(travel))
                    seen = True
        return total if seen else None

    def _progress(self, event, value) -> None:
        hook = getattr(self.config, "progress", None)
        if hook is not None:
            try:
                hook(event, value)
            except Exception:
                logging.exception("openace: progress report failed")

    def _purge_starved(self, verification) -> str:
        if verification.verdict != VERIFY_FAILED:
            return ""
        # The ACE refills its buffer in bursts of roughly 17 mm, so a short extrusion can finish without
        # asking for one: below this length a low reading says nothing about the feed.
        if (verification.extruded_mm or 0.0) < MIN_STARVE_CHECK_MM:
            return ""
        required = verification.required_mm or 0.0
        measured = verification.ace_lower_bound_mm or 0.0
        if verification.gaps and measured >= 0.5 * required:
            return ""
        return ("the ACE fed at most %.0f mm while the purge needed %.0f mm: the filament is not being "
                "pulled through (slipping, snagged or not gripped)" % (measured, required))

    def _pull_back_for_retry(self, d, ident, load_temp, op, adaptive_sources, stage="feed") -> str:
        """Take a failed load's filament back to its park so the next attempt starts clean. A feed that
        never reached the head was already pulled back by the feed itself."""
        caps = self.printer.capabilities().heads[d.head]
        if d.head in self.buffer_owners and not self._stop_buffer(d.head):
            return "feed assist could not be confirmed off"
        if caps.toolhead_sensor and self._presence(d.head, caps) is False:
            # A clear head sensor does not mean the filament is back at the unit (live 2026-11-27: an
            # attempt that reached the head and then lost the sensor was retried from where it stood,
            # 1.5 m out, and pushed against the head). Whatever this attempt fed and did not take back
            # itself is taken back now.
            out = self._fed_and_not_returned_mm(d, stage)
            if not self._feed_rows(d):
                self._rb27_after_pull_back(d, None, None)
                return ""                # nothing on record for this attempt: nothing to bring back
            # RB-34 (#62): the forward (plus the capture past the sensor) and the reverse as (lo, hi) pairs
            cap = 0.0
            if stage != "feed":
                try:
                    cap = float(self.printer.capabilities().heads[d.head].capture_mm or 0)
                except Exception:
                    cap = 0.0
            forward = (self._fed_mm() + cap, self._fed_hi_mm() + cap)
            # What is left after the attempt's own pull-back is the share that pull-back leaves on
            # purpose (see PULL_BACK_FRACTION): only a real remainder is worth another move. On an RB-25
            # route that share is what `_rest_command_mm` left uncommanded, by the reverse reading: taking
            # it as a remainder pulled the slot back past rest once per retry wherever the ACE under-read (RB-34:
            # the encoder and motor counts can disagree in either direction: RB-34, reverse 0.92 to 1.3
            # measured on A4 2026-12-08; the credited count is the smaller)
            # reverse travel (RB-26: a third attempt found its slot out of the unit).
            fed = self._fed_mm()
            # The feed's own pull-back was commanded on its net forward (where the tip got), not on the sum
            # of its moves, which counts a re-push's second run over the same stretch twice.
            # RB-34 (#62): a pull-back is sized near-side (how far the tip got by the near walk)
            net = tip_reach_near(self._feed_rows(d)) or fed
            intended = (net - self._rest_command_mm(net) + PULL_BACK_TOLERANCE_MM if self._rb25(d)
                        else 2 * (1 - PULL_BACK_FRACTION) * fed)
            if out < max(MIN_PULL_BACK_MM, intended):
                self._rb27_after_pull_back(d, forward, self._own_reverse_pair(d))
                return ""
            _serial, why = self._load_pull_back(d, op + ":retry_return", 0, out, self._adaptive_freeze(d))
            if not why:
                # RB-27: measured both ways, so the next attempt's start is known as a range.
                self._rb27_after_pull_back(d, forward, self._own_reverse_pair(d))
                self._feed_settled()
            else:
                self._rb27_after_pull_back(d, None, None)
            return str(why) if why else ""
        current = HeadLoad.loaded(d, ident or FilamentIdentity(), Evidence.TOOLHEAD_SENSOR)
        rb25 = self._rb25(d)
        recipe, problems = self._unload_recipe(d, current, adaptive=bool(adaptive_sources) or rb25)
        if problems:
            return "; ".join(problems)
        if rb25:
            # RB-25: never a 0 mm pull-back. The slot's head distance, else this attempt's measured
            # forward (short of all of it), else the normal rollback.
            _hub, head = self._distances(d)
            fed = self._fed_mm()
            arrival = getattr(self, "_rb27_arrival", None)
            if head is None and arrival is not None and arrival[0] == d and arrival[1] >= 1:
                # RB-27: this attempt reached the sensor after a measured feed from a known start: that
                # is its route (the lower side of its range), so the pull-back goes home by it.
                head = int(arrival[1])
                recipe.update(to_rest=True, rb25={"plan": "rest", "hub_mm": None, "head_mm": head,
                                                  "purpose": "retry"})
            if head is not None:
                mm = self._to_rest_mm(head)
            elif fed >= 1:
                mm = int(math.floor(fed * PULL_BACK_FRACTION)) if fed >= PULL_BACK_FULL_BELOW_MM else int(math.ceil(fed))
            else:
                mm = int(self.config.retract_mm)
            recipe.update(path_clear_mm=max(1, mm), clearance_known=True, stepped=True)
        recipe["clearance_known"] = recipe["path_clear_mm"] > 0
        temp = float(ident.nozzle_temp) if ident and ident.nozzle_temp else load_temp
        if temp:
            self._progress("step", ("heat", None))     # the wait says so, not "Pulling back" (UX-11)
        if temp and not self.motion_executor.heater_ready(
                d.head, temp, op + ":retry_heat", self.config.heat_timeout_s, self.config.ready_band_c).ok:
            return "head %s did not reach %.0f for the pull-back" % (d.head, temp)
        # The purge leaves the head at its wipe position, and the unload insists on the park position
        # (live 2026-11-27: "unload head is no longer parked ... 195 mm from the park target").
        home = self._feed_home(d, op, "retry")
        if home:
            return home
        park = self._park(d.head, op, sub=op + ":retry_park")
        if not park.ok:
            return "the head could not be parked for the pull-back%s" % (": %s" % park.reason if park.reason else "")
        why = self._automatic_unload(recipe, op)
        if not why:
            arrival = getattr(self, "_rb27_arrival", None)
            attempt = getattr(self, "_rb25_attempt", None)
            _hub, head_mm = self._distances(d) if self._rb25(d) else (None, None)
            # RB-34: the clearance withdrawal by its smaller and larger counts
            withdrawn = float(recipe.get("clearance_observed_mm", 0.0) or 0.0)
            withdrawn_hi = max(withdrawn, float(recipe.get("clearance_high_mm") or withdrawn))
            if head_mm is not None:
                # rb26-review F1: the tip was AT the head's sensor, a known distance from rest: the next
                # start is anchored there, not at start + travel (which carried an approximate start's
                # width, and the capture-miss's extra travel, into every later attempt). RB-34 (#102): the
                # anchor's low end by `head_mm`, its high end by `head_hi_mm`.
                caps_mm = float(self.printer.capabilities().heads[d.head].capture_mm or 0) \
                    if stage != "feed" else 0.0
                before = float(recipe.get("reverse_before_mm", 0.0) or 0.0)
                self._rb27_after_pull_back(d, 0.0, (withdrawn, withdrawn_hi),
                                           anchor=(float(head_mm) + caps_mm - before,
                                                   float(self._head_hi(d)) + caps_mm - before))
            elif arrival is not None and attempt is not None and arrival[0] == d and attempt[0] == d:
                # RB-27: from the sensor (forward exact), less the capture and tip shaping (the extruder,
                # counted as commanded), less the measured clearance withdrawal (a reverse reading).
                caps_mm = float(self.printer.capabilities().heads[d.head].capture_mm or 0) \
                    if stage != "feed" else 0.0
                before = float(recipe.get("reverse_before_mm", 0.0) or 0.0)
                forward = ((arrival[1] - attempt[1]) + caps_mm - before,
                           max(arrival[1] - attempt[1], arrival[2] - attempt[2]) + caps_mm - before)
                self._rb27_after_pull_back(d, forward, (withdrawn, withdrawn_hi))
            else:
                self._rb27_after_pull_back(d, None, None)
            self._feed_settled()
        return str(why) if why else ""

    def _own_reverse_mm(self, d) -> float:
        """What this attempt's own feed pulled back (its measured reverse readings; RB-34 #63: the smaller)."""
        return row_sums(self._feed_rows(d))[2]

    def _own_reverse_hi_mm(self, d) -> float:
        """RB-34 (#63): `_own_reverse_mm` by the larger count."""
        return row_sums(self._feed_rows(d))[3]

    def _own_reverse_pair(self, d):
        """RB-34: (smaller, larger) of what this attempt's own feed pulled back."""
        _fl, _fh, lo, hi = row_sums(self._feed_rows(d))
        return lo, hi

    def _load_attempt(self, tool, d, ident, old, load_temp, op, unit, adaptive_sources, attempt, alt=0):
        """One load of `d` into its (empty) head: feed, capture, purge, commit. Returns the successful
        Outcome, or a `_LoadFailure` for the caller to retry or report."""
        if load_temp:
            r = self.printer.set_temp(d.head, load_temp, op + ":heat")
            if not r.ok:
                return _LoadFailure("heat", "set_temp rejected: %s" % r.reason)
        self._ux11_pulled_home = None          # only this attempt's own pull-back counts
        self._progress("attempt", (attempt, int(self.config.load_attempts)))
        self._progress("phase", "feed")
        self._start_load_record(d, attempt)
        presence_error = self._load_presence_refusal(d)
        if presence_error:
            return _LoadFailure("feed", presence_error)
        caps = self.printer.capabilities().heads[d.head]
        self.operation_manager.handle(op).track_slot(d.unit, d.slot)
        if caps.toolhead_sensor:
            # An earlier attempt did not get the filament into the head: feed from another head
            # position this time, then come back before the purge (owner, 2026-11-27).
            if alt != self._feed_at.get(d.head, 0):
                self._progress("detail", "reposition")
                there = self._action("feed_position", d.head, op,
                                     lambda sub: self.printer.feed_position(d.head, alt, sub),
                                     sub="%s:feed_position:%d" % (op, attempt))
                if not there.ok:
                    return _LoadFailure("park", "the head could not be moved to feed position %d%s"
                                        % (alt, ": %s" % there.reason if there.reason else ""), pause="park")
                self._feed_at[d.head] = alt
                self._progress("step", ("feed", None))      # moved: the feed itself again (UX-11)
            failed = self._arrive_and_capture(unit, d, old, caps, load_temp, op, adaptive_sources)
            # A feed that never reached the head is pulled back by the unit alone, so the head stays
            # where it is for the next attempt. Anything else (captured, or filament in the head)
            # needs the purge position.
            if failed is None or failed.stage != "feed":
                why = self._feed_home(d, op, "%d:return" % attempt)
                if why:
                    return _LoadFailure("park", why, pause="park")
            if failed is not None:
                return failed
            evidence = Evidence.BOTH
        else:
            return _LoadFailure("feed", self._no_sensor_text(d.head, caps))
        return self._purge_and_commit(tool, d, ident, load_temp, op, unit, attempt, evidence)

    def _arrive_and_capture(self, unit, d, old, caps, load_temp, op, adaptive_sources):
        """Feed `d` to the head's sensor and capture it in the extruder. None, or the `_LoadFailure`."""
        if True:
            if adaptive_sources:
                why = self._adaptive_arrive(d, old, self._selection_unload_recipe, adaptive_sources, op)
                if why:
                    self.adaptive_status["failure_classes"] = sorted(classes_of(why))
                    stop = is_pair_stop(why)
                    why = str(why)                 # status and pause carry plain JSON text
                    self.adaptive_status["state"] = "failed"
                    self.adaptive_status["reason"] = why
                    if stop:
                        # RB-25C rev 10: a stop of the swap pair is not retried (another try would step the
                        # occupant again on the same evidence); idle it is a refusal, in a print a pause.
                        return _LoadFailure("pair", why, pause="feed" if self._in_print() else None)
                    return _LoadFailure("feed", why, pause="feed")
            elif self._buffer_required(d) and getattr(self.config, "adaptive_probe_mode", "assist") == "assist" \
                    and measures_travel(unit):
                # Operator (2026-09-20): a plain load is the ACE's auto-advance too -- slices with the
                # encoder read between them, never 50 mm chunks -- bounded like a swap probe.
                # No retries inside the feed itself: a stall is pulled back and reported, and the ONE
                # retry loop (`load_attempts`, which also moves the head to an alternate feed position)
                # decides what happens next. Live 2026-11-27: the older `load_retries` loop in here fed
                # the same 1.4 m again from the same spot, several minutes per round, before that loop
                # ever heard of the failure.
                why = self._assist_load(d, op, retries=0)
                if why:
                    why = str(why)
                    return _LoadFailure("feed", why, pause="feed")
            else:
                if measures_travel(unit):
                    # This attempt's feed and pull-back rows, as the assisted load keeps them (RB-27:
                    # the retry knows where it starts).
                    self.adaptive_status = {"state": "loading", "attempts": [], "source": str(d),
                                            "learned": None}
                result = self._edge_feed( d, op)
                result_hi = _travel_high(result)
                if measures_travel(unit):
                    self.adaptive_status["attempts"].append(
                        {"source": str(d), "probe": {"travel_mm": float(result.travel_mm or 0.0),
                                                     "high_mm": result_hi,     # RB-34 (#64)
                                                     "arrived": bool(result.ok),
                                                     # met resistance (RB-26 reads it): no progress
                                                     "contact": bool(not result.ok and (
                                                         getattr(result, "contact", False)
                                                         or FC.NO_PROGRESS in (result.classes or ())))}})
                if not result.ok:
                    travel = float(result.travel_mm or 0.0)
                    if measures_travel(unit) and shortfall(result.classes) and travel >= MIN_PULL_BACK_MM:
                        # Hub-jam rule / RB-21 (review round 4): a feed that stopped short is pulled back,
                        # clear of the hub, before anything else moves (the assisted load always did; this
                        # plain measured feed left it pressed in the hub).
                        _serial, back = self._load_pull_back(d, op, 0, travel, self._adaptive_freeze(d))
                        if back:
                            return _LoadFailure("feed", "%s; %s" % (result.reason, back))
                    return _LoadFailure("feed", result.reason)
                if measures_travel(unit):
                    self._note_head_arrival(d, result.travel_mm, result_hi)
            # I6: from arrival on, an inlet edge away from present is history the commit must see,
            # even when the level returns before the commit's own fresh read (N1).
            self._watch_inlet(d.head)
            self._progress("phase", "capture")
            failed = self._capture(unit, d, caps, load_temp, op)
            if failed is not None:
                return failed
            if self._closed(op):        # the final extruder half's completion ran a callback abort
                return _LoadFailure("capture", self._closed(op))
        return None

    def _purge_and_commit(self, tool, d, ident, load_temp, op, unit, attempt, evidence):
        """The second half of a load attempt, at the purge position: purge, verify, commit."""
        caps = self.printer.capabilities().heads[d.head]
        if self._closed(op):
            return _LoadFailure("feed", self._closed(op))
        self._progress("phase", "purge")
        if load_temp and not self.motion_executor.heater_ready(
                d.head, load_temp, op + ":load_heat", self.config.heat_timeout_s,
                self.config.ready_band_c).ok:
            return _LoadFailure("heat", "head %s did not reach %.0f before purge" % (d.head, load_temp))
        if self._closed(op):
            return _LoadFailure("heat", self._closed(op))
        ucaps = unit.capabilities()
        assist_on = False
        if self._print_assist(d):
            why = self._start_buffer(d, op)
            if why:
                return _LoadFailure("assist", why)
            if self._closed(op):
                if d.head in self.buffer_owners:
                    self._stop_buffer(d.head)      # started across the abort: switch it off again
                return _LoadFailure("assist", self._closed(op))
        elif ucaps.assist.kind != ASSIST_NONE and (ucaps.assist.bounded or ucaps.stop_survives_disconnect):
            assist_on = unit.assist(d.slot, True, op + ":assist",
                                    purpose=AssistUse.REGULATED_PULL).ok
            if assist_on:
                token = (d.unit, d.slot, op)
                self.operation_manager.set_assist_token(d.unit, d.slot, op)
                self.clock.schedule(self.clock.now() + self.config.assist_max_s, lambda: self._assist_expire(token))
        plan = self._purge_plan
        push = self._push_mm(d.head, caps)
        step_down = plan.t_new if plan.t_new and plan.t_high > plan.t_new else None
        verify_context = self._begin_load_verification(unit, d, op)
        try:
            finish_load = self._action(
                "finish_load", d.head, op,
                lambda sub: self.printer.finish_load(
                    d.head, plan.mm3, sub, push_mm=push, step_down_c=step_down,
                    prime_mm3=self.config.purge_minimum_mm3,
                    on_step=lambda key: self._progress("step", (key, None))))
        except Exception:
            if verify_context.get("window") is not None:
                unit.cancel_assist_window(verify_context["window"], "finish_load raised")
            raise
        verification = self._finish_load_verification(verify_context, finish_load, attempt)
        self._purge_done(d.head, plan, finish_load)         # RB-35 §2: what this finish_load purged, once
        if assist_on:
            # The assist-off stop runs even when the operation closed meanwhile: it ends motion.
            expired = self.operation_manager.pop_assist_token(d.unit, d.slot) is None
            if not expired and not self._confirmed_stop(unit, d.slot, op + ":assist_off", assist=True):
                return _LoadFailure("finish_load", "could not confirm feed assist stopped on %s" % d)
            assist_failure = self.operation_manager.assist_failure(op)
            if assist_failure:
                return _LoadFailure("finish_load", assist_failure)
        if self._closed(op):
            # I4 (F1): an abort during the purge or its verification window wins over the purge's
            # own completion; the abort's interrupted-unknown record stands, nothing is committed.
            return _LoadFailure("finish_load", self._closed(op))
        if not finish_load.ok:
            return _LoadFailure("finish_load", "finish_load failed")
        # Track 1 I6 (N1): a verified commit needs CURRENT head evidence. The arrival edge is history;
        # the inlet is read again now, after the purge and its final barrier.
        lost = self._inlet_continuity_lost(d, caps)
        if lost:
            # The filament reached the head and is gone again: the in-transit record already names it,
            # and the retry (or the next selection) reads the sensor afresh.
            return _LoadFailure("finish_load", lost)
        if self._closed(op):            # immediately before the registry commit
            return _LoadFailure("finish_load", self._closed(op))
        # The unit measured less refill than the purge needed: the extruder was not being fed (live
        # 2026-11-26: a "completed" print on an empty plate). That is a failed feed like any other --
        # pull back and try again -- unless the measurement itself has holes and still shows most of
        # the purge, in which case the under-count is the likelier explanation.
        starved = self._purge_starved(verification)
        if starved:
            return _LoadFailure("finish_load", starved, pause="feed")
        # The printer target's own word on the feed path (a tangle/tension switch, where it has one).
        path_check = getattr(self.printer, "feed_path_problem", None)
        snag = path_check(d.head) if path_check is not None else ""
        if snag:
            return _LoadFailure("finish_load", snag, pause="tangle")
        run_mm, start_back_mm = self._rb25c_run(d) if self._rb25(d) else (None, None)
        self.loaded.commit_load(d.head, HeadLoad.loaded(d, ident or FilamentIdentity(), evidence,
                                                        run_mm, start_back_mm))
        step = (getattr(finish_load, "data", None) or {}).get("step_down")
        if isinstance(step, dict) and step.get("done") is False:
            # PURGE-02: pushed and purged, so the load stands; only the cool-down prime did not finish (RB-35: said
            # once, in the purge's own console line)
            logging.warning("openace: head %s is loaded and purged, but cooling to %.0f C for the last prime did "
                            "not finish (%s)", d.head, float(step.get("target") or 0.0),
                            step.get("reason") or "no reason given")
        self.loaded.clear_strand(d.head)          # RB-28 P3: filament reached the sensor; the tube is clear
        if self._rb25(d):
            self._distances_save_success(d)
        # ACE 2 feed assist feeds WITHOUT BOUND when nothing holds the filament (live incident,
        # 2026-09-19). Outside an active print nothing pulls, so the persistent assist owner is
        # switched off right after the load; a print (re)selecting the head turns it back on.
        active = self.config.print_active
        if d.head in self.buffer_owners and active is not None and not active():
            if not self._stop_buffer(d.head):
                self.last_note = (self.last_note + "; " if self.last_note else "") + \
                    "the feed assist could not be confirmed off after the load; %s" % retry_words(self)
        note = self.operation_manager.restore_quieted(op)
        if note:
            self.last_note = (self.last_note + "; " + note) if self.last_note else note
        if self._closed(op):            # the assist-off above yields: an abort there undid the commit
            return _LoadFailure("finish_load", self._closed(op))
        return Outcome(True, "done", "", op)

    def _unload_retryable(self, why, unit_id=None):
        """Track 1 (I3): the decision reads the typed failure classes (`UnloadFailure`), never the
        reason text; an untyped reason is not retryable. Nothing retries over an unresolved stop on the
        source unit, whatever the class says."""
        if not getattr(why, "retryable", False):
            return False
        return not (unit_id is not None and self._unit_stop_refusal(unit_id))

    def _unload_needs_reseat(self, old):
        """A retry re-seats only when the filament never cleared the inlet (stuck in the reverse-to-
        clear phase). A stall later, in the hub-clearance retract, simply retries that retract from
        where the filament is; feeding it 1.2 m back to the head would be pointless."""
        return self.unload_status.get("state") != "clearance"

    def _pause(self, tool, d, stage, reason, stopped=False):
        """openACE pauses itself after a swap failure that exhausted its retries: further selections
        are refused until the operator runs RESUME (which retries first) or clears the pause."""
        # The purge provenance (which tool's filament was in the head) is dropped by the abort that
        # follows; keep it so RESUME's redo purges the slicer's volume, not a default
        # (live 2026-09-20: "purge unknown: no provenance" on the redone swap).
        head = getattr(d, "head", None)            # a pre-check failure may have no destination yet
        operator_stop = getattr(self, "operator_stop", False) or bool(stopped)
        if operator_stop:
            # The person stopped this change. Whatever it was doing when it ended is not a fault to
            # describe (hardware, 2026-11-28: the screen read "could not unload the filament from A2"
            # for five seconds after a Stop).
            stage = "stopped"
            reason = ("Paused during a filament change. Press Resume to finish the change and continue the print."
                      if operator_stop == "pause"
                      else "The filament change was stopped. Press Resume to continue the print.")
        captured = getattr(self, "_selection_from_tool", None)
        current = getattr(self, "job_key", None)
        from_tool = (captured[1] if captured and captured[0] == head and captured[2] == current
                     else self._head_tool.get(head))
        # Keyed on the CURRENT routing revision: inside a selection that is the selection's own; for
        # a pre-check failure before any selection of a new job it is the new job's (sync_job set it),
        # never a stale key from the previous selection.
        self.paused = {"tool": tool, "destination": str(d), "stage": stage, "reason": reason,
                       "head": head, "from_tool": from_tool, "job": getattr(self, "job_key", None)}
        # The cause, when it is simply that a unit's link is down: the screen then says so instead of
        # describing how the swap failed (owner on hardware, 2026-11-28: an ACE unplugged mid-swap was
        # reported as "could not unload ... check that its spool can turn").
        # Only a unit this swap uses counts: the one being fed from, and any that feeds this head (the
        # outgoing filament's). Another unit that happens to be off is not why this swap stopped
        # (review of 8ae1469: it would have held Resume back until an unrelated unit was plugged in).
        lost = []
        for uid, unit in sorted(self.units.items()):
            try:
                snap = unit.snapshot()
                involved = uid == getattr(d, "unit", None) or any(
                    self.topology.head_for_slot(uid, i) == head for i in range(len(snap.slots)))
                if involved and not snap.connected:
                    lost.append(uid)
            except Exception:
                pass
        if lost:
            self.paused["unit_lost"] = lost[0]
        callback = getattr(self.config, "assist_fault", None)  # binding: pause the print if one runs
        if callback is not None:
            try:
                callback("openACE paused after a failed %s: %s" % (stage, reason), lost[0] if lost else None)
            except Exception:
                pass

    def _supersede_pause(self, what):
        """A new command replaces the record of an earlier failed change. The filament provenance
        the record carried (which tool's filament is in the head) is kept, as `resume` keeps it."""
        paused = getattr(self, "paused", None)
        if not paused:
            return
        logging.info("openace: %s supersedes the earlier pause (T%s, %s: %s)",
                     what, paused.get("tool"), paused.get("stage"), paused.get("reason"))
        self.resume()

    def resume(self):
        """Clear the paused state; returns the tool to retry (or None)."""
        paused = getattr(self, "paused", None)
        self.paused = None
        if not paused:
            return None
        if paused.get("job") is not None and paused.get("job") != getattr(self, "job_key", None):
            return None                 # the job that paused is gone: nothing to retry, nothing to restore
        if paused.get("from_tool") is not None and paused.get("head"):
            self._head_tool.setdefault(paused["head"], paused["from_tool"])
        return paused["tool"]

    def _reseat_stranded(self, head, old, load, temp, op):
        """An interrupted change left `old` in the tube with the head sensor clear: bring it back to the
        sensor so the unload that follows starts from a known position."""
        if getattr(self, "_in_transit_reseat", None) != head:
            return ""
        self._in_transit_reseat = None
        self.unload_status = {"state": "reseat", "source": str(old)}
        found = self._found_in_tube_for(head) if self._rb25(old) else None
        if found is not None and found[3] == old:
            # RB-25C §3.0.2 step 3: the slot found in the shared tube is the occupant of a swap pair; the
            # stranded slot comes in as its incoming slot (contacts retreat it first, then the occupant).
            why = self._reseat_through_pair(head, old, found, op)
            if is_pair_stop(why):
                return UnloadFailure({FC.INSPECT}, str(why))     # its own evidence text (§3.0.3, rev 8)
        else:
            why = self._reseat_for_unload(old, load, temp, op)
            if not why and self._rb25(old):
                # §3.0.2 sensor outcome: it reached the head's sensor through the shared tube, which is passage
                # past every merge: a sibling parked unproven is behind it.
                self._rb25c_prove_siblings(old)
        if not why:
            return ""
        logging.info("openace: bringing %s back to head %s's sensor failed: %s", old, head, why)
        # What was seen, in plain words (labels only; the raw reason goes to the log). rb26-review.
        far = tip_walk(self._feed_rows(old))[0]
        met = self._feed_met_resistance(old)
        if far is not None and far >= 1:
            seen = "it %s about %d mm on" % ("met resistance" if met else "stopped", round(far))
        else:
            seen = "it did not move toward the head"
        resume = job_retry_words(self)
        cause = getattr(self, "_in_transit_cause", None)
        self._in_transit_cause = None
        moved = ("fed about %d mm toward head %s and met resistance" % (round(far), head) if met and far
                 else "fed about %d mm toward head %s and stopped" % (round(far), head) if far
                 else "did not move toward head %s" % head)
        evidence = self._resistance_text(head, old, moved) if self._rb25(old) else None
        if evidence:
            # RB-25C §3.0.3: another slot may be what it met; every candidate is named (hardware 2026-12-07:
            # "Check A4's spool and tube" while A1 sat in the shared tube).
            return UnloadFailure({FC.INSPECT}, evidence)
        if cause is not None and cause[0] == head and cause[1] == "failed_load":
            return UnloadFailure({FC.INSPECT}, (
                "%s did not reach head %s on the last load and still cannot be brought to head %s's sensor "
                "(%s). Nothing else on head %s moves until %s's tube is clear. Check %s's spool and tube, "
                "then %s" % (self._label(old), head, head, seen, head, self._label(old), self._label(old),
                             resume)))
        return UnloadFailure({FC.INSPECT}, (
            "filament from %s was left in the tube by an interrupted change and could not be brought back to "
            "head %s (%s). Check %s's spool and tube, then %s"
            % (self._label(old), head, seen, self._label(old), resume)))

    def _reseat_for_unload(self, old, load, temp, op):
        """A stuck unload (operator, 2026-09-20): only confirm the filament trips the head sensor again
        (auto-advance to the inlet if it had cleared), no capture, no extrusion; then retract again."""
        caps = self.printer.capabilities().heads[old.head]
        if self._presence(old.head, caps) is False:
            if measures_travel(self.units[old.unit]):
                why = self._assist_load(old, op, retries=0)
            else:
                fed = self._edge_feed(old, op + ":reseat")
                why = "" if fed.ok else (fed.reason or "feed to the head sensor failed")
            if why:
                return why
        if self._presence(old.head, caps) is not True:
            return "%s inlet does not read present before the unload retry" % old.head
        return ""

    def _fast_leg(self, d, op, serial, frozen):
        """Operator (2026-09-20): over a route this source has already run in this session, feed the
        first fast_load_fraction of that distance as ONE bounded plain feed at fast_load_speed, then
        hand over to the auto-advance for the last leg to the sensor. Returns (travel_mm, arrived,
        contact, reason); (0, False, False, '') when no reference exists."""
        speed = int(getattr(self.config, "fast_load_speed", 0) or 0)
        references = getattr(self, "_adaptive_forward_references", {})
        record = references.get(d)
        key = self._adaptive_reference_key(d, frozen)
        reference = record[1] if record and record[0] == key else 0.0
        if self._rb25(d):
            # RB-25 (review N3): the fast leg covers a share of what is LEFT to travel from where this
            # slot starts (a hub-parked slot is ~1 m out), never of a whole route measured from rest.
            start = getattr(self, "_rb25_start", None)
            if start is not None and start[0] == d and start[1] not in ("rest", "exact", "staged"):
                return 0.0, False, False, ""
            arrival = self._arrival_length(d)
            reference = float(arrival) if arrival else max(0.0, reference - self._start_out(d))
            # Review round 3 (B2): a rest openACE's own withdrawal made may be short of rest by up to that
            # withdrawal's reading error, which shortens what is left; and the leg always stops at least
            # FAST_LEG_MARGIN_MM before the expected sensor point.
            info = start[4] if start is not None and start[0] == d and len(start) > 4 and start[1] == "rest" else None
            if info:
                reference -= (1.0 - self._fraction()) * float(info[0])
            if reference < FAST_LEG_MIN_REMAINING_MM:
                return 0.0, False, False, ""
        if speed <= 0 or reference < 300:
            return 0.0, False, False, ""
        cap = int(self.units[d.unit].capabilities().max_feed_mm or 0) or 1500
        fast_mm = int(min(cap, math.floor(reference * float(self.config.fast_load_fraction))))
        if self._rb25(d):
            fast_mm = int(min(fast_mm, math.floor(reference - FAST_LEG_MARGIN_MM)))
        if fast_mm < 100:
            return 0.0, False, False, ""
        sub = "%s:adaptive:%s:fast" % (op, serial)
        why = self._closed(op)
        if why:
            return 0.0, False, False, why
        self.operation_manager.handle(op).track_slot(d.unit, d.slot)
        feed = self._edge_feed( d, sub, total_override=fast_mm, tail_override=0,
                         timeout_override=max(30.0, fast_mm / max(1, speed) + 15.0), command_limit=1,
                         chunk_mm=fast_mm, speed=speed,
                         operation=self.operation_manager.handle(op))
        travel = float(feed.travel_mm or 0.0)
        classes = feed.classes
        self.adaptive_status.setdefault("attempts", []).append(
            {"source": str(d), "fast_leg": {"mm": fast_mm, "speed": speed, "travel_mm": travel,
                                            "high_mm": _travel_high(feed),          # RB-34 (#66)
                                            "arrived": feed.ok, "contact": feed.contact, "reason": str(feed.reason),
                                            "classes": sorted(classes), "command_count": len(feed.attempts)}})
        if feed.ok:
            return travel, True, False, ""
        # Live 2026-09-20: a 1202 mm fast leg read 1186 (16 mm short, one command allowed), the
        # "catch-up budget" wording was taken for contact, and the whole approach was retreated five
        # times over. Real travel is never contact: the auto-advance simply finishes the route. Only
        # a leg that barely moved (slip or a jam right at the start) counts as contact -- the MEASURED
        # travel decides that, not the spent command limit (track 1: typed classes, never the text).
        # Physical under-advance, explicitly (review F10): the unit's own NO_PROGRESS verdict on the
        # command (observed < min(5 mm, 10 % of it)) AND under 10 mm in all. BUDGET_EXHAUSTED alone
        # says only that this leg's one command is spent: its measured progress is credited and the
        # auto-advance carries on within the load's shared budget.
        under_advanced = feed.contact or (FC.NO_PROGRESS in classes and travel < 10.0)
        if shortfall(classes) and under_advanced:
            return travel, False, True, ""
        if shortfall(classes):
            return travel, False, False, ""          # the fast leg is done; the auto-advance finishes
        return travel, False, False, feed.reason

    def _overfeed_retract(self, d, op, serial, fed, frozen, command_limit=None):
        """Auto-advance ran past the expected arrival distance: pull back what was fed before stopping,
        so a loose tube or dead sensor cannot pile filament out of the path.

        Returns what happened, so a caller about to move ANOTHER source through the same hub can tell
        whether this one is really out of the way (Codex, 2026-09-26): `withdrawn_mm` measured back,
        `remaining_mm` still out, `command_count` issued, and `reason` when a command failed or showed
        no travel."""
        summary = {"reason": "", "withdrawn_mm": 0.0, "withdrawn_hi_mm": 0.0, "remaining_mm": float(max(fed, 0)),
                   "command_count": 0}
        if not getattr(self.config, "adaptive_auto_retract", True):
            summary["reason"] = TypedFailure({FC.INSPECT}, "automatic retract is disabled")
            return summary
        if fed <= 0:
            summary["remaining_mm"] = 0.0
            return summary
        cap = int(self.units[d.unit].capabilities().max_feed_mm or 0) or 1500
        if self._rb25(d):
            # Never past where it started: the reverse reading may count short, so a long pull-back
            # asks for `rest_withdraw_fraction` of the measured forward (review: an overfeed's
            # pull-backs left a slot ~100 mm past rest).
            fed = float(self._rest_command_mm(fed))
        remaining = float(math.ceil(fed))
        # Live 2026-09-20: 2749 mm fed, one 1542 mm command came back; the rest must come back too.
        for n in range(8):
            if remaining <= 0:
                break
            left = None if command_limit is None else int(command_limit) - summary["command_count"]
            if left is not None and left <= 0:
                summary["reason"] = TypedFailure({FC.BUDGET_EXHAUSTED},
                                                 "attempt budget exhausted while pulling the filament back")
                break
            kwargs = {} if left is None else {"command_limit": left}
            back = self._adaptive_backoff(d, op, "%s.%d" % (serial, n), int(min(cap, remaining)), frozen=frozen,
                                          rollback=True, require_clear=False, **kwargs)
            summary["command_count"] += int(back.get("command_count", 1) or 1)
            self.adaptive_status["attempts"].append({"source": str(d), "overfeed_retract": back})
            actual = back.get("actual_mm")
            if back.get("reason") or not isinstance(actual, (int, float)) or not math.isfinite(actual) or actual <= 0:
                summary["reason"] = back.get("reason") or TypedFailure(
                    {FC.NO_PROGRESS if isinstance(actual, (int, float)) and math.isfinite(actual) else FC.INSPECT},
                    "no measured reverse travel")
                break
            remaining -= float(actual)       # RB-34 (#67): progress by the smaller count
            summary["withdrawn_mm"] += float(actual)
            high = back.get("high_mm")
            summary["withdrawn_hi_mm"] += max(float(actual), float(high)) if isinstance(high, (int, float)) \
                and math.isfinite(high) else float(actual)
        summary["remaining_mm"] = max(0.0, remaining)
        summary["classes"] = sorted(classes_of(summary["reason"]))
        return summary

    def _assist_load(self, d, op, retries=None):
        """Feed a single known source to its head's inlet with the ACE's auto-advance."""
        frozen = self._adaptive_freeze(d)
        forward, serial = 0.0, 0
        forward_hi = 0.0          # RB-34 (#68): the larger count of `forward` (arrival far ends)
        learned = self._arrival_length(d) if self._rb25(d) else None
        if self._rb25(d) and not learned and self._longest_other_route(d):
            learned = max(float(self._longest_other_route(d)),
                          float(self.config.adaptive_arrival_cap_mm) - self.config.adaptive_arrival_margin_mm)
        expected = (float(learned) + self.config.adaptive_arrival_margin_mm) if learned else self.config.adaptive_arrival_cap_mm
        deadline = self.clock.now() + self.config.adaptive_timeout_s
        self.adaptive_status = {"state": "loading", "attempts": [], "source": str(d), "learned": None}
        # Review F7: ONE command budget, `adaptive_attempts` hardware commands, shared by the fast leg,
        # every probe and its catch-ups and the nudge; each is charged the commands it actually issued.
        # The pull-back a contact needs keeps LOAD_PULL_BACK_RESERVE of it: forward motion may not
        # spend that (00 §6, the minimal form; the full cleanup envelope is track 3).
        def forward_left():
            return int(self.config.adaptive_attempts) - serial - LOAD_PULL_BACK_RESERVE
        travel, arrived, contact, why = (self._fast_leg(d, op, 0, frozen) if forward_left() >= 1
                                         else (0.0, False, False, ""))
        row = (self.adaptive_status["attempts"][-1] if self.adaptive_status["attempts"] else {}).get("fast_leg")
        serial += int((row or {}).get("command_count", 0) or 0)
        if why:
            return why
        forward += travel
        forward_hi += max(travel, float((row or {}).get("high_mm") or travel))
        self._rb25c_fed_now(d)
        if arrived:
            self.adaptive_status["state"] = "arrived"
            self._note_head_arrival(d, forward, forward_hi)
            return ""
        if contact:
            serial, why = self._load_pull_back(d, op, serial, forward, frozen)
            if why:
                return why
            return ("%s met resistance after %.0f mm on the fast leg before reaching the %s inlet; "
                    "filament pulled back; inspect the path, then %s" % (self._label(d), forward, d.head,
                                                                         job_retry_words(self)))
        while forward_left() >= 1:
            if self._closed(op):
                return self._closed(op)
            if self._aborting(op):
                return "load aborted: " + self._aborting(op)
            if self.clock.now() >= deadline:
                return "load time budget exhausted; inspect the filament path"
            limit = forward_left()
            serial += 1
            obs = self._adaptive_probe(d, op, serial, time_s=min(self.config.adaptive_probe_s, deadline - self.clock.now()),
                                       frozen=frozen, command_limit=limit,
                                       require_park=False)   # the park action verified it moments ago
            serial += max(1, int(obs.get("command_count", 1) or 1)) - 1
            self.adaptive_status["attempts"].append({"source": str(d), "probe": dict(obs)})
            if obs["reason"]:
                return obs["reason"]
            if self._closed(op):       # I4: a callback abort finished the operation while the probe ran
                return self._closed(op)
            travel = obs.get("travel_mm")
            if travel is None or not math.isfinite(travel) or travel < 0:
                return "load probe has no reliable measured forward travel"
            forward += travel
            high = obs.get("high_mm")
            forward_hi += max(travel, float(high)) if isinstance(high, (int, float)) and math.isfinite(high) \
                else travel
            self._rb25c_fed_now(d)
            if obs["arrived"]:
                self.adaptive_status["state"] = "arrived"
                self._note_head_arrival(d, forward, forward_hi)
                return ""
            if (obs.get("contact") and float(travel) < 10.0 and not self.adaptive_status.get("nudged")
                    and forward_left() >= 2):
                # room for the two nudge commands AND the pull-back a contact then needs (Codex)
                # Live 2026-09-27: yellow sat a few mm short of h2's inlet after an unload, and five
                # auto-advance probes moved it 0 mm -- the assist feeds only while something downstream
                # pulls, and nothing was. A plain feed does not depend on that: one short one, stopped by
                # the inlet edge and bounded, before this counts as a stall.
                self.adaptive_status["nudged"] = True
                # Two 50 mm commands (edge_feed's chunk; the established per-command bound), so the
                # whole ~88 mm an unload can leave is covered (Codex, 2026-09-27).
                nudge = self._edge_feed( d, "%s:adaptive:%d:nudge" % (op, serial + 1),
                                  total_override=ASSIST_NUDGE_MM, tail_override=0, timeout_override=30.0,
                                  command_limit=2, operation=self.operation_manager.handle(op))
                serial += max(1, len(getattr(nudge, "attempts", None) or []) or 1)
                nudge_hi = _travel_high(nudge)
                self.adaptive_status["attempts"].append(
                    {"source": str(d), "nudge": {"travel_mm": float(nudge.travel_mm or 0.0), "high_mm": nudge_hi,
                                                 "arrived": nudge.ok, "reason": str(nudge.reason),
                                                 "classes": sorted(nudge.classes)}})
                if nudge.ok:
                    self.adaptive_status["state"] = "arrived"
                    self._note_head_arrival(d, forward + float(nudge.travel_mm or 0.0), forward_hi + nudge_hi)
                    return ""
                reason = nudge.reason or ""
                # Track 1 (I3): typed. Only a measured shortfall (stalled, its two commands spent, or
                # its envelope fed) is the path's resistance; anything else ends the load.
                physical = getattr(nudge, "contact", False) or shortfall(nudge.classes)
                if not physical:
                    # A session change, bad telemetry or an unconfirmed stop is not resistance: say what
                    # it was, and move nothing further (Codex, 2026-09-27).
                    return "the nudge toward the %s inlet failed: %s" % (d.head, reason or "unknown")
                forward += float(nudge.travel_mm or 0.0)
                forward_hi += nudge_hi
                self._rb25c_fed_now(d)
                if float(nudge.travel_mm or 0.0) >= 10.0:
                    continue                     # it moves after all: the auto-advance carries on
            if obs.get("contact"):
                short = self.adaptive_status.setdefault("short_retries", 0)
                if short < SHORT_REPUSH_TRIES and forward > SHORT_REPUSH_MM and forward_left() >= 2:
                    self.adaptive_status["short_retries"] = short + 1
                    self._progress("detail", "repush")
                    serial += 1
                    back = self._overfeed_retract(d, op, serial, SHORT_REPUSH_MM, frozen, command_limit=1) or {}
                    serial += max(1, int(back.get("command_count", 1) or 1)) - 1
                    withdrawn = float(back.get("withdrawn_mm", 0.0) or 0.0)
                    forward = max(0.0, forward - withdrawn)
                    # RB-34: the far end less the smaller count (`withdrawn_mm` is the credited smaller count);
                    # the near end less the larger
                    withdrawn_hi = max(withdrawn, float(back.get("withdrawn_hi_mm") or withdrawn))
                    forward = max(0.0, forward + withdrawn - withdrawn_hi)
                    forward_hi = max(forward, forward_hi - withdrawn)
                    if withdrawn > 0:
                        self._progress("step", ("feed", None))   # backed off: feeding again (UX-11)
                        continue                 # it came back a little: push again from there
                # Operator (2026-09-20): a stuck load pulls back to where it started and tries again,
                # up to load_retries, before openACE pauses.
                done = self.adaptive_status.setdefault("load_retries", 0)
                serial, why = self._load_pull_back(d, op, serial, forward, frozen)
                if why:
                    return why
                limit = self.config.load_retries if retries is None else retries
                if done < limit:
                    self.adaptive_status["load_retries"] = done + 1
                    forward = forward_hi = 0.0
                    continue
                return ("%s met resistance before reaching the %s inlet on %d attempts; filament pulled back; "
                        "inspect the spool and path, then %s" % (self._label(d), d.head, done + 1,
                                                                 job_retry_words(self)))
            if forward > expected:
                serial, why = self._load_pull_back(d, op, serial, forward, frozen)
                if why:
                    return why
                return ("%s:%d fed %.0f mm without the %s inlet tripping (expected arrival within %.0f mm); "
                        "fed length retracted; %s"
                        % (d.unit, d.slot, forward, d.head, expected, no_arrival_text(
                            d.head, forward, "%s:%d measured by the ACE encoder; expected arrival within %.0f mm"
                            % (d.unit, d.slot, expected))))
        return "load attempt budget exhausted; inspect the filament path"

    def _load_pull_back(self, d, op, serial, forward, frozen):
        """Pull a stalled or overfed load back to where it started, within what is left of the attempt
        budget (at least one command: this is the safe direction), counting every command it sends.
        Returns (serial, reason); a reason means the filament may still be out, and nothing else may
        move (Codex, 2026-09-27)."""
        serial += 1
        left = max(1, int(self.config.adaptive_attempts) - serial + 1)
        if forward >= PULL_BACK_FULL_BELOW_MM and not self._rb25(d):
            forward = float(math.floor(forward * PULL_BACK_FRACTION))   # (RB-25 slots: `_overfeed_retract`)
        back = self._overfeed_retract(d, op, serial, forward, frozen, command_limit=left) or {}
        serial += max(0, int(back.get("command_count", 1) or 1) - 1)
        remaining = float(back.get("remaining_mm", 0.0) or 0.0)
        if remaining <= PULL_BACK_TOLERANCE_MM and float(back.get("withdrawn_mm", 0.0) or 0.0) > 0:
            # Back to within the counters' own resolution: that IS all the way back. Live 2026-11-27,
            # three times in one day: "could not be pulled all the way back (1517 of 1519 mm)" ended a
            # load over 2 mm the ACE cannot even measure (quantized counters; the encoder and motor counts can
            # disagree either way, RB-34: reverse 0.92 to 1.3 measured on A4, 2026-12-08).
            self._note_pulled_home(d)          # UX-11: evidence for the head's record if the load fails
            return serial, ""
        if back.get("reason") or remaining > 0:
            return serial, TypedFailure(
                classes_of(back.get("reason")) | {FC.INSPECT},
                "%s:%d could not be pulled all the way back (%.0f of %.0f mm: %s); inspect the "
                "path before anything else moves"
                % (d.unit, d.slot, float(back.get("withdrawn_mm", 0.0) or 0.0), forward,
                   back.get("reason") or "short"))
        return serial, ""

    @staticmethod
    def capture_steps(capture_mm: int, step_mm: int):
        """Whole-millimetre steps: `capture_mm // step` of `step`, then the remainder as its own final
        step when there is one (R-D6). `Ace2Driver._move()` sends `int(length_mm)`, so both motors are
        commanded the SAME integer, and no step ever encodes 0."""
        steps = [step_mm] * (capture_mm // step_mm)
        if capture_mm % step_mm:
            steps.append(capture_mm % step_mm)
        return steps

    def _capture(self, unit: FilamentUnit, d: Destination, caps, load_temp: float, op: str) -> Optional[Outcome]:
        """Take the filament from the inlet switch into the gear nip with NO simultaneous motion (D6).

        Each step alternates two existing, already-tested primitives: an ACE bounded feed of `d` mm
        (`_motion`, then a confirmed stop), then the extruder alone pushing the same `d` mm
        (`printer.extrude` through `_action`, so it has the barrier and the abort checks every action
        has). The commanded relative displacement between the two motors therefore never exceeds
        `capture_step_mm`. Readiness is re-checked here because
        preflight cannot know the temperature a head will have after park. Returns the failure
        Outcome, or None when every step completed.
        """
        steps = self.capture_steps(caps.capture_mm, caps.capture_step_mm)
        if not self.motion_executor.heater_ready(
                d.head, load_temp, op + ":capture_heat", self.config.heat_timeout_s,
                self.config.ready_band_c).ok:
            return _LoadFailure("capture", "head %s did not reach %.0f before capture step 0" % (d.head, load_temp),
                                pause="capture")
        for i, mm in enumerate(steps):
            which = "capture step %d of %d (%d mm)" % (i, len(steps), mm)
            if self._closed(op):
                return self._fail("capture", self._closed(op), op, d.head)
            if self._aborting(op):
                return self._fail("capture", "aborted before the ACE half of %s: %s" % (which, self._aborting(op)), op, d.head)
            sub = "%s:capture:%d:ace" % (op, i)
            capture = self._capture_feed(unit, d, sub, mm)
            if not capture.ok:
                # Refusal audit 2026-11-28: these returned `_fail`, which closes the operation, so a
                # capture failure never reached the retry loop although `capture` is a retryable
                # stage: no pull-back, no second attempt, no alternate feed position.
                return _LoadFailure("capture", "the ACE half of %s on %s: %s" % (which, d, capture.reason),
                                    pause="capture")
            if self._closed(op):
                return self._fail("capture", self._closed(op), op, d.head)
            if self._aborting(op):
                return self._fail("capture", "aborted before the extruder half of %s: %s" % (which, self._aborting(op)), op, d.head)
            extrude = self._action("extrude", d.head, op,
                                   lambda s, mm=mm: self.printer.extrude(d.head, mm, s),
                                   sub="%s:capture:%d:ext" % (op, i))
            if not extrude.ok:
                why = extrude.reason
                return _LoadFailure("capture", "the extruder half of %s failed on head %s%s"
                                    % (which, d.head, ": %s" % why if why else ""), pause="capture")
        return None

    # ----- primitives -----
    def _edge_feed(self, d, op, on_attempt=None, on_done=None, on_rejected=None,
                   total_override=None, tail_override=None, timeout_override=None,
                   command_limit=None, chunk_mm=None, speed=None, operation=None):
        """Compose the workflow's live facts into the explicit sensor-feed ports."""
        unit = self.units[d.unit]
        operation = operation or self.operation_manager.handle(
            self.operation_manager.owner_for_scope(op) or op)
        plan = EdgeFeedPlan(
            op,
            self.config.feed_to_sensor_mm if total_override is None else total_override,
            self.config.feed_retry_mm if tail_override is None else tail_override,
            int(chunk_mm or 50), int(speed) if speed else None,
            self.config.feed_timeout_s if timeout_override is None else timeout_override,
            self.config.stop_confirm_s,
            command_limit)
        ports = EdgeFeedPorts(
            self.clock.now, lambda: self.units.get(d.unit),
            lambda: self._aborting(op) or self._closed(op),     # I4: before every chunk
            lambda: self._unit_identity(unit), lambda: self.identities.get(identity_key(d)),
            lambda: self.printer.capabilities().heads[d.head].toolhead_sensor,
            lambda: self._presence(d.head, self.printer.capabilities().heads[d.head]),
            lambda: bool(self.stop_pending.get(d.unit)),
            lambda session, sub: self._measured_travel(d.unit, session, sub),
            self._observation_record, lambda: self._label(d))
        self.edge_feed_status = {
            "op_id": op, "destination": str(d), "attempts": []}

        def publish(attempts):
            self.edge_feed_status["attempts"] = [attempt.status() for attempt in attempts]

        result = edge_feed(self.motion_executor, operation, d, unit, plan, ports,
                           on_attempt, on_done, on_rejected, publish)
        self.edge_feed_status.update(**{
            "op_id": op, "destination": str(d),
            "attempts": [attempt.status() for attempt in result.attempts],
            "ok": result.ok, "reason": result.reason, "contact": result.contact,
            "travel_mm": result.travel_mm})
        return result

    def _capture_feed(self, unit, d, sub, mm, operation=None):
        operation = operation or self.operation_manager.handle(
            self.operation_manager.owner_for_scope(sub) or sub)
        plan = CaptureFeedPlan(mm, self.config.capture_step_timeout_s + 1,
                               self.config.capture_step_timeout_s,
                               self.config.stop_confirm_s)
        ports = CaptureFeedPorts(
            self.clock.now, lambda: self._aborting(sub) or self._closed(sub),
            lambda: self._unit_identity(unit),
            lambda: self._unit_stop_refusal(d.unit),
            # RB-34 (F3, #108): capture is decoder-only (the extruder pulls while the ACE feeds; the driver cannot
            # tell a capture feed from any other, so the core asks for the encoder count)
            lambda session, part: self._measured_travel(d.unit, session, part, decoder_only=True),
            lambda: self._label(d))
        return capture_feed(self.motion_executor, operation, unit, d, sub, plan, ports)

    def _slot_text(self, unit_id: str, slot: int) -> str:
        """What a person calls a slot in a log line ("ACE A slot 2"); the id form when unlabelled."""
        label = getattr(self.config, "slot_text", None)
        if label is not None:
            try:
                return str(label(unit_id, slot))
            except Exception:
                pass
        return "%s slot %d" % (unit_id, int(slot) + 1)

    def _arm(self, predicate: Callable[[Event], bool], timeout_s: float, op: str,
             operation_id: Optional[str] = None,
             purpose: str = WaitPurpose.NORMAL) -> Waiter:
        return self.motion_executor.arm(predicate, timeout_s, op, operation_id, purpose)

    def _settle(self, w: Waiter) -> Waiter:
        """Wait for a waiter, yielding to the reactor, and honour an abort request while waiting.

        This is where a tool change spends its time, so this is where an external abort has to be seen.
        The flag is set on the reactor thread by something that never takes the G-code mutex, which is
        the whole point: the change is holding that mutex itself.
        """
        return self.motion_executor.settle(w)

    def _action(self, name: str, head: str, op: str, issue: Callable[[str], object],
                sub: Optional[str] = None, timeout_s: Optional[float] = None):
        """Run one printer action and wait for its completion event.

        The abort flag is checked BEFORE the action is issued and again AFTER it completes, because a
        vendor macro can take a long time and an abort that arrives during one must not be followed by
        the next action (R28, second detail). The adapter checks it too, right after `wait_moves()`
        returns, so an abort lands between the machine stopping and openACE issuing anything else.

        `sub` names the submission when one operation issues the same action more than once (the
        capture half-steps, `<op>:capture:<i>:ext`); by default it is `<op>:<name>`.
        """
        return self.motion_executor.action(
            name, head, op, issue, sub,
            self.config.action_timeout_s if timeout_s is None else timeout_s)

    def _park(self, head: str, op: str, sub: Optional[str] = None):
        """Park, after asking the printer target to home X and Y if they are not (owner, 2026-12-01:
        the adapter calls the printer's own homing). A homing failure is the park's failure."""
        home = getattr(self.printer, "home_axes", None)
        if home is not None:
            if self._unhomed(("x", "y")):
                self._progress("step", ("homing", None))
            homed = self._action("home", head, op, lambda s: home(head, ("x", "y"), s),
                                 sub=(sub or op + ":park") + ":home",
                                 timeout_s=self.config.action_timeout_s + self.config.heat_timeout_s)
            if not homed.ok:
                return homed
        self._progress("step", ("park", None))
        return self._action("park", head, op, lambda s: self.printer.park(head, s), sub=sub)

    def _unhomed(self, axes) -> bool:
        """Whether the printer target says the park will home first (UX-11: the screen says "Homing"
        only when it does). False when the target cannot tell."""
        ask = getattr(self.printer, "unhomed_axes", None)
        try:
            return bool(ask(axes)) if ask is not None else False
        except Exception:
            return False

    def _motion(self, unit: FilamentUnit, slot: int, sub: str, issue: Callable[[str], object], timeout_s: float,
                wait_purpose: str = WaitPurpose.NORMAL):
        return self.motion_executor.motion(unit, slot, sub, issue, timeout_s, wait_purpose)

    def _confirmed_stop(self, unit: FilamentUnit, slot: int, sub: str, assist: bool = False) -> bool:
        return self.motion_executor.stop(
            unit, slot, sub, assist, self.config.stop_confirm_s).confirmed

    def _assist_expire(self, token) -> None:
        unit_id, slot, op = token
        if self.operation_manager.assist_token_owner(unit_id, slot) != op:
            return                                   # a later operation owns this slot now, or it already finished
        self.operation_manager.pop_assist_token(unit_id, slot)
        unit = self.units[unit_id]
        if unit.snapshot().slots[slot].motion != "assisting":
            return
        # The host bound fired: stop assist with confirmation. Unconfirmed -> the owning operation must fail.
        if not self._confirmed_stop(unit, slot, op + ":assist_expire", assist=True):
            self.operation_manager.set_assist_failure(
                op, "feed assist on %s:%d did not stop within %.0fs" %
                (unit_id, slot, self.config.assist_max_s))
        else:
            self.operation_manager.set_assist_failure(
                op, "feed assist on %s:%d exceeded its %.0fs bound and was stopped" %
                (unit_id, slot, self.config.assist_max_s))

    def request_abort(self, reason: str) -> None:
        """Ask the running operation to stop, from a reactor callback (R28-amended).

        Two things happen immediately, because both are cheap and both are about NOT starting new
        motion: the flag goes up, and every request this operation has QUEUED BUT NOT YET WRITTEN is
        invalidated. A feed still sitting behind a blocked writer would otherwise be written after the
        abort and start the unit moving again. What the flag does not do is decide the outcome: the
        operation sees it at its next check and goes through its own abort path, which stops what can be
        stopped and keeps reservations while a stop is unresolved.
        """
        reaches = self.operation_manager.abort_scope_ids()
        if self._preparing_select is not None:
            reaches.add(self._preparing_select)
        if not reaches:
            # Nothing was in flight, so there is nothing to abort and nothing that will ever clear the
            # flag: `_finish_abort` only runs when an aborted operation reaches its terminal state, and
            # the only other thing that clears it is the NEXT selection (I6). Latching here left the
            # printer adapter's unscoped `abort_check` refusing every action in between, and status
            # reporting an abort in progress when none was.
            self.operation_manager.request_abort("", ())
            logging.info("openace: abort requested (%s) with no operation in flight; nothing to reach",
                         reason or "abort requested")
            return
        self.operation_manager.request_abort(reason, reaches)
        for op_id in self.operation_manager.abort_scope_ids():
            slots = self.operation_manager.slots(op_id)
            for unit_id, _slot in slots:
                unit = self.units.get(unit_id)
                if unit is not None:
                    unit.cancel_pending(op_id)

    def request_stop(self, reason: str, finish_unload: bool = False) -> bool:
        """A person's stop. Returns True when it was DEFERRED: held until the pull-back finishes.

        Owner (2026-11-29): a stop or a pause pressed while a filament change is pulling the old
        filament back lets that pull-back finish, so the filament is not left half way out; the
        change then stops before anything of the new filament moves. That is the only thing held:
        a stop outside a selection's unload, a stop that did not ask for it, and a SECOND stop
        while one is held (the person insists; something may be jamming) all raise the ordinary
        abort at once. Nothing else reads the held stop: `request_abort`, `_aborting` and
        `_closed` are unchanged, so every other abort (a disconnect, a fault, recovery) is as
        immediate as before even while a stop is held.
        """
        window = getattr(self, "_stop_window", None)
        held = getattr(self, "_deferred_stop", None)
        if (finish_unload and held is None and window is not None
                and not self.operation_manager.scope_closed(window)
                and not self._aborting(window)):
            self._deferred_stop = (window, str(reason or "stopped by the operator"))
            logging.info("openace: stop requested (%s); held until the pull-back of %s finishes",
                         reason, window)
            return True
        self._deferred_stop = None
        self.request_abort(reason)
        return False

    def _tip_hold(self, op_id: str) -> bool:
        """UX-07: a stop is held for `op_id` while its tip window is open (the tip finishes, then the
        change stops before the pull-back)."""
        held = getattr(self, "_deferred_stop", None)
        return (getattr(self, "_tip_window", None) == op_id and held is not None and held[0] == op_id
                and self.stop_deferred())

    def _take_tip_stop(self, op_id: str) -> str:
        """Take the stop held for `op_id`'s tip window; its reason. The tip window closes with it."""
        held = getattr(self, "_deferred_stop", None)
        self._tip_window = None
        if held is None or held[0] != op_id:
            return "stopped by the operator"
        self._deferred_stop = None
        return held[1]

    def stop_deferred(self) -> bool:
        """Whether a stop is being held until the running change's pull-back finishes. Not once any
        abort has been raised over it: that one is immediate, and the pull-back is no longer waited for."""
        held = getattr(self, "_deferred_stop", None)
        return (held is not None and not self.operation_manager.scope_closed(held[0])
                and not self._aborting(held[0]))

    def _take_deferred_stop(self, op_id: str) -> Optional[str]:
        """End the unload's stop window for `op_id`; the held stop's reason if there was one."""
        if getattr(self, "_stop_window", None) == op_id:
            self._stop_window = None
        if getattr(self, "_tip_window", None) == op_id:
            self._tip_window = None
        held = getattr(self, "_deferred_stop", None)
        if held is None or held[0] != op_id:
            return None
        self._deferred_stop = None
        return held[1]

    def _aborting(self, op_id: Optional[str] = None) -> str:
        """The abort reason, when it applies to this operation (R37).

        With no operation named, any pending abort counts -- that is the between-actions check. With one
        named, only an abort aimed at THAT operation counts, so the abort's own stop confirmation and a
        later `OPENACE_RECOVER` can still wait for the evidence they exist to collect.
        """
        return self.operation_manager.abort_reason(op_id)

    def _closed(self, op_id: str) -> str:
        """Track 1, I4: '' while the operation owning `op_id` is open; once it has finished, an
        OPERATOR_ABORT failure and the workflow issues nothing more. Every motion loop asks this before
        each command, next to `_aborting`: an abort run from an event callback (SLOT_REMOVED) finishes
        the operation and clears its own flag, so `_aborting(op)` is already false again (U7)."""
        if not self.operation_manager.scope_closed(op_id):
            return ""
        cause = self.last_error or "aborted"
        return TypedFailure({FC.OPERATOR_ABORT},
                            "operation %s already finished (%s); nothing further is issued"
                            % (op_id.split(":", 1)[0], cause))

    def _owns(self, op_id: str) -> bool:
        return bool(self.operation_manager.abort_reason(op_id))

    def has_aborting_operations(self) -> bool:
        """Whether any operation is currently scoped by a raised abort (R37): the public form of
        abort scope, for a caller (the binding's `abort_operation`) that needs to know whether an
        abort actually reached something without reaching into the coordinator's own bookkeeping."""
        return bool(self.operation_manager.abort_reason())

    def _finish_abort(self, op_id: str) -> None:
        """The aborted operation reached its terminal state: the flag clears with it, not later (R37)."""
        self.operation_manager.finish_abort(op_id)

    def _watch_inlet(self, head: str) -> None:
        """Record the first inlet edge away from present on `head` after now (I6). One watch at a time:
        a selection loads one head, and the next load replaces the watch."""
        if not getattr(self, "_inlet_watch_subscribed", False):
            self.printer.subscribe(self._inlet_watch_event)
            self._inlet_watch_subscribed = True
        ps = self.printer.snapshot()
        self._inlet_watch = {"head": head, "session": ps.session, "seq": ps.seq, "lost": None}

    def _inlet_watch_event(self, ev: Event) -> None:
        w = getattr(self, "_inlet_watch", None)
        if (w is not None and w["lost"] is None and ev.source == "printer" and ev.kind == EventKind.SENSOR_CHANGED
                and ev.data.get("head") == w["head"]
                and (ev.session != w["session"] or ev.seq > w["seq"]) and ev.data.get("present") is not True):
            w["lost"] = "read clear" if ev.data.get("present") is False else "became unreadable"

    def _inlet_continuity_lost(self, d: Destination, caps) -> str:
        """I6: why the head's configured inlet does not confirm the load at its commit, or "".

        Only a qualified presence sensor is asked; a declared sensorless head keeps its own evidence.
        The inlet must read present NOW (a fresh read, not the arrival event) and must not have left
        present since arrival: a returning level does not restore provenance. Unreadable is never
        permissive (I5). A clear inlet passes only where the target declares its purge clears it
        (`purge_clears_inlet`, a track 5 contract hook; nothing declares it today)."""
        watch, self._inlet_watch = getattr(self, "_inlet_watch", None), None
        if not caps.toolhead_sensor:
            return ""
        lost = watch["lost"] if watch is not None and watch["head"] == d.head else None
        present = self._presence(d.head, caps)
        if caps.purge_clears_inlet and present is not None and lost != "became unreadable":
            return ""
        if present is True and lost is None:
            return ""
        if present is None or lost == "became unreadable":
            return self._unreadable_text(d.head)
        what = "reads clear" if present is False else "%s during capture or purge" % lost
        # The in-transit record already names `d`; the retry (or the next press) reads the sensor afresh.
        return ("head %s: its filament sensor %s after loading %s, so the load is not confirmed; it is "
                "tried again" % (d.head, what, self._label(d)))

    def _fail(self, stage: str, reason: str, op: str, head: str) -> Outcome:
        # `abort` hands back the reason as reported: a sensor restore that failed on the way out is
        # appended to it (R-runout), never raised over the original failure.
        return Outcome(False, stage, self.abort(op, reason, head), op)

    def _op(self, kind: str) -> str:
        return "%s-%d" % (kind, next(self._ids))

    def loaded_tool_for_head(self, head: str) -> Optional[int]:
        return self._head_tool.get(head)

    def route_fingerprint(self, destination: Destination) -> str:
        return self._adaptive_fingerprint(destination)

    def record_pause(self, tool: int, destination: Destination,
                     stage: str, reason: str) -> None:
        self._pause(tool, destination, stage, reason)
