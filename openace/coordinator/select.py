"""The OPENACE_SELECT flow (spec section 2). Reserve first, arm waiters before commands, correlate
events by source/session/freshness, distinct unload/load temperatures, final readiness on every
selection, confirmed stops, no guessing."""
import itertools
import logging
import math
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional

from ..interfaces import defaults as D
from ..interfaces.filament_unit import FilamentUnit
from ..interfaces.printer import Printer
from ..interfaces.types import Event, EventKind
from ..model.expectations import ExpectationSet, validate
from ..interfaces.types import slot_presence_refusal
from ..model.lane_data import identity_key
from ..model.loaded import Evidence, FilamentIdentity, HeadLoad, LoadedRegistry
from ..model.maps import DefaultToolMap, JobMap, resolve
from ..model.topology import Destination, Topology
from .edge_feed import edge_feed, capture_feed
from .unload import AutoUnloadMixin
from .unload_only import UnloadOnlyMixin
from .adaptive import AdaptiveSwapMixin
from .adaptive_flow import AdaptiveFlowMixin
from .assist import BufferAssistMixin
from .measure import MeasureMixin
from .qualify import QualifyMixin
from .recovery import RecoveryMixin
from .reservations import Reservations, unit_keys
from .scheduler import Clock, Scheduler, Waiter


@dataclass
class CoordinatorConfig:
    adaptive_config_fingerprint: str = ""
    adaptive_timeout_s: float = 1800.0
    adaptive_probe_s: float = 30.0
    adaptive_attempts: int = 300
    adaptive_corrections: int = 30
    adaptive_backoff_mm: int = 20
    adaptive_travel_mm: int = D.ADAPTIVE_TRAVEL_MM
    adaptive_clearance_mm: int = 3000
    adaptive_progress_mm: int = 50
    adaptive_probe_mode: str = 'assist'
    unload_retries: int = 4        # stuck unload: re-seat the filament in the head and try again this many times
    load_retries: int = 4          # stuck load: pull the filament back to where it started and try again this many times
    adaptive_arrival_margin_mm: int = 300    # incoming filament must arrive within the known route length + this
    adaptive_arrival_cap_mm: int = 2000      # ... or within this when no route length is known yet
    adaptive_auto_retract: bool = True       # over-distance without arrival: pull the fed length back before stopping
    fast_load_speed: int = D.FAST_LOAD_SPEED               # mm/s for the first leg of a load over a remembered route (0 = off)
    fast_load_fraction: float = D.FAST_LOAD_FRACTION         # that leg covers this fraction of the source's remembered arrival distance   # 'assist' = the ACE's auto-advance (holds on resistance); 'feed' = 50 mm checked chunks
    read_learned_path: Optional[Callable] = None
    purge_multiplier: Optional[Callable[[str], float]] = None   # slicer flush multiplier for the head's extruder
    save_learned_path: Optional[Callable] = None
    temp_tolerance: int = D.TEMP_TOLERANCE
    max_temp: float = 300.0
    feed_to_sensor_mm: int = D.FEED_TO_SENSOR_MM
    feed_retry_mm: int = D.FEED_RETRY_MM
    path_clear_mm: Dict[str, int] = field(default_factory=dict)
    unload_modes: Dict[str, str] = field(default_factory=dict)
    feed_timeout_s: float = 60.0
    retract_mm: int = D.RETRACT_MM
    # Installation geometry (batch C): the hub merger's spring travel and the per-source identifying
    # withdrawal of unknown-position recovery; the assisted extruder reverse step.
    hub_spring_mm: int = D.HUB_SPRING_MM
    preclear_mm: int = D.PRECLEAR_MM
    assisted_reverse_step_mm: int = D.ASSISTED_REVERSE_STEP_MM
    retract_timeout_s: float = 60.0
    sensorless_load_mm: Dict[str, int] = field(default_factory=dict)
    select_timeout_s: float = 60.0
    heat_timeout_s: float = 300.0
    action_timeout_s: float = 120.0
    stop_confirm_s: float = 3.0
    assist_max_s: float = 180.0
    assist_fault: Optional[Callable[[str], None]] = None
    print_active: Optional[Callable[[], bool]] = None   # ACE 2 buffer assist stays on only while this is true
    job_active: Optional[Callable[[], bool]] = None      # a print exists (printing OR paused)
    # Per ACE capture half-step (D6): fixed, not derived from the unit's unverified speed units. The
    # extruder half-step uses `action_timeout_s` like every other printer action.
    capture_step_timeout_s: float = 15.0
    ready_band_c: float = 2.0  # heater readiness band (current/target vs. the load/unload target); distinct from temp_tolerance, which is validation
    pump: Callable[[], None] = lambda: None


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


@dataclass(frozen=True)
class Outcome:
    ok: bool
    stage: str
    reason: str
    op_id: str


class Coordinator(AdaptiveFlowMixin, AdaptiveSwapMixin, AutoUnloadMixin, UnloadOnlyMixin, BufferAssistMixin, MeasureMixin, QualifyMixin, RecoveryMixin):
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
        self.scheduler = Scheduler(clock)
        self.reservations = Reservations()
        self.job = None  # type: Optional[JobMap]
        self.expectations = ExpectationSet()
        self.current_tool = None  # type: Optional[int]
        self._head_tool = {}  # type: Dict[str, Optional[int]]  # per-head: logical tool whose filament is in that head
        self.last_note = ""   # type: str  # non-failure diagnostic surfaced on the next successful Outcome.reason
        # Always present so the Klipper status object has a stable live field before, during and
        # after a swap.  A completed/failed run remains here until the next selection replaces it.
        self.paused = None
        self.adaptive_status = {"state": "idle", "attempts": [], "source": None,
                                "learned": None, "reason": ""}
        # Set from a reactor callback (the webhooks abort endpoint, a cancel wrapper, shutdown) and
        # checked on EVERY settle, so an abort does not have to travel through the G-code stream --
        # which a tool change is itself holding (R28-amended).
        self.abort_requested = ""
        # WHICH operations the abort applies to (R37). An abort is not a global mute: the aborted
        # operation's own stop-confirmation waits, and any later recovery, still have to be able to
        # wait for evidence. Without this scope, aborting made every subsequent wait return instantly
        # and a stop could never be confirmed again.
        self._aborting_ops = set()
        self.preheated = {}  # type: Dict[str, float]
        self._ids = itertools.count(1)
        self._init_recovery()
        self._init_qualify()
        self._init_buffer_assist()
        # NOT `scheduler.deliver` directly: motion evidence has to be recorded before the waiter
        # machinery gets a chance to drop the event (see `on_printer_event`).
        printer.subscribe(self.on_printer_event)
        for u in units.values():
            u.subscribe(self.scheduler.deliver)
            u.subscribe(self.on_unit_event)

    def replace_unit(self, unit_id: str, unit) -> None:
        """Re-point at the driver object a reopened unit now uses (C1).

        `UnitRuntime.open` builds a NEW driver every time it runs, so an `OPENACE_UNIT_ACCEPT` or any
        other reopen leaves this table holding the previous, closed one: motion through that unit is
        refused for the life of the process while status reports the unit ready, and the new driver's
        events never reach the scheduler, so no waiter on the unit can ever be satisfied. The binding
        calls this with whatever driver the runtime now holds, and the two subscriptions `__init__`
        made are made again, on the object that will actually emit.
        """
        if self.units.get(unit_id) is unit or unit is None:
            return
        self.units[unit_id] = unit
        unit.subscribe(self.scheduler.deliver)
        unit.subscribe(self.on_unit_event)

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

    def clear_job(self) -> None:
        self.job = None
        self.expectations = ExpectationSet()
        self.preheated = {}
        self._head_tool = {}
        self.paused = None          # a pause belongs to the job that ended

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
        if not self.printer.capabilities().heads[d.head].heat_while_docked:
            return Outcome(True, "done", "skipped: head %s cannot heat while docked" % d.head, op)
        holder = self.reservations.holder("head:%s" % d.head)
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

    def select_destination(self, selection: "Selection") -> Outcome:
        """Carry out an already-resolved selection. This never re-resolves routing (R1)."""
        op = self._op("select")
        self.abort_requested = ""
        tool, d = selection.tool, selection.destination
        self.expectations = selection.expectations
        paused = getattr(self, "paused", None)
        if paused and paused.get("job") is not None and paused.get("job") != selection.routing_revision:
            self.paused = None          # a pause from a previous job is meaningless now
            paused = None
        if paused:
            return Outcome(False, "paused", "openACE is paused after a failed %s (%s); fix the cause and run "
                           "RESUME (retries T%s first) or OPENACE_RECOVER CLEAR_PAUSE=1 to clear" %
                           (paused["stage"], paused["reason"], paused["tool"]), op)
        stop_refusal = self._unit_stop_refusal(*self.units)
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
        v = validate(tool, self.expectations, ident, caps.nozzle, self.config.temp_tolerance)
        if not v.ok:
            return Outcome(False, "validate", v.reason, op)
        load = self._corroborate_persisted(d.head, caps)
        needs_change = (not d.is_direct) and not (load.state == "loaded" and load.destination == d and load.verified)
        old = load.destination if (needs_change and load.state == "loaded" and load.verified and load.destination and not load.destination.is_direct) else None
        adaptive_sources = self._adaptive_sources(d) if needs_change else []
        if old is None and len(adaptive_sources) == 1 and load.verified_empty:
            adaptive_sources = []  # a verified-empty head with one source needs no hub arbitration
        if adaptive_sources and old is not None and old not in adaptive_sources:
            return Outcome(False, "preflight", "previous source is unavailable for adaptive clearance", op)
        self._selection_adaptive_sources = adaptive_sources
        self._selection_adaptive_deadline = None
        self._adaptive_pending = None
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
        if unload_recipe is not None and adaptive_sources and self.config.read_learned_path:
            learned = self.config.read_learned_path(old, self._adaptive_fingerprint(old))
            if learned is not None:
                unload_recipe["path_clear_mm"] = int(math.ceil(learned))
        if unload_recipe is not None:
            # Freeze this decision BEFORE unload measures any travel. A saved route follows
            # unload -> saved clearance -> load. Only a missing route enters distance learning;
            # measured progress during that learning must not masquerade as a saved distance.
            unload_recipe["clearance_known"] = unload_recipe["path_clear_mm"] > 0
        self._selection_unload_recipe = unload_recipe
        why = next((problem for candidate in adaptive_sources
                    for problem in [self._buffer_preflight(candidate)] if problem), "")
        why = why or self._buffer_preflight(d)
        if why:
            return Outcome(False, "preflight", why, op)
        if self.buffer_owners or self._buffer_required(d):
            exp = self.expectations.get(tool)
            temp = float(exp.temp) if exp and exp.temp else float(ident.nozzle_temp if ident else 0)
            problems = self._preflight(d, caps, needs_change, old is not None, temp,
                                       self._purge_for(d.head, tool) or 0.0)
            if problems:
                return Outcome(False, "preflight", "; ".join(problems), op)
            self._preparing_select = op
            try:
                why = self._prepare_buffer_selection(d, needs_change, op, keys)
            finally:
                self._preparing_select = None
            if why:
                self.loaded.mark_unknown(d.head)
                self._finish_abort(op)
                return Outcome(False, "reserve", why, op)
        if not self.reservations.acquire(keys, op):
            busy = [k for k in keys if self.reservations.holder(k) not in (None, op)]
            self._lease_buffer(d.head)
            return Outcome(False, "reserve", "resources busy: %s" % busy, op)
        exp = self.expectations.get(tool)
        load_temp = float(exp.temp) if exp and exp.temp else float(ident.nozzle_temp if ident else 0.0)
        # PREFLIGHT before anything moves (R34): every printer action this change will need, checked
        # while refusing is still free. Discovering mid-change that the purge macro is unqualified
        # leaves filament half-loaded in a hot nozzle. Every load NUMBER is checked here too
        # (R-preflight): the capture distance and step, the gate, the purge volume and, through the
        # adapter, the target temperature and the extrude-only distance.
        problems = self._preflight(d, caps, needs_change=needs_change, unloading=old is not None,
                                   load_temp=load_temp, purge_mm3=self._purge_for(d.head, tool) or 0.0)
        if problems:
            self.reservations.release(op)
            self._lease_buffer(d.head)
            return Outcome(False, "preflight", "; ".join(problems), op)
        self._begin_op(op, d.head)
        self._begin_printer_operation()
        self.last_note = ""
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
                r = self.printer.set_temp(d.head, load_temp, op + ":heat")
                if not r.ok:
                    return self._fail("heat", "set_temp rejected: %s" % r.reason, op, d.head)
            snap = self.printer.snapshot()
            if snap.active_head != d.head:
                if not self._printer_event(EventKind.HEAD_SELECTED, op + ":select", self.config.select_timeout_s,
                                           lambda sub: self.printer.select_head(d.head, sub),
                                           verify=lambda: self.printer.snapshot().active_head == d.head,
                                           op=op):
                    return self._fail("select_head", "head %s selection failed" % d.head, op, d.head)
            elif not snap.mounted.get(d.head, False):
                # The head is the active extruder but sits in its dock (a restart or a manual tool
                # change left it there). Operator rule (2026-09-20): mount it ourselves through the
                # vendor tool change instead of refusing. Nothing else moves until the printer
                # reports it mounted.
                if not self._printer_event(EventKind.HEAD_SELECTED, op + ":mount", self.config.select_timeout_s,
                                           lambda sub: self.printer.select_head(d.head, sub),
                                           verify=lambda: self.printer.snapshot().mounted.get(d.head, False),
                                           op=op):
                    return self._fail("select", "head %s is the active extruder but is not mounted and "
                                                "could not be: %s" % (d.head, self._mount_evidence(d.head)),
                                      op, d.head)
            if needs_change:
                out = self._change_filament(tool, d, ident, load, old, load_temp, op)
                if not out.ok:
                    return out
            elif d.is_direct:
                out = self._confirm_direct(d, ident, op)
                if not out.ok:
                    return out
            if load_temp and not self._heater_ready(d.head, load_temp, op + ":ready"):
                return self._fail("ready", "head %s did not reach %.0f" % (d.head, load_temp), op, d.head)
            # ACE 2 feed assist feeds WITHOUT BOUND when nothing pulls the filament (live incident,
            # 2026-09-19): the persistent owner runs only while a print is active. Outside a print the
            # head stays loaded with assist off; the print's own selection turns it on.
            active = self.config.print_active
            if self._buffer_required(d) and (active is None or active()):
                why = self._start_buffer(d, op)
                if why:
                    return self._fail("assist", why, op, d.head)
            elif self._buffer_required(d) and d.head in self.buffer_owners:
                if not self._stop_buffer(d.head):
                    return self._fail("assist", "assist-off after load unconfirmed; run OPENACE_RECOVER", op, d.head)
            self.current_tool = tool
            self._head_tool[d.head] = tool
            self._end_op(op)
            self.reservations.release(op)
            self._lease_buffer(d.head)
            self._end_printer_operation()
            return Outcome(True, "done", self.last_note, op)
        except Exception:
            self.abort(op, "internal error during select", d.head)
            raise
        # N6, fix round 1: no `finally` here. Every exit above already ends the printer operation --
        # the success path explicitly, above; every failure path through `_fail`/`abort` (called here,
        # in `_change_filament` and in `_confirm_direct`), via `recovery.py`'s `abort()`. A `finally`
        # guarded on `reservations.holder(...) != op` looked like it covered "every exit, including a
        # failure", but by the time it ran on the SUCCESS path the reservation was already released two
        # lines above, so the guard was always true there too and called `_end_printer_operation()` a
        # second time on every successful selection. The adapter's `end_operation` being idempotent hid
        # it; removing the redundant call is simpler than relying on that.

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
        for key, op_id in sorted(self.reservations.all().items()):
            if op_id.startswith("qualify#"):
                # A qualification trial holds its head, its slot and the printer for as long as it is
                # open, stopped or aborted (plan 2026-09-18): the edit guards refuse through this.
                why = ("is held by qualification trial %s (finish it with OPENACE_QUALIFY, or close it with "
                       "OPENACE_RECOVER)" % op_id[len("qualify#"):])
            else:
                why = "is reserved by %s, an operation in progress" % op_id
            if key.startswith("head:"):
                heads.setdefault(key[len("head:"):], why)
            elif key.startswith("unit:"):
                unit_id = key[len("unit:"):].split(":slot:")[0]
                units.setdefault(unit_id, why)
        for op_id, unresolved in sorted(self._unresolved.items()):
            for unit_id in sorted(unresolved):
                units[unit_id] = ("has a stop from %s that openACE could not confirm (run "
                                  "OPENACE_RECOVER)" % op_id)
        for unit_id, pending in sorted(self.stop_pending.items()):
            if pending:
                units.setdefault(unit_id, "has a stop openACE could not confirm (run OPENACE_RECOVER)")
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

    def _corroborate_persisted(self, head: str, caps) -> HeadLoad:
        """A record remembered across a restart, read against the live inlet sensor (the same rule
        OPENACE_RECOVER applies, operator 2026-09-20: a restart must not turn into a refusal). A
        persisted load with the inlet present is a verified load; a persisted empty with the inlet
        clear is a verified empty. Anything contradicted by the sensor stays as it is."""
        load = self.loaded.get(head)
        if load.evidence != Evidence.PERSISTED or not caps.toolhead_sensor:
            return load
        present = self._presence(head, caps)
        slot_ok = (load.destination is not None and load.destination.unit in self.units
                   and not slot_presence_refusal(load.destination.unit, load.destination.slot,
                                                 self.units[load.destination.unit].snapshot().slots))
        if load.state == "loaded" and present is True and slot_ok:
            load = HeadLoad.loaded(load.destination, load.identity, Evidence.TOOLHEAD_SENSOR)
            self.loaded.set(head, load)
        elif load.state == "empty" and present is False:
            load = HeadLoad.empty(Evidence.TOOLHEAD_SENSOR)
            self.loaded.set(head, load)
        return load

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
                if unloading:
                    actions.append("unload_prep")
            problems += list(preflight(tuple(actions)))
        if needs_change and caps.toolhead_sensor:
            # Only a sensor-guided ACE load captures (D6). Direct heads and sensorless heads keep
            # their existing rules: nothing here applies to them.
            problems += self._preflight_capture(d.head, caps, load_temp, purge_mm3)
        return problems

    def preflight_destination(self, d: Destination, load_temp) -> List[str]:
        """Everything a selection of `d` would need, checked WITHOUT moving (job submission, 2026-09-22):
        the same action-specific checks `select_destination` makes at entry. `load_temp` is the
        temperature the load would use (identity or expectation), 0 when none is known."""
        problems = []  # type: List[str]
        if d.head not in self.topology.heads:
            return ["head %s is not configured" % d.head]
        if self._head_for_op:
            problems.append("an operation is in progress (%s); wait for it to finish" % ", ".join(sorted(self._head_for_op)))
        if self.stop_pending.get(d.unit):
            problems.append("unit %s has an unresolved stop; run OPENACE_RECOVER" % d.unit)
        load = self.loaded.get(d.head)
        already = load.state == "loaded" and load.destination == d
        unloading = load.state == "loaded" and load.destination is not None and load.destination != d
        if d.is_direct:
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
            _recipe, errors = self._unload_recipe(load.destination, load)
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

    def _purge_for(self, head: str, tool: int):
        """The purge volume this load needs, from the head's own provenance (item 2), or None when
        there is none to consult."""
        from_tool = self._head_tool.get(head)
        if from_tool is None:
            return None
        return self.expectations.purge_volume(from_tool, tool)

    def _quiet_sensor(self, head: str, op: str) -> str:
        """Quiet the destination head's runout sensor for the filament manipulation that follows
        (R-runout). "" when quiet, else why the operation must fail before any feed.

        Recorded BEFORE the adapter is asked, so a partial setup (disabled, but the delayed pause could
        not be cancelled) is restored on the same path as a complete one: every exit of the operation
        runs `_restore_quieted`, through `abort()` and the success path of `_change_filament`.
        """
        quiet = getattr(self.printer, "quiet_sensor", None)
        if quiet is None:
            return ""
        self._quieted[op] = head
        ok, reason = quiet(head)
        if ok:
            return ""
        return "could not quiet the runout sensor of head %s: %s" % (head, reason)

    def _begin_printer_operation(self):
        """Tell the adapter an operation has started, so its operation-scoped sampling runs (R34)."""
        begin = getattr(self.printer, "begin_operation", None)
        if begin is not None:
            horizon = self.config.feed_timeout_s + self.config.heat_timeout_s
            if getattr(self, "_selection_adaptive_sources", None):
                horizon += 2 * self.config.adaptive_timeout_s + self.config.action_timeout_s
            begin(horizon)

    def _end_printer_operation(self):
        end = getattr(self.printer, "end_operation", None)
        if end is not None:
            end()

    # ----- phases -----
    def _confirm_direct(self, d: Destination, ident: Optional[FilamentIdentity], op: str) -> Outcome:
        caps = self.printer.capabilities().heads[d.head]
        load = self.loaded.get(d.head)
        if caps.toolhead_sensor:
            present = self.printer.snapshot().sensors.get(d.head)
            if present is not True:
                return self._fail("feed", "no filament on direct head %s (sensor %s)" % (d.head, present), op, d.head)
            self.loaded.set(d.head, HeadLoad.loaded(d, ident or FilamentIdentity(), Evidence.TOOLHEAD_SENSOR))
            return Outcome(True, "done", "", op)
        # sensorless direct head: only evidence established in THIS session is accepted (never PERSISTED)
        if load.state == "loaded" and load.destination == d and load.verified:
            return Outcome(True, "done", "", op)
        return self._fail("feed", "direct head %s has no sensor and no verified load this session; run OPENACE_RECOVER HEAD=%s CONFIRM=1" % (d.head, d.head), op, d.head)

    def _change_filament(self, tool: int, d: Destination, ident: Optional[FilamentIdentity], load: HeadLoad,
                         old: Optional[Destination], load_temp: float, op: str) -> Outcome:
        unit = self.units[d.unit]
        adaptive_sources = self._selection_adaptive_sources
        if not adaptive_sources and (load.state == "unknown" or (load.state == "empty" and not load.verified_empty) \
                or (load.state == "loaded" and not load.verified)):
            return self._fail("unload", "head %s loaded state is not verified; run OPENACE_RECOVER HEAD=%s" % (d.head, d.head), op, d.head)
        # From here on filament may move. The disk says "unknown" for this head until the change
        # completes: a crash or shutdown midway cannot resurrect the old
        # load, and recovery does not depend on a successful save during the shutdown itself.
        if self.loaded.mark_unknown(d.head, interrupted=True) is False:
            out = self._fail("persist", "could not record the change on disk before moving filament; "
                             "fix persistence (save_variables) and retry", op, d.head)
            self.loaded.set(d.head, load)          # nothing moved: the verified record still holds
            return out
        if not self._action("park", d.head, op, lambda sub: self.printer.park(d.head, sub)):
            # The adapter's own evidence (D5: "no longer mounted after park: <dock/hall>") is the
            # reason the operator needs, when it gave one.
            why = self.last_action_reason
            return self._fail("park", "park did not complete%s" % (": %s" % why if why else ""), op, d.head)
        # After selection and park, before unload_prep, retract and feed (R-runout): the vendor's
        # sensor-enable effects are in place, and a quiet failure is a refusal before any motion.
        quiet_problem = self._quiet_sensor(d.head, op)
        if quiet_problem:
            return self._fail("quiet", quiet_problem, op, d.head)
        if adaptive_sources:
            self._selection_adaptive_deadline = self.clock.now() + self.config.adaptive_timeout_s
        if old is not None:
            unload_temp = float(load.identity.nozzle_temp) if load.identity and load.identity.nozzle_temp else load_temp
            if not self._heater_ready(d.head, unload_temp, op + ":unload_heat"):
                return self._fail("unload", "head %s did not reach unload temperature %.0f" % (d.head, unload_temp), op, d.head)
            why = self._automatic_unload(self._selection_unload_recipe, op)
            retry_reasons = []
            while why and self._unload_retryable(why) and len(retry_reasons) < self.config.unload_retries \
                    and not self._aborting(op) \
                    and (self._unload_needs_reseat(old) or self._selection_unload_recipe.get("adaptive")):
                # (a non-adaptive clearance stall has no measured progress to resume from: pause instead)
                # Operator (2026-09-20): a stuck unload is re-seated (filament advanced back into the
                # head) and tried again, up to unload_retries; only then does openACE pause.
                retry_reasons.append(why)
                if self._unload_needs_reseat(old):
                    reseat = self._reseat_for_unload(old, load, unload_temp, op)
                    if reseat:
                        why = "%s; re-seat failed: %s" % (why, reseat)
                        break
                    why = self._automatic_unload(self._selection_unload_recipe, op, retry=True)
                else:
                    why = self._automatic_unload(self._selection_unload_recipe, op, retry=True,
                                                 clearance_only=True)
            if retry_reasons:
                self.unload_status["retries"] = retry_reasons
            if why:
                self.unload_status["state"] = "failed"
                self.unload_status["reason"] = why
                self._pause(tool, d, "unload", why)
                return self._fail("unload", why, op, d.head)
            self.loaded.set(d.head, HeadLoad.empty(Evidence.TOOLHEAD_SENSOR))
        if load_temp:
            r = self.printer.set_temp(d.head, load_temp, op + ":heat")
            if not r.ok:
                return self._fail("heat", "set_temp rejected: %s" % r.reason, op, d.head)
        presence_error = self._load_presence_refusal(d)
        if presence_error:
            return self._fail("feed", presence_error, op, d.head)
        caps = self.printer.capabilities().heads[d.head]
        self._track_slot(op, d.unit, d.slot)
        if caps.toolhead_sensor:
            if adaptive_sources:
                why = self._adaptive_arrive(d, old, self._selection_unload_recipe, adaptive_sources, op)
                if why:
                    self.adaptive_status["state"] = "failed"
                    self.adaptive_status["reason"] = why
                    self._pause(tool, d, "feed", why)
                    return self._fail("feed", why, op, d.head)
            elif self._buffer_required(d) and getattr(self.config, "adaptive_probe_mode", "assist") == "assist" \
                    and getattr(unit, "supports_motion_telemetry", False):
                # Operator (2026-09-20): a plain load is the ACE's auto-advance too -- slices with the
                # encoder read between them, never 50 mm chunks -- bounded like a swap probe.
                why = self._assist_load(d, op)
                if why:
                    self._pause(tool, d, "feed", why)
                    return self._fail("feed", why, op, d.head)
            else:
                result = edge_feed(self, d, op)
                if not result.ok:
                    return self._fail("feed", result.reason, op, d.head)
            failed = self._capture(unit, d, caps, load_temp, op)
            if failed is not None:
                return failed
            evidence = Evidence.BOTH
        else:
            mm = self.config.sensorless_load_mm.get(d.head)
            if not mm:
                return self._fail("feed", "head %s has no sensor and no sensorless_load_mm" % d.head, op, d.head)
            if not self._motion(unit, d.slot, op + ":feed", lambda sub: unit.feed(d.slot, mm, self.config.feed_timeout_s, sub),
                                self.config.feed_timeout_s + 1):
                return self._fail("feed", "length-based feed of %s failed: %s" % (d, self.last_motion_reason), op, d.head)
            evidence = Evidence.LENGTH_ONLY
        if load_temp and not self._heater_ready(d.head, load_temp, op + ":load_heat"):
            return self._fail("heat", "head %s did not reach %.0f before purge" % (d.head, load_temp), op, d.head)
        ucaps = unit.capabilities()
        assist_on = False
        if self._buffer_required(d):
            why = self._start_buffer(d, op)
            if why:
                return self._fail("assist", why, op, d.head)
        elif ucaps.feed_assist and (ucaps.assist_device_bounded or ucaps.stop_survives_disconnect):
            assist_on = unit.assist(d.slot, True, op + ":assist").ok
            if assist_on:
                token = (d.unit, d.slot, op)
                self._assist_tokens[(d.unit, d.slot)] = op
                self.clock.schedule(self.clock.now() + self.config.assist_max_s, lambda: self._assist_expire(token))
        from_tool = self._head_tool.get(d.head)   # read BEFORE anything below could clear it for d.head
        if from_tool is not None:
            purge = self.expectations.purge_volume(from_tool, tool)
            scale = self.config.purge_multiplier
            if purge is not None and scale is not None:
                try:
                    factor = float(scale(d.head))
                    if math.isfinite(factor) and factor >= 0:
                        purge = purge * factor
                except Exception:
                    pass
        else:
            purge = None
            self.last_note = "purge unknown: no provenance"
        ok = self._action("finish_load", d.head, op, lambda sub: self.printer.finish_load(d.head, purge or 0.0, sub))
        if assist_on:
            expired = self._assist_tokens.pop((d.unit, d.slot), None) is None   # token gone = expiry already fired
            if not expired and not self._confirmed_stop(unit, d.slot, op + ":assist_off", assist=True):
                return self._fail("finish_load", "could not confirm feed assist stopped on %s" % d, op, d.head)
            if op in self._assist_failed:
                return self._fail("finish_load", self._assist_failed[op], op, d.head)
        if not ok:
            return self._fail("finish_load", "finish_load failed", op, d.head)
        self.loaded.set(d.head, HeadLoad.loaded(d, ident or FilamentIdentity(), evidence))
        self._adaptive_save_success()
        # ACE 2 feed assist feeds WITHOUT BOUND when nothing holds the filament (live incident,
        # 2026-09-19). Outside an active print nothing pulls, so the persistent assist owner is
        # switched off right after the load; a print (re)selecting the head turns it back on.
        active = self.config.print_active
        if d.head in self.buffer_owners and active is not None and not active():
            if not self._stop_buffer(d.head):
                self.last_note = (self.last_note + "; " if self.last_note else "") + \
                    "assist-off after load unconfirmed; run OPENACE_RECOVER"
        note = self._restore_quieted(op)
        if note:
            self.last_note = (self.last_note + "; " + note) if self.last_note else note
        return Outcome(True, "done", "", op)

    # "reports no filament" is deliberately absent: the filament has left the ACE gear, and another
    # retract is what pulled it out (2026-09-20).
    UNLOAD_RETRYABLE = ("no-progress", "still reads present", "fresh clear edge",
                        "ACE reverse failed", "stalled", "catch-up budget", "did not clear")

    def _unload_retryable(self, why):
        return any(k in why for k in self.UNLOAD_RETRYABLE)

    def _unload_needs_reseat(self, old):
        """A retry re-seats only when the filament never cleared the inlet (stuck in the reverse-to-
        clear phase). A stall later, in the hub-clearance retract, simply retries that retract from
        where the filament is; feeding it 1.2 m back to the head would be pointless."""
        return self.unload_status.get("state") != "clearance"

    def _pause(self, tool, d, stage, reason):
        """openACE pauses itself after a swap failure that exhausted its retries: further selections
        are refused until the operator runs RESUME (which retries first) or clears the pause."""
        # The purge provenance (which tool's filament was in the head) is dropped by the abort that
        # follows; keep it so RESUME's redo purges the slicer's volume, not a default
        # (live 2026-09-20: "purge unknown: no provenance" on the redone swap).
        head = getattr(d, "head", None)            # a pre-check failure may have no destination yet
        captured = getattr(self, "_selection_from_tool", None)
        current = getattr(self, "job_key", None)
        from_tool = (captured[1] if captured and captured[0] == head and captured[2] == current
                     else self._head_tool.get(head))
        # Keyed on the CURRENT routing revision: inside a selection that is the selection's own; for
        # a pre-check failure before any selection of a new job it is the new job's (sync_job set it),
        # never a stale key from the previous selection.
        self.paused = {"tool": tool, "destination": str(d), "stage": stage, "reason": reason,
                       "head": head, "from_tool": from_tool, "job": getattr(self, "job_key", None)}
        callback = getattr(self.config, "assist_fault", None)  # binding: pause the print if one runs
        if callback is not None:
            try:
                callback("openACE paused after a failed %s: %s" % (stage, reason))
            except Exception:
                pass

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

    def _reseat_for_unload(self, old, load, temp, op):
        """A stuck unload (operator, 2026-09-20): only confirm the filament trips the head sensor again
        (auto-advance to the inlet if it had cleared), no capture, no extrusion; then retract again."""
        caps = self.printer.capabilities().heads[old.head]
        if self._presence(old.head, caps) is False:
            why = self._assist_load(old, op, retries=0)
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
        if speed <= 0 or reference < 300:
            return 0.0, False, False, ""
        cap = int(getattr(self.units[d.unit].capabilities(), "max_feed_mm", 0) or 0) or 1500
        fast_mm = int(min(cap, math.floor(reference * float(self.config.fast_load_fraction))))
        if fast_mm < 100:
            return 0.0, False, False, ""
        sub = "%s:adaptive:%s:fast" % (op, serial)
        self._track_slot(op, d.unit, d.slot)
        feed = edge_feed(self, d, sub, total_override=fast_mm, tail_override=0,
                         timeout_override=max(30.0, fast_mm / max(1, speed) + 15.0), command_limit=1,
                         chunk_mm=fast_mm, speed=speed)
        travel = float(feed.travel_mm or 0.0)
        self.adaptive_status.setdefault("attempts", []).append(
            {"source": str(d), "fast_leg": {"mm": fast_mm, "speed": speed, "travel_mm": travel,
                                            "arrived": feed.ok, "contact": feed.contact, "reason": feed.reason}})
        if feed.ok:
            return travel, True, False, ""
        # Live 2026-09-20: a 1202 mm fast leg read 1186 (16 mm short, one command allowed), the
        # "catch-up budget" wording was taken for contact, and the whole approach was retreated five
        # times over. Real travel is never contact: the auto-advance simply finishes the route. Only
        # a leg that barely moved (slip or a jam right at the start) counts as contact.
        if travel < 10.0 and (feed.contact or "no-progress" in feed.reason or "catch-up budget" in feed.reason):
            return travel, False, True, ""
        if feed.contact or "no-progress" in feed.reason or "catch-up budget" in feed.reason \
                or "distance budget exhausted" in feed.reason:
            return travel, False, False, ""          # the fast leg is done; the auto-advance finishes
        return travel, False, False, feed.reason

    def _overfeed_retract(self, d, op, serial, fed, frozen):
        """Auto-advance ran past the expected arrival distance: pull back what was fed (one command)
        before stopping, so a loose tube or dead sensor cannot pile filament out of the path."""
        if not getattr(self.config, "adaptive_auto_retract", True) or fed <= 0:
            return None
        cap = int(getattr(self.units[d.unit].capabilities(), "max_feed_mm", 0) or 0) or 1500
        remaining = float(math.ceil(fed))
        back = None
        # Live 2026-09-20: 2749 mm fed, one 1542 mm command came back; the rest must come back too.
        for n in range(8):
            if remaining <= 0:
                break
            back = self._adaptive_backoff(d, op, "%s.%d" % (serial, n), int(min(cap, remaining)), frozen=frozen,
                                          rollback=True, require_clear=False)
            self.adaptive_status["attempts"].append({"source": str(d), "overfeed_retract": back})
            actual = back.get("actual_mm")
            if back.get("reason") or not isinstance(actual, (int, float)) or actual <= 0:
                break
            remaining -= float(actual)
        return back

    def _assist_load(self, d, op, retries=None):
        """Feed a single known source to its head's inlet with the ACE's auto-advance."""
        frozen = self._adaptive_freeze(d)
        forward, serial = 0.0, 0
        learned = self.config.read_learned_path(d, self._adaptive_fingerprint(d)) if self.config.read_learned_path else None
        expected = (float(learned) + self.config.adaptive_arrival_margin_mm) if learned else self.config.adaptive_arrival_cap_mm
        deadline = self.clock.now() + self.config.adaptive_timeout_s
        self.adaptive_status = {"state": "loading", "attempts": [], "source": str(d), "learned": None}
        travel, arrived, contact, why = self._fast_leg(d, op, 0, frozen)
        if why:
            return why
        forward += travel
        if arrived:
            self.adaptive_status["state"] = "arrived"
            return ""
        if contact:
            serial += 1
            self._overfeed_retract(d, op, serial, forward, frozen)
            return ("%s:%d met resistance after %.0f mm on the fast leg before reaching the %s inlet; "
                    "filament pulled back; inspect the path, then RESUME" % (d.unit, d.slot, forward, d.head))
        while serial < self.config.adaptive_attempts:
            if self._aborting(op):
                return "load aborted: " + self._aborting(op)
            if self.clock.now() >= deadline:
                return "load time budget exhausted; inspect the filament path"
            serial += 1
            obs = self._adaptive_assist_probe(d, op, serial, time_s=min(self.config.adaptive_probe_s, deadline - self.clock.now()),
                                              frozen=frozen, require_park=False)   # the park action verified it moments ago
            self.adaptive_status["attempts"].append({"source": str(d), "probe": dict(obs)})
            if obs["reason"]:
                return obs["reason"]
            travel = obs.get("travel_mm")
            if travel is None or not math.isfinite(travel) or travel < 0:
                return "load probe has no reliable measured forward travel"
            forward += travel
            if obs["arrived"]:
                self.adaptive_status["state"] = "arrived"
                return ""
            if obs.get("contact"):
                # Operator (2026-09-20): a stuck load pulls back to where it started and tries again,
                # up to load_retries, before openACE pauses.
                done = self.adaptive_status.setdefault("load_retries", 0)
                serial += 1
                self._overfeed_retract(d, op, serial, forward, frozen)
                limit = self.config.load_retries if retries is None else retries
                if done < limit:
                    self.adaptive_status["load_retries"] = done + 1
                    forward = 0.0
                    continue
                return ("%s:%d met resistance before reaching the %s inlet on %d attempts; filament pulled back; "
                        "inspect the spool and path, then RESUME" % (d.unit, d.slot, d.head, done + 1))
            if forward > expected:
                serial += 1
                self._overfeed_retract(d, op, serial, forward, frozen)
                return ("%s:%d fed %.0f mm without the %s inlet tripping (expected arrival within %.0f mm); "
                        "fed length retracted; inspect the inlet sensor and the tube at the head"
                        % (d.unit, d.slot, forward, d.head, expected))
        return "load attempt budget exhausted; inspect the filament path"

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
        `capture_step_mm`; whether that bound is physically acceptable is what the supervised
        qualification (the gate preflight checked) established. Readiness is re-checked here because
        preflight cannot know the temperature a head will have after park. Returns the failure
        Outcome, or None when every step completed.
        """
        steps = self.capture_steps(caps.capture_mm, caps.capture_step_mm)
        if not self._heater_ready(d.head, load_temp, op + ":capture_heat"):
            return self._fail("capture", "head %s did not reach %.0f before capture step 0" % (d.head, load_temp), op, d.head)
        for i, mm in enumerate(steps):
            which = "capture step %d of %d (%d mm)" % (i, len(steps), mm)
            if self._aborting(op):
                return self._fail("capture", "aborted before the ACE half of %s: %s" % (which, self._aborting(op)), op, d.head)
            sub = "%s:capture:%d:ace" % (op, i)
            if getattr(unit, "supports_motion_telemetry", False):
                why = capture_feed(self, unit, d, sub, mm)
                if why:
                    return self._fail("capture", why, op, d.head)
            else:
                if not self._motion(unit, d.slot, sub,
                                    lambda s, mm=mm: unit.feed(d.slot, mm, self.config.capture_step_timeout_s, s),
                                    self.config.capture_step_timeout_s + 1):
                    return self._fail("capture", "the ACE half of %s failed on %s: %s"
                                      % (which, d, self.last_motion_reason), op, d.head)
                if not self._confirmed_stop(unit, d.slot, sub + ":stop"):
                    return self._fail("capture", "could not confirm %s stopped after the ACE half of %s" % (d, which), op, d.head)
            if self._aborting(op):
                return self._fail("capture", "aborted before the extruder half of %s: %s" % (which, self._aborting(op)), op, d.head)
            if not self._action("extrude", d.head, op,
                                lambda s, mm=mm: self.printer.extrude(d.head, mm, s),
                                sub="%s:capture:%d:ext" % (op, i)):
                why = self.last_action_reason
                return self._fail("capture", "the extruder half of %s failed on head %s%s"
                                  % (which, d.head, ": %s" % why if why else ""), op, d.head)
        return None

    # ----- primitives -----
    def _arm(self, predicate: Callable[[Event], bool], timeout_s: float, op: str) -> Waiter:
        return self.scheduler.wait_for(predicate, timeout_s, op)

    def _settle(self, w: Waiter) -> Waiter:
        """Wait for a waiter, yielding to the reactor, and honour an abort request while waiting.

        This is where a tool change spends its time, so this is where an external abort has to be seen.
        The flag is set on the reactor thread by something that never takes the G-code mutex, which is
        the whole point: the change is holding that mutex itself.
        """
        while w.result is None:
            if self._aborting(w.op_id):
                w.cancel()
                break
            self.config.pump()
        return w

    def _printer_event(self, kind: str, sub: str, timeout_s: float, issue: Callable[[str], object],
                       verify: Callable[[], bool], op: Optional[str] = None) -> bool:
        # N7, fix round 1: scoped on `sub`, like `_action` is, rather than "any pending abort". An
        # unscoped check here meant `request_abort` called with no operation in flight left
        # `abort_requested` set but `_aborting_ops` empty (nothing to `_finish_abort`), and every
        # `_printer_event` would refuse immediately until the next `select_destination` cleared the
        # flag -- an inconsistency `_action` never had, for no stated reason.
        if self._aborting(sub):
            return False
        p0 = self.printer.snapshot()
        w = self._arm(lambda e: e.source == "printer" and e.session == p0.session and e.seq > p0.seq
                      and e.kind in (kind, EventKind.ACTION_FAILED) and e.op_id == sub, timeout_s, sub)
        # Recorded at submission, matched by equality afterwards (R46), and carrying the session and
        # the submission index so neither an older session nor an earlier action of this operation can
        # be read as evidence about this one.
        self._register_submission(sub, op or sub, p0.session)
        r = issue(sub)
        if not getattr(r, "ok", False):
            w.cancel()
            return False
        self._settle(w)
        if self._aborting(sub) or w.result != "event" or w.event.kind != kind:
            return False
        return verify()

    def _action(self, name: str, head: str, op: str, issue: Callable[[str], object],
                sub: Optional[str] = None, timeout_s: Optional[float] = None) -> bool:
        """Run one printer action and wait for its completion event.

        The abort flag is checked BEFORE the action is issued and again AFTER it completes, because a
        vendor macro can take a long time and an abort that arrives during one must not be followed by
        the next action (R28, second detail). The adapter checks it too, right after `wait_moves()`
        returns, so an abort lands between the machine stopping and openACE issuing anything else.

        `sub` names the submission when one operation issues the same action more than once (the
        capture half-steps, `<op>:capture:<i>:ext`); by default it is `<op>:<name>`. The adapter's
        reason for a failure, when it gave one, is left in `last_action_reason`.
        """
        self.last_action_reason = ""
        self.last_action_data = {}
        if self._aborting(op):
            return False
        sub = sub or (op + ":" + name)
        p0 = self.printer.snapshot()
        w = self._arm(lambda e: e.source == "printer" and e.session == p0.session and e.seq > p0.seq
                      and e.kind in (EventKind.ACTION_DONE, EventKind.ACTION_FAILED) and e.op_id == sub and e.data.get("op") == name,
                      self.config.action_timeout_s if timeout_s is None else timeout_s, op)
        self._register_submission(sub, op, p0.session)   # op, session AND index, at submission (R46)
        r = issue(sub)
        if not getattr(r, "ok", False):
            w.cancel()
            self.last_action_reason = getattr(r, "reason", "") or "rejected"
            return False
        self._settle(w)
        if w.result == "event":
            self.last_action_data = dict(w.event.data)
            self.last_action_reason = str(w.event.data.get("reason", "") or "")
        else:
            self.last_action_reason = w.result or ""
        # An already-delivered completion does not bypass a pending abort (R38): the action finished,
        # but the operation it belonged to has been told to stop, and the next one must not be issued.
        if self._aborting(op):
            return False
        return w.result == "event" and w.event.kind == EventKind.ACTION_DONE

    def _motion(self, unit: FilamentUnit, slot: int, sub: str, issue: Callable[[str], object], timeout_s: float) -> bool:
        # N8, fix round 1: `_action` checks the abort flag before issuing; this did not, relying
        # entirely on `_settle` cancelling the waiter after the command had already gone to the unit.
        # Unreachable today -- the coordinator only yields to the reactor inside `_settle` and
        # `_heater_ready`, and both callers of `_motion` are immediately preceded by an abort-checked
        # step -- but the asymmetry is the kind that survives a refactor and then does not.
        if self._aborting(sub):
            self.last_motion_reason = "aborted"
            return False
        sess = unit.snapshot().session
        w = self._arm(lambda e: e.source == unit.unit_id and e.session == sess and e.op_id == sub
                      and e.kind in (EventKind.MOTION_DONE, EventKind.MOTION_FAULT), timeout_s, sub)
        r = issue(sub)
        if not getattr(r, "ok", False):
            w.cancel()
            self.last_motion_reason = r.reason if hasattr(r, "reason") else "rejected"
            return False
        self._settle(w)
        self.last_motion_reason = (w.event.data.get("reason", w.event.kind) if w.event else w.result)
        return w.result == "event" and w.event.kind == EventKind.MOTION_DONE

    def _heater_ready(self, head: str, target: float, sub: str) -> bool:
        """Wait for the head to reach `target`, and honour an abort while waiting (R45).

        Heating is where a tool change spends most of its time, so an abort that could not end this wait
        would take up to `heat_timeout_s` to be noticed. The heater is left at the operation's target --
        turning it off is a decision for the printer's own end/cancel policy, not for an abort -- but the
        operation fails here, at stage "heat", and its stop path still runs.
        """
        if self._aborting(sub):
            return False
        band = self.config.ready_band_c
        p0 = self.printer.snapshot()
        cur, tgt = p0.temps[head]
        if abs(cur - target) < band and abs(tgt - target) < band:
            return True
        w = self._arm(lambda e: e.source == "printer" and e.session == p0.session and e.seq > p0.seq
                      and e.kind == EventKind.HEATER_READY and e.data.get("head") == head
                      and abs(e.data.get("target", -1) - target) < 1.0, self.config.heat_timeout_s, sub)
        if abs(cur - target) >= band or abs(tgt - target) >= 1.0:
            if not self.printer.set_temp(head, target, sub).ok:
                w.cancel()
                return False
        while w.result is None:
            if self._aborting(sub):
                w.cancel()
                return False
            self.config.pump()
            if w.result == "cancelled":
                return False
            cur, tgt = self.printer.snapshot().temps[head]
            if abs(cur - target) < band and abs(tgt - target) < band:
                w.cancel()
                return not self._aborting(sub)     # readiness reached, but the operation is over
        if w.result != "event" or self._aborting(sub):
            return False
        cur, tgt = self.printer.snapshot().temps[head]
        return abs(cur - target) < band and abs(tgt - target) < band

    def _confirmed_stop(self, unit: FilamentUnit, slot: int, sub: str, assist: bool = False) -> bool:
        """Issue stop (or assist-off) and require the driver's correlated evidence that it took effect.

        The ONLY thing that confirms a stop is a MOTION_STOPPED event for THIS stop command, which the
        driver emits from a per-slot status sample taken after the command's own completion barrier
        (phase-3 R4/R20). The snapshot fallback this used to accept -- "the unit's sequence advanced and
        the slot does not look busy" -- is gone: the unit's sequence advances for every observation,
        including one already in flight when the stop was sent and one about a different slot, so it
        could confirm a stop that nothing had answered. Anything else records stop_pending.
        """
        # The driver's MOTION_STOPPED sample occasionally misses the confirmation window after a
        # move that has already completed (live 2026-09-19: back-off, edge feed and capture all
        # tripped on it). One fresh stop command and window are tried before recording an
        # unresolved stop. No filament motion is issued by a retry.
        session = unit.snapshot().session
        for attempt in range(2):
            token = sub if attempt == 0 else sub + ":retry"
            s0 = unit.snapshot()
            if not s0.connected or s0.session != session:
                break
            w = self._arm(lambda e, token=token: e.source == unit.unit_id and e.session == s0.session
                          and e.seq > s0.seq and e.kind == EventKind.MOTION_STOPPED and e.op_id == token,
                          self.config.stop_confirm_s, token)
            r = unit.assist(slot, False, token) if assist else unit.stop(slot, token)
            if not r.ok:
                w.cancel()
                break
            self._settle(w)
            if w.result == "event":
                return True
            # Live 2026-09-20 (in-print capture): both windows missed the MOTION_STOPPED event while
            # the driver's own stop guard had already confirmed the stop from guarded idle samples.
            # The driver's evidence is the same evidence the event carries; a missed window must not
            # halt a print (operator rule). This is never a snapshot guess: it is the driver's record
            # of THIS stop command.
            diag = getattr(unit, "stop_delivery_diagnostics", None)
            live = unit.snapshot()
            if diag is not None and live.connected and live.session == session:
                try:
                    state = str((diag(slot, token) or {}).get("state", ""))
                except Exception:
                    state = ""
                if state.startswith("confirmed"):
                    return True
        self.stop_pending[unit.unit_id] = True
        return False

    def _assist_expire(self, token) -> None:
        unit_id, slot, op = token
        if self._assist_tokens.get((unit_id, slot)) != op:
            return                                   # a later operation owns this slot now, or it already finished
        self._assist_tokens.pop((unit_id, slot), None)
        unit = self.units[unit_id]
        if unit.snapshot().slots[slot].motion != "assisting":
            return
        # The host bound fired: stop assist with confirmation. Unconfirmed -> the owning operation must fail.
        if not self._confirmed_stop(unit, slot, op + ":assist_expire", assist=True):
            self._assist_failed[op] = "feed assist on %s:%d did not stop within %.0fs" % (unit_id, slot, self.config.assist_max_s)
        else:
            self._assist_failed[op] = "feed assist on %s:%d exceeded its %.0fs bound and was stopped" % (unit_id, slot, self.config.assist_max_s)

    def request_abort(self, reason: str) -> None:
        """Ask the running operation to stop, from a reactor callback (R28-amended).

        Two things happen immediately, because both are cheap and both are about NOT starting new
        motion: the flag goes up, and every request this operation has QUEUED BUT NOT YET WRITTEN is
        invalidated. A feed still sitting behind a blocked writer would otherwise be written after the
        abort and start the unit moving again. What the flag does not do is decide the outcome: the
        operation sees it at its next check and goes through its own abort path, which stops what can be
        stopped and keeps reservations while a stop is unresolved.
        """
        reaches = set(self._head_for_op) | set(self._op_slots)
        if self._preparing_select is not None:
            reaches.add(self._preparing_select)
        if not reaches:
            # Nothing was in flight, so there is nothing to abort and nothing that will ever clear the
            # flag: `_finish_abort` only runs when an aborted operation reaches its terminal state, and
            # the only other thing that clears it is the NEXT selection (I6). Latching here left the
            # printer adapter's unscoped `abort_check` refusing every action in between, and status
            # reporting an abort in progress when none was.
            self.abort_requested = ""
            self._aborting_ops = set()
            logging.info("openace: abort requested (%s) with no operation in flight; nothing to reach",
                         reason or "abort requested")
            return
        self.abort_requested = reason or "abort requested"
        self._aborting_ops = reaches
        for op_id, slots in list(self._op_slots.items()):
            for unit_id, _slot in slots:
                cancel = getattr(self.units.get(unit_id), "cancel_pending", None)
                if cancel is not None:
                    cancel(op_id)

    def _aborting(self, op_id: Optional[str] = None) -> str:
        """The abort reason, when it applies to this operation (R37).

        With no operation named, any pending abort counts -- that is the between-actions check. With one
        named, only an abort aimed at THAT operation counts, so the abort's own stop confirmation and a
        later `OPENACE_RECOVER` can still wait for the evidence they exist to collect.
        """
        if not self.abort_requested:
            return ""
        if op_id is None:
            return self.abort_requested
        return self.abort_requested if self._owns(op_id) else ""

    def _owns(self, op_id: str) -> bool:
        return any(op_id == op or op_id.startswith(op + ":") for op in self._aborting_ops)

    def has_aborting_operations(self) -> bool:
        """Whether any operation is currently scoped by a raised abort (R37): the public form of
        `_aborting_ops`, for a caller (the binding's `abort_operation`) that needs to know whether an
        abort actually reached something without reaching into the coordinator's own bookkeeping."""
        return bool(self._aborting_ops)

    def _finish_abort(self, op_id: str) -> None:
        """The aborted operation reached its terminal state: the flag clears with it, not later (R37)."""
        self._aborting_ops.discard(op_id)
        if not self._aborting_ops:
            self.abort_requested = ""

    def _fail(self, stage: str, reason: str, op: str, head: str) -> Outcome:
        # `abort` hands back the reason as reported: a sensor restore that failed on the way out is
        # appended to it (R-runout), never raised over the original failure.
        return Outcome(False, stage, self.abort(op, reason, head), op)

    def _op(self, kind: str) -> str:
        return "%s-%d" % (kind, next(self._ids))
