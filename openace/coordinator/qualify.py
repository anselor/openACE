"""Capture qualification: a staged, operator-driven workflow (plan 2026-09-18, `OPENACE_QUALIFY`).

The `capture:<head>:<step>` token gates every sensor-guided load, and the supervised qualification
that earns it needs a way to command SINGLE bounded steps under a person's eyes. This mixin is that
way. It reuses the selection flow's primitives -- `select_head` through the motion executor and
`_action`, the head-scoped sensor quiet, `_motion`, `_confirmed_stop` -- and none of its conclusions:
nothing here writes `verified_actions`, records a head as `loaded` or declares success. Every stage
reports what it COMMANDED, never what happened physically (the ACE 2 has a buffer openACE cannot
read, so a bounded feed reports done whether the length was fed or the feeder rested on the buffer).

The one transition table lives in the plan; the rules that shape this file:

  * **One trial at a time, bound by id.** `begin` allocates `n` (monotonic per coordinator) and
    FREEZES the destination, the unit's session and identity key, the filament identity (material,
    nozzle temperature) and the head's capture numbers. Every later stage names `TRIAL=n`; a stale
    or unknown id is refused even when unit and slot match a newer trial.
  * **Guards split by what they protect.** G-move (`begin`, `advance`, `pair`, `cleanup`) blocks new
    filament motion; G-escape (`stop`, `abort`) is NEVER blocked by it; G-assess (`resolve`) moves
    nothing and refuses only while an obligation is outstanding. The binding adds the motion gate
    and the print-lifecycle guard to G-move stages only.
  * **C1 revalidation before the first move of every motion stage** (`revalidate`): destination
    still wired to the frozen head, identity unchanged, active extruder, mounted by the full
    predicate, toolhead at the park target, and -- before any extruder move -- the temperature
    OBSERVED ready (`temp_observed_ready`, which never calls `set_temp`). A refusal names what
    changed and moves the trial to `stopped`; it never repositions, reheats or continues.
  * **The qualification owns its terminal behaviour.** A failed half-step calls the shared stop and
    uncertainty bookkeeping (`_confirmed_stop`, `stop_pending`, `_unresolved`, `_motion_uncertain`)
    but never `_fail`'s release-and-end path: reservations and the binding's `operation` stay held,
    the submitted length is recorded as an `uncertain` attempt, and the trial is `stopped`. After an
    uncertain attempt only `stop` and `abort` are accepted; the way out is `OPENACE_RECOVER`.
  * **Recovery, one outcome.** An open trial is reported as a question and left alone. A trial that
    is `stopped` with uncertainty or `aborted` has its obligations resolved exactly as a failed
    selection would, and is then CLOSED: reservations released, head `unknown`. There is no
    continuation of a recovered trial.
  * **The head is `unknown` from `begin` until `resolve`, always.** Cleanup's fresh inlet reading is
    stored on the trial and reported; it is never turned into a head state by the command.

Op ids are `qualify#<n>:<stage>:<k>` for a stage invocation and `...:ace` / `...:ext` for its
half-steps; `k` is never reused within a trial. Reservations, the sensor quiet of `begin` and the
binding's `operation` are held under the trial's own id, `qualify#<n>`; the in-flight registration
(`_head_for_op`, `_op_slots`, printer submissions) is under the STAGE id, so an external abort
reaches a running stage while the shared `abort()` path can never release the trial's reservations.
"""
import itertools
import math
from dataclasses import dataclass, field
from typing import Dict, List, Optional

from ..interfaces.types import EventKind
from ..interfaces.types import slot_presence_refusal
from ..model.lane_data import identity_key
from ..model.loaded import Evidence, HeadLoad
from ..model.topology import Destination
from .recovery import RecoveryMixin, RecoveryReport
from .reservations import unit_keys
from .operations import Commit

STAGES = ("rollback_begin", "rollback_pull", "rollback_end", "unload_begin", "unload_pair", "unload_finish", "unload_more", "begin", "clear", "advance", "pair", "resume", "assist_begin", "assist_pull", "assist_end", "stop", "cleanup", "resolve", "abort")
MOVE_STAGES = ("rollback_begin", "rollback_pull", "unload_begin", "unload_pair", "unload_finish", "unload_more", "begin", "clear", "advance", "pair", "resume", "assist_begin", "assist_pull", "cleanup")      # G-move: new filament motion
ESCAPE_STAGES = ("stop", "abort")                          # G-escape: never blocked by G-move
ASSESS_STAGES = ("resolve",)                               # G-assess: nothing moves
OPEN_STATES = ("rollback_assisting", "reverse_ready", "staged", "positioned", "pair_pending", "paired", "assisting", "stopped", "cleaned")
# What may follow each state, for recovery's question and for the stage refusals.
NEXT_STAGES = {
    "rollback_assisting": ("rollback_pull MM= CONFIRM=1", "rollback_end", "stop", "abort"),
    "reverse_ready": ("rollback_begin CONFIRM=1", "unload_pair MM=", "unload_finish CONFIRM=1", "stop", "abort"),
    "staged": ("advance", "stop", "abort"),
    "positioned": ("advance", "pair", "stop", "abort"),
    "pair_pending": ("resume", "stop", "abort"),
    "paired": ("assist_begin", "stop", "abort"),
    "assisting": ("assist_pull MM=100", "assist_end", "stop", "abort"),
    "stopped": ("cleanup CONFIRM=1", "stop", "abort"),
    "cleaned": ("resolve CONFIRM=1 RESULT=<clear|filament>", "abort"),
}
CLEANUP_EXTRA_MM = 5          # the extruder retract is `extruder_mm + 5`
RESULTS = ("clear", "filament")


@dataclass(frozen=True)
class QualifyOutcome:
    ok: bool
    stage: str            # the stage that was asked for
    reason: str
    op_id: str
    trial: Optional[int]  # the trial the call was about, when it was about one
    state: str            # the trial's state after the call ("none" when there is no trial)


@dataclass
class Trial:
    id: int
    op: str
    destination: Destination
    unit_session: int
    unit_identity: str
    material: str
    nozzle_temp: float
    capture_mm: int
    capture_step_mm: int
    edge_feed_bound_mm: int
    reverse_temp: Optional[float] = None
    reverse_limit: int = 0
    ace_limit: int = 200
    entry_inlet: Optional[bool] = None
    pending_half: Optional[Dict] = None
    printer_session: int = 0
    state: str = "begin"
    attempted: List[Dict] = field(default_factory=list)
    ace_positioning_mm: int = 0
    extruder_mm: int = 0
    clear_mm: int = 0
    assist_test: bool = False
    assist_pull_mm: int = 0
    rollback_edge: bool = False
    rollback_sensor_seq: int = 0
    inlet_after_cleanup: Optional[bool] = None
    note: str = ""
    stage_ops: List[str] = field(default_factory=list)
    _k = None

    def __post_init__(self):
        self._k = itertools.count(1)

    @property
    def head(self) -> str:
        return self.destination.head

    @property
    def unit(self) -> str:
        return self.destination.unit

    @property
    def slot(self) -> int:
        return self.destination.slot

    @property
    def open(self) -> bool:
        return self.state in OPEN_STATES

    @property
    def held(self) -> bool:
        """Whether the trial still holds its reservations: every state but `closed`."""
        return self.state != "closed"

    @property
    def uncertain(self) -> bool:
        return any(a["outcome"] == "uncertain" for a in self.attempted)

    def owns(self, op_id: str) -> bool:
        return op_id == self.op or op_id.startswith(self.op + ":")

    def next_op(self, stage: str) -> str:
        op = "%s:%s:%d" % (self.op, stage, next(self._k))
        self.stage_ops.append(op)
        return op

    def attempt(self, sub: str, motor: str, mm: int, kind: str) -> Dict:
        """Record a PROVISIONAL attempt, `uncertain`, BEFORE the primitive is invoked:
        a primitive that submits and then raises leaves the entry exactly as it is, so the length is
        counted and only stop/abort are accepted. `settle` downgrades it to `done` on a confirmed
        completion; `drop` removes it only when nothing was submitted."""
        entry = {"id": sub, "motor": motor, "mm": mm, "outcome": "uncertain", "kind": kind}
        self.attempted.append(entry)
        if kind == "step":
            if motor == "ace":
                self.ace_positioning_mm += mm
            else:
                self.extruder_mm += mm
        return entry

    @staticmethod
    def settle(entry: Dict) -> None:
        entry["outcome"] = "done"

    def drop(self, entry: Dict) -> None:
        self.attempted.remove(entry)
        if entry["kind"] == "step":
            if entry["motor"] == "ace":
                self.ace_positioning_mm -= entry["mm"]
            else:
                self.extruder_mm -= entry["mm"]


class ThermalRefusal(str):
    """Typed observation-only temperature refusal; all other guard failures stop."""


class _ThermalPause(Exception):
    pass


class _Halt(Exception):
    """A stage cannot continue. `ace_stop` says whether an ACE stop must be issued on the way out
    (a command was submitted to the unit in this stage, or the refusal came mid-stage)."""

    def __init__(self, reason: str, ace_stop: bool) -> None:
        Exception.__init__(self, reason)
        self.reason = reason
        self.ace_stop = ace_stop


class QualifyMixin:
    def _init_qualify(self) -> None:
        self._qualify_ids = itertools.count(1)
        self.printer.subscribe(self._rollback_sensor_event)
        self._trial = None  # type: Optional[Trial]   # the current trial, or the last one closed

    # ------------------------------------------------------------------ status (C4)
    def qualification_status(self) -> dict:
        t = self._trial
        if t is None:
            return {"trial": None, "open": False, "stage": "none", "unit": None, "slot": None, "head": None,
                    "frozen": {}, "edge_feed_bound_mm": self.config.feed_to_sensor_mm,
                    "ace_positioning_mm": 0, "extruder_mm": 0, "attempted": [],
                    "inlet_after_cleanup": None, "note": ""}
        return {"trial": t.id, "open": t.open, "stage": t.state, "unit": t.unit, "slot": t.slot,
                "head": t.head, "mode": "reverse" if t.reverse_temp is not None else "forward",
                "reverse_temp": t.reverse_temp, "reverse_limit": t.reverse_limit,
                "reverse_totals": self._reverse_totals(t),
                "allowed_stages": self._next_stages(t), "entry_inlet": t.entry_inlet,
                "extra_ace_budget": self._more_budget(t), "pending_half": dict(t.pending_half) if t.pending_half else None,
                "finish_commanded_mm": sum(a["mm"] for a in t.attempted if a["kind"] == "reverse_finish"),
                "frozen": {"material": t.material, "nozzle_temp": t.nozzle_temp, "capture_mm": t.capture_mm,
                           "capture_step_mm": t.capture_step_mm, "unit_session": t.unit_session},
                "edge_feed_bound_mm": t.edge_feed_bound_mm, "ace_positioning_mm": t.ace_positioning_mm,
                "extruder_mm": t.extruder_mm, "assist_pull_mm": t.assist_pull_mm,
                "rollback_mm": self._rollback_total(t), "rollback_inlet_clear": t.rollback_edge,
                "assist_test": t.assist_test, "clear_mm": t.clear_mm, "attempted": [dict(a) for a in t.attempted],
                "inlet_after_cleanup": t.inlet_after_cleanup, "note": t.note}

    def current_trial(self) -> Optional[Trial]:
        """The trial that still holds resources (open, `stopped` or `aborted`), or None."""
        t = self._trial
        return t if t is not None and t.held else None

    # ------------------------------------------------------------------ entry point
    def qualify(self, stage: str, unit: Optional[str] = None, slot: Optional[int] = None,
                trial: Optional[int] = None, mm: Optional[int] = None, confirm: bool = False,
                result: Optional[str] = None, temp=None, limit=None, ace_limit=200) -> QualifyOutcome:
        """The grammar's dispatcher: one call per `OPENACE_QUALIFY` line."""
        if stage in ("rollback_begin", "rollback_pull", "rollback_end"):
            return self.qualify_rollback(stage, trial, mm, confirm)
        if stage == "unload_begin":
            if not confirm or not isinstance(temp, (int, float)) or isinstance(temp, bool) or not math.isfinite(temp):
                return QualifyOutcome(False, stage, "unload_begin requires CONFIRM=1 and finite TEMP",
                                      "qualify:unload_begin", None, self._state_name())
            if not self._whole(limit) or not 1 <= limit <= 200:
                return QualifyOutcome(False, stage, "LIMIT must be a whole number in 1..200",
                                      "qualify:unload_begin", None, self._state_name())
            if not self._whole(ace_limit) or not 1 <= ace_limit <= 1000:
                return QualifyOutcome(False, stage, "ACE_LIMIT must be a whole number in 1..1000",
                                      "qualify:unload_begin", None, self._state_name())
            return self.qualify_begin(unit, slot, reverse=(temp, limit, ace_limit))
        if stage in ("unload_pair", "unload_finish", "unload_more"):
            return self.qualify_reverse(stage, trial, mm, confirm)
        if stage == "begin":
            return self.qualify_begin(unit, slot)
        if stage == "clear":
            if not confirm or not self._whole(mm) or not 1 <= mm <= 40:
                return QualifyOutcome(False, "clear", "clear requires CONFIRM=1 and MM in 1..40",
                                      "qualify:clear", None, self._state_name())
            return self.qualify_begin(unit, slot, clear_mm=mm)
        if stage in ("assist_begin", "assist_pull", "assist_end"):
            return self.qualify_assist(stage, trial, mm)
        if stage == "advance":
            return self.qualify_advance(trial, mm)
        if stage == "resume":
            if mm is not None:
                return self._refused(stage, self._trial, "resume accepts no MM")
            return self.qualify_resume(trial)
        if stage == "pair":
            return self.qualify_pair(trial, mm)
        if stage == "stop":
            return self.qualify_stop(trial)
        if stage == "cleanup":
            return self.qualify_cleanup(trial, confirm)
        if stage == "resolve":
            return self.qualify_resolve(trial, confirm, result)
        if stage == "abort":
            return self.qualify_abort(trial)
        return QualifyOutcome(False, str(stage), "STAGE must be one of %s" % ", ".join(STAGES), "qualify",
                              None, self._state_name())

    # ------------------------------------------------------------------ begin
    def qualify_begin(self, unit_id: Optional[str], slot: Optional[int], clear_mm=0, reverse=None) -> QualifyOutcome:
        refuse = lambda why: QualifyOutcome(False, "begin", why, "qualify:begin", None, self._state_name())  # noqa: E731
        cur = self.current_trial()
        if cur is not None:
            return refuse("qualification trial %d is %s; it must end (%s) before a new begin"
                          % (cur.id, cur.state, self._ways_out(cur)))
        if self.operation_manager.has_workflows():
            return refuse("an operation is in flight (%s); wait for it to finish"
                          % ", ".join(sorted(self.operation_manager.abort_scope_ids())))
        if unit_id not in self.units:
            return refuse("no unit %r is configured" % (unit_id,))
        if not self._whole(slot) or slot < 0:
            return refuse("SLOT must be a whole number, not %r" % (slot,))
        head = self.topology.head_for_slot(unit_id, slot)
        if head is None:
            return refuse("no tool uses %s:%d, so it reaches no known head; define a tool for it first" % (unit_id, slot))
        d = Destination(head, unit_id, slot)
        unit = self.units[unit_id]
        usnap = unit.snapshot()
        if not usnap.connected:
            return refuse("unit %s is not connected" % unit_id)
        why = self._unit_stop_refusal(unit_id)
        if why:
            return refuse(why)
        presence_error = slot_presence_refusal(unit_id, slot, usnap.slots)
        if presence_error:
            return refuse(presence_error)
        load = self.loaded.get(head)
        entry_inlet = None
        if clear_mm or reverse is not None:
            caps = self.printer.capabilities().heads[head]
            entry_inlet = self._presence(head, caps) if caps.toolhead_sensor else None
            if reverse is not None:
                if load.state != "unknown" or entry_inlet is None:
                    return refuse("unload_begin requires an unknown head and available qualified inlet reading")
            elif load.state != "unknown" or entry_inlet is not True:
                return refuse("clear requires an unknown head with a qualified inlet reading present")
        elif not load.verified_empty:
            return refuse("head %s is %s (%s), not verified empty; run OPENACE_RECOVER and confirm it is "
                          "empty before qualifying" % (head, load.state, load.evidence.value))
        caps = self.printer.capabilities().heads[head]
        ident = self.identities.get(identity_key(d))
        target = float(ident.nozzle_temp) if ident is not None and ident.nozzle_temp else 0.0
        problems = self._preflight_qualify(head, caps, target if reverse is None else reverse[0])
        if reverse is not None:
            preflight = getattr(self.printer, "preflight_reverse", None)
            if preflight is None:
                problems.append("adapter has no preflight_reverse")
            else:
                envelope, errors = preflight(head, reverse[0])
                problems += list(errors)
                if reverse[1] > envelope:
                    problems.append("LIMIT exceeds reverse envelope %s mm (no tip-shaping credit)" % envelope)
            if ident is None or not ident.material or target <= 0:
                problems.append("reverse trial requires configured filament identity")
        if problems:
            return refuse("preflight: " + "; ".join(problems))
        keys = ["head:%s" % head, "printer:motion"] + unit_keys(unit_id, slot, unit.capabilities())
        owner = self.buffer_owners.get(head) if reverse is not None else None
        if owner is not None and (owner.destination != d or owner.state != "enabled"
                                  or owner.session != usnap.session):
            return refuse("assist owner is not a known enabled owner of this source")
        if reverse is not None:
            for entry in usnap.slots:
                if not entry.known_idle and not (owner is not None and entry.index == slot
                                                  and entry.motion == "assisting"):
                    return refuse("unit slot %s has unknown or unowned motion; recover first" % entry.index)
        busy = [(k, self.operation_manager.holder(k)) for k in keys
                if self.operation_manager.holder(k) not in (None, owner.owner_id if owner else None)]
        if busy:
            return refuse("resources busy: %s" % ", ".join("%s (%s)" % b for b in busy))
        if reverse is None and not self._reconcile_buffer_unit(unit_id):
            return refuse("buffer assist could not be reconciled; run OPENACE_RECOVER")
        n = next(self._qualify_ids)
        trial = Trial(n, "qualify#%d" % n, d, usnap.session, self._unit_identity(unit),
                      ident.material if ident is not None else "", target,
                      int(caps.capture_mm), int(caps.capture_step_mm), int(self.config.feed_to_sensor_mm))
        trial.printer_session = self.printer.snapshot().session
        if reverse is not None:
            trial.reverse_temp, trial.reverse_limit, trial.ace_limit = reverse
            trial.entry_inlet = entry_inlet
        acquire_keys = [k for k in keys if self.operation_manager.holder(k) is None]
        trial_operation = self.operation_manager.open_trial(
            trial.op, head, "qualification-trial", acquire_keys)
        if trial_operation is None:        # checked above; all-or-nothing anyway
            return refuse("resources busy")
        self._trial = trial
        # The head is `unknown` from here until `resolve`, whatever the inlet says in between.
        self.loaded.mark_unknown(head)
        self._head_tool.pop(head, None)
        if reverse is not None:
            return self._run_stage(trial, "unload_begin", self._reverse_begin_body, keys)
        if clear_mm:
            trial.clear_mm = clear_mm
            return self._run_stage(trial, "clear", self._cleanup_body, unit)
        return self._run_stage(trial, "begin", self._begin_body, unit, target)

    def _begin_body(self, trial: Trial, op: str, unit, target: float) -> None:
        head, slot = trial.head, trial.slot
        snap = self.printer.snapshot()
        if snap.active_head != head:
            if not self.motion_executor.printer_event(
                    EventKind.HEAD_SELECTED, op + ":select", self.config.select_timeout_s,
                    lambda sub: self.printer.select_head(head, sub),
                    verify=lambda: self.printer.snapshot().active_head == head,
                    operation_id=op).ok:
                raise _Halt("head %s selection failed" % head, False)
        elif not snap.mounted.get(head, False):
            raise _Halt("head %s is already the active extruder but the printer does not report it "
                        "mounted: %s" % (head, self._mount_evidence(head)), False)
        park = self._action("park", head, op, lambda sub: self.printer.park(head, sub))
        if not park.ok:
            why = park.reason
            raise _Halt("park did not complete%s" % (": %s" % why if why else ""), False)
        quiet_problem = self.operation_manager.handle(trial.op).quiet_sensor(head)
        if quiet_problem:
            raise _Halt(quiet_problem, False)
        if target:
            r = self.printer.set_temp(head, target, op + ":heat")   # non-blocking; readiness is OBSERVED later
            if not r.ok:
                raise _Halt("set_temp rejected: %s" % r.reason, False)
        why = self.revalidate(trial, op, need_temp=False)
        if why:
            raise _Halt("revalidation refused before the edge feed: %s" % why, False)
        self.operation_manager.handle(op).track_slot(trial.unit, slot)
        result = self._edge_feed( trial.destination, op,
                           on_attempt=lambda sub, mm: trial.attempt(sub, "ace", mm, "edge"),
                           on_done=trial.settle, on_rejected=trial.drop)
        if not result.ok:
            raise _Halt(result.reason, any(a.outcome != "rejected" for a in result.attempts))
        trial.state = "staged"
        trial.note = ("staged: edge feed commanded up to %d mm and stopped on the inlet sensor; head %s "
                      "heating to %.0f (observed, never waited on)" % (trial.edge_feed_bound_mm, head, target))

    # ------------------------------------------------------------------ supervised rollback assist
    @staticmethod
    def _rollback_total(trial):
        return sum(a["mm"] for a in trial.attempted if a["kind"] == "rollback_pull")

    def qualify_rollback(self, stage, trial_id, mm, confirm):
        states = ("reverse_ready",) if stage == "rollback_begin" else ("rollback_assisting",)
        trial, why = self._bind(stage, trial_id, states)
        if why:
            return why
        if stage == "rollback_end":
            return self.qualify_stop(trial_id)  # stopping is never gated by heat/mount/lifecycle
        if not confirm:
            return self._refused(stage, trial, "CONFIRM=1 must attest strand held in the gears and observed compliance")
        if trial.reverse_temp is None or trial.entry_inlet is not True:
            return self._refused(stage, trial, "rollback assist requires a present-inlet unload_begin, never a free-strand entry")
        unit = self.units[trial.unit]
        if not unit.capabilities().assist.rollback:
            return self._refused(stage, trial, "unit has no rollback assist capability")
        why = self._move_guard(trial)
        if why:
            return self._refused(stage, trial, why)
        if stage == "rollback_pull":
            total = self._rollback_total(trial)
            if not self._whole(mm) or not 1 <= mm <= min(5, trial.capture_step_mm):
                return self._refused(stage, trial, "rollback_pull MM must be integer 1..min(5,capture_step_mm)")
            if total == 0 and mm != 1:
                return self._refused(stage, trial, "first rollback pull must be MM=1")
            used = total + self._reverse_totals(trial)["ext"]
            if used + mm > trial.reverse_limit:
                return self._refused(stage, trial, "rollback pull would exceed frozen LIMIT (all attempted reverse steps count)")
        return self._run_stage(trial, stage, self._rollback_body, stage, mm)

    def _rollback_body(self, trial, op, stage, mm):
        why = self.revalidate(trial, op, need_temp=stage == "rollback_pull")
        if why:
            raise _Halt(why, False)
        caps = self.printer.capabilities().heads[trial.head]
        if trial.rollback_edge or self._presence(trial.head, caps) is not True:
            raise _Halt("rollback assist requires a fresh present inlet and strand held in the gears", False)
        if stage == "rollback_begin":
            # Quiet only this head, retaining the inlet event path used to stop reverse assist.
            why = self.operation_manager.handle(trial.op).quiet_sensor(trial.head)
            if why:
                raise _Halt(why, False)
            trial.rollback_sensor_seq = self.printer.snapshot().seq
            why = self._start_buffer(trial.destination, op, qualification=True, direction="rollback")
            if why:
                raise _Halt(why, True)
            if trial.rollback_edge or self._presence(trial.head, caps) is not True:
                raise _Halt("inlet cleared while rollback assist was arming; stop and assess", False)
            trial.state = "rollback_assisting"
            trial.note = "rollback assist armed without a length bound; strand must stay held; observe idle then rollback_pull MM=1 CONFIRM=1"
            return
        owner = self.buffer_owners.get(trial.head)
        if owner is None or owner.state != "enabled" or owner.direction != "rollback":
            raise _Halt("rollback assist ownership is unavailable", False)
        self._extruder_step(trial, op, mm, "retract",
                            lambda sub: self.printer.retract(trial.head, mm, sub), kind="rollback_pull")
        # Every supervised pull stops assist, including when the inlet edge stopped it earlier.
        if not self._stop_buffer(trial.head):
            raise _Halt("rollback assist stop unconfirmed", False)
        trial.inlet_after_cleanup = self._presence(trial.head, caps)
        if trial.inlet_after_cleanup is None:
            raise _Halt("inlet reading unavailable after rollback pull", False)
        trial.state = "cleaned" if trial.inlet_after_cleanup is False else "reverse_ready"
        trial.note = ("commanded rollback-assisted extruder total %d mm; assist confirmed off; inlet %s; "
                      "physical take-up and hub position require operator assessment" %
                      (self._rollback_total(trial), trial.inlet_after_cleanup))

    def _rollback_sensor_event(self, ev):
        trial = self.current_trial()
        if trial is None or ev.source != "printer" or ev.session != trial.printer_session \
                or ev.seq <= trial.rollback_sensor_seq or ev.kind != EventKind.SENSOR_CHANGED \
                or ev.data.get("head") != trial.head or ev.data.get("present") is not False:
            return
        owner = self.buffer_owners.get(trial.head)
        if owner is None or owner.direction != "rollback" or trial.rollback_edge:
            return
        if self._presence(trial.head, self.printer.capabilities().heads[trial.head]) is not False:
            return
        trial.rollback_edge = True
        owner.edge_stop_issued = True
        # Immediate, non-waiting safety stop from the sensor callback. The stage/escape path does
        # the barrier and confirmed-stop wait; never wait recursively inside an MCU edge callback.
        try:
            self.units[trial.unit].cancel_pending(owner.owner_id)
            ticket = self.motion_executor.begin_stop(
                self.units[trial.unit], trial.slot, trial.next_op("rollback-edge"),
                timeout_s=self.config.stop_confirm_s)
            self._edge_stops = getattr(self, '_edge_stops', {})
            self._edge_stops[owner.owner_id] = ticket
            if not ticket.accepted:
                self._buffer_fault(owner, "rollback inlet edge stop refused; confirmation required")
        except Exception:
            self._buffer_fault(owner, "rollback inlet edge stop raised; confirmation required")

    # ------------------------------------------------------------------ advance / pair
    def qualify_advance(self, trial_id, mm) -> QualifyOutcome:
        trial, why = self._bind("advance", trial_id, ("staged", "positioned"))
        if why:
            return why
        why = self._move_guard(trial) or self._step_guard(trial, mm)
        if why:
            return self._refused("advance", trial, why)
        unit = self.units[trial.unit]
        return self._run_stage(trial, "advance", self._advance_body, unit, int(mm))

    def _advance_body(self, trial: Trial, op: str, unit, mm: int) -> None:
        why = self.revalidate(trial, op, need_temp=False)
        if why:
            raise _Halt("revalidation refused: %s" % why, False)
        self._ace_step(trial, op, unit, mm)
        trial.state = "positioned"
        trial.note = "positioned: ACE commanded %d mm (%d of %d mm positioning commanded so far)" \
            % (mm, trial.ace_positioning_mm, trial.capture_mm)

    def qualify_pair(self, trial_id, mm) -> QualifyOutcome:
        trial, why = self._bind("pair", trial_id, ("positioned",))
        if why:
            return why
        why = self._move_guard(trial) or self._step_guard(trial, mm)
        if why:
            return self._refused("pair", trial, why)
        unit = self.units[trial.unit]
        return self._run_stage(trial, "pair", self._pair_body, unit, int(mm))

    def _pair_body(self, trial: Trial, op: str, unit, mm: int) -> None:
        why = self.revalidate(trial, op, need_temp=True)
        if isinstance(why, ThermalRefusal):
            raise _ThermalPause(str(why))
        if why:
            raise _Halt("revalidation refused: %s" % why, False)
        self._ace_step(trial, op, unit, mm)
        trial.pending_half = {"mm": mm, "ace_submission": op + ":ace", "stage_op": op}
        trial.state = "pair_pending"
        self._resume_body(trial, op)

    def qualify_resume(self, trial_id):
        trial, why = self._bind("resume", trial_id, ("pair_pending",))
        if why:
            return why
        why = self._move_guard(trial)
        if why:
            op = trial.next_op("resume")
            return self._halt(trial, op, "resume", why, True)
        return self._run_stage(trial, "resume", self._resume_body)

    def _resume_body(self, trial, op):
        why = self.revalidate(trial, op, need_temp=True)
        if isinstance(why, ThermalRefusal):
            raise _ThermalPause(str(why))
        if why:
            raise _Halt("revalidation before pending extruder half refused: %s" % why, False)
        mm = trial.pending_half["mm"]
        self._extruder_step(trial, op, mm, "extrude", lambda sub: self.printer.extrude(trial.head, mm, sub))
        trial.pending_half = None
        trial.state = "paired"
        trial.note = "paired: ACE and extruder each commanded %d mm; physical compliance is operator evidence" % mm

    def qualify_assist(self, stage, trial_id, mm):
        states = ("paired",) if stage == "assist_begin" else ("assisting",)
        trial, why = self._bind(stage, trial_id, states)
        if why:
            return why
        if stage == "assist_end":
            return self.qualify_stop(trial_id)
        why = self._move_guard(trial)
        if why:
            return self._refused(stage, trial, why)
        caps = self.printer.capabilities().heads[trial.head]
        if caps.capture_step_mm < trial.capture_step_mm:
            return self._refused(stage, trial, "capture qualification is required before assist trials")
        if stage == "assist_pull" and (not self._whole(mm) or not 1 <= mm <= 100):
            return self._refused(stage, trial, "assist_pull MM must be a whole number in 1..100")
        return self._run_stage(trial, stage, self._assist_body, stage, mm)

    def _assist_body(self, trial, op, stage, mm):
        why = self.revalidate(trial, op, need_temp=stage == "assist_pull")
        if why:
            raise _Halt(why, False)
        if stage == "assist_begin":
            if not self._buffer_required(trial.destination):
                raise _Halt("buffer assist qualification is ACE2 only", False)
            trial.assist_test = True
            why = self._start_buffer(trial.destination, op, qualification=True)
            if why:
                raise _Halt(why, True)
        else:
            owner = self.buffer_owners.get(trial.head)
            if owner is None or owner.state != "enabled":
                raise _Halt("assist is not enabled", False)
            pull = getattr(self.printer, "assist_pull", None)
            if pull is None:
                raise _Halt("printer adapter has no assist_pull", False)
            try:
                self._extruder_step(trial, op, mm, "assist_pull",
                                    lambda sub: pull(trial.head, mm, sub), kind="assist_pull")
            finally:
                trial.assist_pull_mm = sum(a["mm"] for a in trial.attempted
                                           if a["kind"] == "assist_pull")
        trial.state = "assisting"
        trial.note = ("buffer assist enabled (no length bound); commanded assisted pull total %d mm; "
                      "observe buffer/nozzle; assist_end or stop to stop, abort/recover to close"
                      % trial.assist_pull_mm)

    def _step_guard(self, trial: Trial, mm) -> str:
        if not self._whole(mm) or not 1 <= mm <= trial.capture_step_mm:
            return "MM must be a whole number of millimetres in 1..%d (the frozen capture_step_mm), not %r" \
                % (trial.capture_step_mm, mm)
        if trial.ace_positioning_mm + mm > trial.capture_mm:
            return ("%d mm commanded so far + %d would exceed the frozen capture_mm %d (uncertain attempts "
                    "count)" % (trial.ace_positioning_mm, mm, trial.capture_mm))
        return ""

    def _ace_step(self, trial: Trial, op: str, unit, mm: int) -> None:
        """One bounded ACE feed of `mm`, then a confirmed stop. Rejected = nothing commanded; anything
        after submission that is not MOTION_DONE is an uncertain attempt."""
        sub = op + ":ace"
        self.operation_manager.handle(op).track_slot(trial.unit, trial.slot)
        entry = trial.attempt(sub, "ace", mm, "step")               # provisional: uncertain until proven
        issued = {}

        def issue(s):
            issued["called"] = True
            r = unit.feed(trial.slot, mm, self.config.capture_step_timeout_s, s)
            issued["ok"] = getattr(r, "ok", False)
            return r
        motion = self._motion(unit, trial.slot, sub, issue, self.config.capture_step_timeout_s + 1)
        if not motion.ok:
            if self._nothing_submitted(issued):
                trial.drop(entry)
                raise _Halt("ACE feed of %d mm was not issued: %s" % (mm, motion.reason or "rejected"),
                            False)
            raise _Halt("ACE feed of %d mm ended without completing (%s); the attempt is uncertain"
                        % (mm, motion.reason), True)
        trial.settle(entry)
        if not self._confirmed_stop(unit, trial.slot, sub + ":stop"):
            raise _Halt("could not confirm %s stopped after the ACE feed of %d mm" % (trial.destination, mm), True)

    @staticmethod
    def _nothing_submitted(issued: Dict) -> bool:
        """DEFINITE evidence that no command reached the unit or the printer, the only case in which a
        provisional attempt may be dropped: the primitive was never called (an abort was pending, so
        `_motion`/`_action` refused before issuing), or it RETURNED an `OpResult` with `ok` False. By
        the driver and adapter contracts an `ok` False result is a refusal made before anything was
        written to the port or dispatched as G-code (`Ace2Driver` rejects on the request path, the
        adapter before `run_script_from_command`). A primitive that raised after being called proves
        nothing either way and its entry stays uncertain."""
        return not issued.get("called") or ("ok" in issued and not issued["ok"])

    def _extruder_step(self, trial: Trial, op: str, mm: int, name: str, issue_fn, kind: str = "step") -> None:
        sub = op + ":ext"
        entry = trial.attempt(sub, "ext", mm, kind)                 # provisional: uncertain until proven
        issued = {}

        def issue(s):
            issued["called"] = True
            r = issue_fn(s)
            issued["ok"] = getattr(r, "ok", False)
            return r
        try:
            action = self._action(name, trial.head, op, issue, sub=sub)
        except Exception:
            # Submitted, then raised: the queued extrusion may still be executing and
            # nothing will ever say otherwise, so the printer is held exactly as a failed barrier
            # holds it. The provisional attempt stays uncertain.
            if issued.get("called"):
                self._hold_extruder(op, sub, "%s of %d mm raised after submission" % (name, mm))
            raise
        if not action.ok:
            why = action.reason
            if self._nothing_submitted(issued):
                trial.drop(entry)
                raise _Halt("%s of %d mm was not issued: %s" % (name, mm, why or "rejected"), False)
            if not self.operation_manager.submission_stopped(sub):
                # No motion evidence for this submission: a timeout, a cancelled wait or a shutdown
                # (an ACTION_FAILED whose barrier completed is in `_sub_stopped`; one that reported
                # motion unknown already raised the hold through `_note_motion_event`).
                self._hold_extruder(op, sub, "%s of %d mm ended without motion evidence (%s)"
                                    % (name, mm, why or "no completion"))
            raise _Halt("the extruder %s of %d mm failed%s; the attempt is uncertain"
                        % (name, mm, ": %s" % why if why else ""), False)
        trial.settle(entry)

    def _hold_extruder(self, op: str, sub: str, why: str) -> None:
        """Hold `printer:motion` for an extruder half-step that ended without ACTION_DONE: keyed by the
        stage op (owned by the trial, `Trial.owns`) with the half-step as the outstanding submission,
        the shape `_note_motion_event` and recovery already understand -- a late ACTION_DONE for that
        very submission clears it, recovery's barrier re-run clears it, nothing else does. Never
        overwrites a hold the adapter's own motion-unknown report already raised."""
        operation = self.operation_manager.handle(op)
        if operation is not None and not self.operation_manager.motion_holds(op):
            operation.hold_motion(sub, why)

    # ------------------------------------------------------------------ stop / abort (G-escape)
    def qualify_stop(self, trial_id) -> QualifyOutcome:
        trial, why = self._bind("stop", trial_id, ("staged", "positioned", "pair_pending", "paired", "assisting", "rollback_assisting", "stopped", "reverse_ready"))
        if why:
            return why
        op = trial.next_op("stop")
        operation = self.operation_manager.open_stage(
            op, trial.head, "qualification-stop", trial.op)
        notes = self._escape(trial, op, ace_stop=True)
        operation.finish_supervised("; ".join(notes))
        trial.pending_half = None
        trial.state = "stopped"
        trial.note = "stopped" + ("; " + "; ".join(notes) if notes else "")
        return QualifyOutcome(not notes, "stop", trial.note, op, trial.id, trial.state)

    def qualify_abort(self, trial_id) -> QualifyOutcome:
        trial, why = self._bind("abort", trial_id, OPEN_STATES)
        if why:
            return why
        op = trial.next_op("abort")
        operation = self.operation_manager.open_stage(
            op, trial.head, "qualification-abort", trial.op)
        notes = self._escape(trial, op, ace_stop=(trial.state != "stopped"))
        operation.finish_supervised("; ".join(notes))
        trial.pending_half = None
        trial.state = "aborted"
        self.loaded.mark_unknown(trial.head)
        trial.note = ("aborted: head %s is unknown; reservations are held until OPENACE_RECOVER closes the "
                      "trial" % trial.head) + ("; " + "; ".join(notes) if notes else "")
        return QualifyOutcome(not notes, "abort", trial.note, op, trial.id, trial.state)

    def _escape(self, trial: Trial, op: str, ace_stop: bool) -> List[str]:
        """The shared body of `stop` and `abort`: the ACE stop (confirmed if the unit answers; pending
        under the existing rules if it does not) and the sensor restore. Never blocked, never
        erases pending obligations, the attempted list or `_motion_uncertain`."""
        notes = []  # type: List[str]
        if trial.head in self.buffer_owners and not self._stop_buffer(trial.head):
            notes.append("buffer assist stop unconfirmed; run OPENACE_RECOVER")
        if ace_stop:
            self._ace_stop(trial, op, notes)
        self._restore_all(trial, notes)
        return notes

    def _ace_stop(self, trial: Trial, op: str, notes: List[str]) -> None:
        unit = self.units.get(trial.unit)
        sub = op + ":stop"
        if unit is None or not unit.snapshot().connected:
            self._mark_stop_pending(trial.unit, op, trial.slot)
            self.operation_manager.add_unresolved(op, trial.unit)
            notes.append("unit %s is disconnected, so its stop is unconfirmed (run OPENACE_RECOVER)" % trial.unit)
            return
        if not self._confirmed_stop(unit, trial.slot, sub):
            self.operation_manager.add_unresolved(op, trial.unit)
            notes.append("could not confirm %s stopped (run OPENACE_RECOVER)" % trial.unit)
        elif self.stop_pending.get(trial.unit):
            # An earlier stop on this trial is still unconfirmed; this one confirming does not erase
            # that obligation (recovery does, with its own evidence).
            self.operation_manager.add_unresolved(op, trial.unit)
            notes.append("an earlier stop on %s is still unconfirmed (run OPENACE_RECOVER)" % trial.unit)

    def _restore_all(self, trial: Trial, notes: List[str]) -> None:
        for op in [trial.op] + list(trial.stage_ops):
            note = self.operation_manager.restore_quieted(op)
            if note:
                notes.append(note)

    # ------------------------------------------------------------------ supervised reverse trials (D15)
    @staticmethod
    def _reverse_totals(trial):
        return {motor: sum(a["mm"] for a in trial.attempted
                           if a["kind"] == "reverse_step" and a["motor"] == motor)
                for motor in ("ace", "ext")}

    @staticmethod
    def _more_budget(trial):
        attempts = [a for a in trial.attempted if a["kind"] == "reverse_more"]
        used = sum(a["mm"] for a in attempts)
        return {"limit_mm": trial.ace_limit, "attempted_mm": used,
                "completed_mm": sum(a["mm"] for a in attempts if a["outcome"] == "done"),
                "remaining_mm": trial.ace_limit - used}

    @staticmethod
    def _next_stages(trial):
        if trial.reverse_temp is not None:
            if trial.state == "cleaned":
                return ("unload_more MM=", "resolve CONFIRM=1 RESULT=<clear|filament>", "abort")
            if trial.state == "stopped":
                return ("stop", "abort")
        return NEXT_STAGES.get(trial.state, ("abort",))

    def _reverse_begin_body(self, trial, op, keys):
        why = self.revalidate(trial, op, need_temp=False)
        if why:
            raise _Halt(why, False)
        if not self._stop_buffer(trial.head):
            raise _Halt("owned assist stop unconfirmed; run OPENACE_RECOVER", False)
        if not self.operation_manager.ensure_lease(trial.op, keys):
            raise _Halt("resources changed while assist was stopping", False)
        why = self.revalidate(trial, op, need_temp=False)
        if why:
            raise _Halt(why, False)
        if self._presence(trial.head, self.printer.capabilities().heads[trial.head]) is not trial.entry_inlet:
            raise _Halt("inlet observation changed or became unavailable during entry; reassess", False)
        trial.inlet_after_cleanup = trial.entry_inlet
        trial.state = "reverse_ready" if trial.entry_inlet else "cleaned"
        trial.note = ("reverse trial ready; no filament motion; start with unload_pair MM=1 and observe compliance"
                      if trial.entry_inlet else
                      "clear inlet, operator reports source in hub/tube; no motion; unload_more or assess shared path before resolve")

    def qualify_reverse(self, stage, trial_id, mm, confirm):
        trial, why = self._bind(stage, trial_id, ("cleaned",) if stage == "unload_more" else ("reverse_ready",))
        if why:
            return why
        if stage == "unload_pair" and self._rollback_total(trial):
            return self._refused(stage, trial, "rollback assist trial cannot switch to alternating pairs; stop/abort/recover first")
        if trial.reverse_temp is None:
            return self._refused(stage, trial, "not a reverse trial")
        why = self._move_guard(trial)
        if why:
            return self._refused(stage, trial, why)
        totals = self._reverse_totals(trial)
        if stage == "unload_pair":
            if not self._whole(mm) or not 1 <= mm <= min(trial.capture_step_mm, 5):
                return self._refused(stage, trial, "MM must be a whole number in 1..min(capture_step_mm,5)")
            if not any(totals.values()) and mm != 1:
                return self._refused(stage, trial, "first reverse pair must be MM=1; observe compliance")
            if any(n + mm > trial.reverse_limit for n in totals.values()):
                return self._refused(stage, trial, "reverse LIMIT reached; stop and reassess, no automatic extension")
        elif stage == "unload_more":
            if not self._whole(mm) or not 1 <= mm <= 200:
                return self._refused(stage, trial, "MM must be a whole number in 1..200")
            if self._more_budget(trial)["attempted_mm"] + mm > trial.ace_limit:
                return self._refused(stage, trial, "ACE_LIMIT remaining budget exceeded; no automatic reset")
        elif not confirm:
            return self._refused(stage, trial, "CONFIRM=1 must assess that the tip is clear of the gears")
        return self._run_stage(trial, stage, self._reverse_body, stage, mm)

    def _reverse_body(self, trial, op, stage, mm):
        why = self.revalidate(trial, op, need_temp=stage == "unload_pair")
        if why:
            raise _Halt(why, False)
        caps = self.printer.capabilities().heads[trial.head]
        if stage in ("unload_finish", "unload_more") and self._presence(trial.head, caps) is not False:
            raise _Halt("%s requires a fresh clear inlet plus the operator's path assessment" % stage, False)
        problem = self.operation_manager.handle(op).quiet_sensor(trial.head)
        if problem:
            raise _Halt(problem, False)
        # Both guards follow any yielding sensor setup, and each subsequent motor boundary.
        why = self.revalidate(trial, op, need_temp=stage == "unload_pair")
        if why:
            raise _Halt(why, False)
        if stage == "unload_pair":
            if self._presence(trial.head, caps) is not True:
                raise _Halt("inlet is clear or unavailable; no more reverse pairs, assess before finish", False)
            self._extruder_step(trial, op, mm, "retract",
                                lambda sub: self.printer.retract(trial.head, mm, sub), kind="reverse_step")
            why = self.revalidate(trial, op, need_temp=False)
            if why:
                raise _Halt("extruder half completed; ACE half refused: " + why, False)
        elif self._presence(trial.head, caps) is not False:
            raise _Halt("inlet is no longer clear; no ACE finish retract issued", False)
        unit = self.units[trial.unit]
        amount = mm if stage in ("unload_pair", "unload_more") else self.config.retract_mm
        timeout = self.config.capture_step_timeout_s if stage == "unload_pair" else self.config.retract_timeout_s
        sub = op + ":ace"
        self.operation_manager.handle(op).track_slot(trial.unit, trial.slot)
        kind = {"unload_pair": "reverse_step", "unload_finish": "reverse_finish", "unload_more": "reverse_more"}[stage]
        entry = trial.attempt(sub, "ace", amount, kind)
        issued = {}
        def issue(s):
            issued["called"] = True
            result = unit.retract(trial.slot, amount, timeout, s)
            issued["ok"] = result.ok
            return result
        motion = self._motion(unit, trial.slot, sub, issue, timeout + 1)
        if not motion.ok:
            if self._nothing_submitted(issued):
                trial.drop(entry)
                raise _Halt("ACE reverse retract was not submitted", False)
            raise _Halt("ACE reverse retract uncertain: " + str(motion.reason), True)
        trial.settle(entry)
        if not self._confirmed_stop(unit, trial.slot, sub + ":stop"):
            raise _Halt("ACE reverse stop unconfirmed", True)
        trial.inlet_after_cleanup = self._presence(trial.head, caps)
        if stage == "unload_more" and trial.inlet_after_cleanup is not False:
            raise _Halt("inlet is present or unavailable after unload_more; commanded budget retained; abort/recover", False)
        note = self.operation_manager.restore_quieted(op)
        if note:
            raise _Halt("sensor restore failed: " + note, False)
        trial.state = "reverse_ready" if stage == "unload_pair" else "cleaned"
        trial.note = ("commanded reverse totals %s; fresh inlet %r; travel/grip/slot arrival not established; "
                      "observe before another command; extra ACE budget %s; resolve clear attests shared path is clear"
                      % (self._reverse_totals(trial), trial.inlet_after_cleanup, self._more_budget(trial)))

    # ------------------------------------------------------------------ cleanup
    def qualify_cleanup(self, trial_id, confirm) -> QualifyOutcome:
        trial, why = self._bind("cleanup", trial_id, ("stopped",))
        if why:
            return why
        if trial.reverse_temp is not None:
            return self._refused("cleanup", trial, "reverse trials cannot use forward cleanup; abort/recover")
        if trial.assist_test:
            return self._refused("cleanup", trial, "assist trial requires abort/recovery and operator clearing; no automatic capture cleanup")
        if not confirm:
            return self._refused("cleanup", trial, "CONFIRM=1 is required: cleanup authorises an extruder "
                                                    "retract and an ACE retract")
        why = self._move_guard(trial)
        if why:
            return self._refused("cleanup", trial, why)
        unit = self.units[trial.unit]
        return self._run_stage(trial, "cleanup", self._cleanup_body, unit)

    def _cleanup_body(self, trial: Trial, op: str, unit) -> None:
        head = trial.head
        why = self.revalidate(trial, op, need_temp=trial.extruder_mm > 0 or trial.clear_mm > 0)
        if why:
            raise _Halt("revalidation refused: %s" % why, False)
        quiet_problem = self.operation_manager.handle(op).quiet_sensor(head)
        if quiet_problem:
            raise _Halt(quiet_problem, False)
        commanded = []
        if trial.extruder_mm > 0 or trial.clear_mm > 0:
            retract = getattr(self.printer, "retract", None)
            if retract is None:
                raise _Halt("the %s printer adapter has no retract" % type(self.printer).__name__, False)
            mm = trial.clear_mm or trial.extruder_mm + CLEANUP_EXTRA_MM
            # Right before the extruder submission: the quiet took a G-code round trip.
            why = self.revalidate(trial, op, need_temp=True)
            if why:
                raise _Halt("revalidation refused before the extruder retract: %s" % why, False)
            self._extruder_step(trial, op, mm, "retract", lambda sub: retract(head, mm, sub), kind="retract")
            commanded.append("extruder retract %d mm" % mm)
        # And again before the ACE retract: the extruder retract moved the machine.
        why = self.revalidate(trial, op, need_temp=False)
        if why:
            raise _Halt("revalidation refused before the ACE retract%s: %s"
                        % ((" (the extruder retract is done)" if commanded else ""), why), False)
        sub = op + ":ace"
        self.operation_manager.handle(op).track_slot(trial.unit, trial.slot)
        retract_mm = self.config.retract_mm
        entry = trial.attempt(sub, "ace", retract_mm, "retract")    # provisional: uncertain until proven
        issued = {}

        def issue(s):
            issued["called"] = True
            r = unit.retract(trial.slot, retract_mm, self.config.retract_timeout_s, s)
            issued["ok"] = getattr(r, "ok", False)
            return r
        motion = self._motion(unit, trial.slot, sub, issue, self.config.retract_timeout_s + 1)
        if not motion.ok:
            if self._nothing_submitted(issued):
                trial.drop(entry)
                raise _Halt("ACE retract of %d mm was not issued: %s" % (retract_mm, motion.reason or "rejected"),
                            False)
            raise _Halt("ACE retract of %d mm ended without completing (%s); the attempt is uncertain"
                        % (retract_mm, motion.reason), True)
        trial.settle(entry)
        commanded.append("ACE retract %d mm" % retract_mm)
        if not self._confirmed_stop(unit, trial.slot, sub + ":stop"):
            raise _Halt("could not confirm %s stopped after the ACE retract" % trial.destination, True)
        caps = self.printer.capabilities().heads[head]
        trial.inlet_after_cleanup = self._presence(head, caps)
        note = self.operation_manager.restore_quieted(op)
        trial.state = "cleaned"
        reading = {True: "present", False: "clear", None: "unavailable"}[trial.inlet_after_cleanup]
        trial.note = ("cleaned: commanded %s; fresh inlet reading %s; downstream not established -- check the "
                      "inlet and the slot, then resolve" % (", ".join(commanded), reading))
        if note:
            trial.note += "; " + note

    # ------------------------------------------------------------------ resolve (G-assess)
    def qualify_resolve(self, trial_id, confirm, result) -> QualifyOutcome:
        trial, why = self._bind("resolve", trial_id, ("cleaned",))
        if why:
            return why
        if not confirm:
            return self._refused("resolve", trial, "CONFIRM=1 is required: resolve records the operator's assessment")
        result = str(result or "").lower()
        if result not in RESULTS:
            return self._refused("resolve", trial, "RESULT must be clear or filament, not %r" % (result,))
        why = self._assess_guard(trial)
        if why:
            return self._refused("resolve", trial, why)
        op = trial.next_op("resolve")
        head = trial.head
        caps = self.printer.capabilities().heads[head]
        present = self._presence(head, caps)                 # FRESH, before the operator's word is applied
        if result == "clear" and present is True:
            return self._refused("resolve", trial, "RESULT=clear rejected: the inlet sensor of head %s reads "
                                                    "present right now; contradictory sensor evidence beats "
                                                    "the operator's word" % head)
        if result == "clear" and present is False:
            self.loaded.set(head, HeadLoad.empty(Evidence.USER_CONFIRMED))
            what = ("head %s recorded empty on the operator's confirmation (evidence user_confirmed): the "
                    "inlet reads clear, and the operator supplies the downstream assessment the sensor "
                    "cannot" % head)
        elif result == "clear":
            self.loaded.mark_unknown(head)
            what = ("head %s stays unknown: the inlet sensor could not be read, so nothing corroborates "
                    "RESULT=clear; run OPENACE_RECOVER when it can be read" % head)
        else:
            self.loaded.mark_unknown(head)
            what = "head %s stays unknown: the operator reports filament (RESULT=filament)" % head
        self._close(trial)
        if trial.reverse_temp is not None and result == "clear":
            what += "; operator assessment includes source clearance from the shared hub/tube path"
        trial.note = "closed: " + what
        return QualifyOutcome(True, "resolve", trial.note, op, trial.id, trial.state)

    def _assess_guard(self, trial: Trial) -> str:
        why = self._unit_stop_refusal(trial.unit)
        if why:
            return why + " (resolve never releases one)"
        why = self._trial_motion_uncertain(trial)
        if why:
            return why
        return ""

    # ------------------------------------------------------------------ recovery, one outcome
    def recover(self, head: Optional[str] = None, confirm: Optional[Destination] = None) -> RecoveryReport:
        report = RecoveryReport(True)
        trial = self.current_trial()
        # Decided BEFORE the obligations run, because resolving them clears the very entries that
        # make a trial recovery's business.
        closable = trial is not None and (trial.state == "aborted" or
                                          (trial.state == "stopped" and
                                           (trial.uncertain or bool(self._trial_motion_uncertain(trial)))))
        self._recover_obligations(report)
        skip = ()
        if trial is not None and closable:
            outstanding = []
            if self.stop_pending.get(trial.unit):
                outstanding.append("unit %s still has an unconfirmed stop" % trial.unit)
            why = self._trial_motion_uncertain(trial)
            if why:
                outstanding.append(why)
            if outstanding:
                report.ok = False
                report.questions.append("qualification trial %d (%s) stays held: %s; rerun OPENACE_RECOVER"
                                        % (trial.id, trial.state, "; ".join(outstanding)))
                skip = (trial.head,)
            else:
                notes = []  # type: List[str]
                was = "aborted" if trial.state == "aborted" else "stopped with an uncertain attempt"
                self._restore_all(trial, notes)
                self._close(trial)
                trial.note = ("closed by recovery (it was %s): reservations released, head %s unknown; start a "
                              "new trial if needed" % (was, trial.head))
                report.applied.append("closed qualification trial %d (it was %s); head %s is unknown and is "
                                      "assessed below%s" % (trial.id, was, trial.head,
                                                            ("; " + "; ".join(notes)) if notes else ""))
        elif trial is not None:
            report.ok = False
            report.questions.append("qualification trial %d is %s on %s (head %s); recovery changes nothing about "
                                    "it. It continues with OPENACE_QUALIFY TRIAL=%d STAGE=%s"
                                    % (trial.id, trial.state, trial.destination, trial.head, trial.id,
                                       " | STAGE=".join(self._next_stages(trial))))
            skip = (trial.head,)
        self._recover_heads(report, head, confirm, skip=skip)
        return report

    # ------------------------------------------------------------------ guards
    def _bind(self, stage: str, trial_id, states):
        """Bind `TRIAL=n` to the current trial and check its state. `(trial, None)` or `(None, outcome)`."""
        cur = self.current_trial()
        if cur is None:
            return None, QualifyOutcome(False, stage, "no qualification trial is open (TRIAL=%r); start one with "
                                                      "STAGE=begin" % (trial_id,), "qualify:%s" % stage, None,
                                        self._state_name())
        if not self._whole(trial_id) or trial_id != cur.id:
            return None, QualifyOutcome(False, stage, "TRIAL=%r is not the open trial (trial %d is open, %s); a "
                                                      "stale or unknown id is refused" % (trial_id, cur.id, cur.state),
                                        "qualify:%s" % stage, None, cur.state)
        if cur.reverse_temp is not None and stage in ("advance", "pair", "resume", "assist_begin", "assist_pull", "cleanup"):
            return None, self._refused(stage, cur, "forward stages cannot run in a reverse trial")
        if stage in MOVE_STAGES and cur.uncertain:
            # C4: after an uncertain attempt only stop and abort are accepted, and that is the reason
            # to give, whatever state the trial is in.
            return None, self._refused(stage, cur, self._uncertain_reason(cur))
        if cur.state not in states:
            return None, self._refused(stage, cur, "trial %d is %s; %s is accepted from %s only%s"
                                       % (cur.id, cur.state, stage, "/".join(states),
                                          ("; it can go on with %s" % self._ways_out(cur)) if cur.held else ""))
        return cur, None

    def _move_guard(self, trial: Trial) -> str:
        """G-move, the coordinator's half (the binding adds `motion_enabled` and the print lifecycle)."""
        if trial.uncertain:
            return self._uncertain_reason(trial)
        why = self._trial_motion_uncertain(trial)
        if why:
            return why
        unit = self.units.get(trial.unit)
        if unit is None:
            return "unit %s is no longer configured" % trial.unit
        usnap = unit.snapshot()
        if not usnap.connected:
            return "unit %s is not connected" % trial.unit
        if usnap.session != trial.unit_session:
            return ("unit %s reconnected since begin (session %s, frozen %s); the trial cannot continue"
                    % (trial.unit, usnap.session, trial.unit_session))
        identity = self._unit_identity(unit)
        if identity != trial.unit_identity:
            return ("unit %s's identity changed since begin (%s, frozen %s)"
                    % (trial.unit, identity or "none", trial.unit_identity or "none"))
        why = self._unit_stop_refusal(trial.unit)
        if why:
            return why
        presence_error = slot_presence_refusal(trial.unit, trial.slot, usnap.slots)
        if presence_error:
            return presence_error
        if self.operation_manager.has_workflows(excluding_scope=trial.op):
            return "an operation is in flight; wait for it to finish"
        return ""

    @staticmethod
    def _uncertain_reason(trial: Trial) -> str:
        return ("trial %d has an uncertain attempt (%s); only stop and abort are accepted, and OPENACE_RECOVER "
                "closes it" % (trial.id, ", ".join("%s %s %d mm" % (a["motor"], a["kind"], a["mm"])
                                                   for a in trial.attempted if a["outcome"] == "uncertain")))

    def _trial_motion_uncertain(self, trial: Trial) -> str:
        for op_id, why in self.operation_manager.motion_holds(trial.op):
            return ("the printer's motion state is uncertain after %s (%s); run OPENACE_RECOVER"
                    % (op_id, why))
        return ""

    def revalidate(self, trial: Trial, op: str, need_temp: bool) -> str:
        """C1: read fresh and name the first thing that changed since `begin`, or "". Observation only:
        nothing here repositions, reheats or issues anything.

        It begins with the printer's MOTION BARRIER: `gcode_position` is the COMMANDED
        endpoint, so a manual travel back to the park target can still be executing when the position
        reads right. Only after the barrier RETURNS are position, mount and temperature read. A barrier
        that fails, or a shutdown, raises `_motion_uncertain` for this stage (recovery's
        `verify_motion_stopped` is the only thing that clears it) and refuses the move.
        """
        why = self._unit_stop_refusal(trial.unit)
        if why:
            return why
        head = trial.head
        settle = getattr(self.printer, "settle_motion", None)
        if settle is None:
            # Never "settled by default": Q-preflight refuses such an adapter at begin, and a printer
            # object that lost the method underneath a running trial leaves the toolhead's state
            # UNKNOWN -- the same hold a failed barrier raises, cleared only by recovery's barrier.
            why = ("the %s printer adapter cannot establish that motion settled (no settle_motion)"
                   % type(self.printer).__name__)
            self.operation_manager.handle(op).hold_motion(op + ":settle", why)
            return why
        try:
            ok, why = settle()
        except Exception:
            self.operation_manager.handle(op).hold_motion(op + ":settle", "motion barrier raised")
            raise
        if not ok:
            # Keyed by the STAGE op, which the trial owns (`Trial.owns`): recovery's barrier re-run
            # resolves it before the trial's reservations can be released (`QualifyMixin.recover`).
            self.operation_manager.handle(op).hold_motion(op + ":settle", why)
            return "the printer's motion barrier did not complete (%s); the toolhead may still be moving" % why
        # The barrier yielded to the reactor: an abort or a unit event may have landed meanwhile.
        aborting = self._aborting(op)
        if aborting:
            return "aborted while the motion barrier ran: %s" % aborting
        unit = self.units.get(trial.unit)
        usnap = unit.snapshot() if unit is not None else None
        if usnap is None or not usnap.connected:
            return "unit %s is not connected" % trial.unit
        if usnap.session != trial.unit_session or self._unit_identity(unit) != trial.unit_identity:
            return ("unit %s reconnected or changed identity since begin (session %s, frozen %s)"
                    % (trial.unit, usnap.session, trial.unit_session))
        guard = getattr(self, "qualification_guard", None)
        why = guard() if guard is not None else ""
        if why:
            return why
        why = self._unit_stop_refusal(trial.unit)
        if why:
            return why
        if self.topology.head_for_slot(trial.unit, trial.slot) != head:
            return ("%s:%d no longer feeds head %s (its tools now route it to %s)"
                    % (trial.unit, trial.slot, head, self.topology.head_for_slot(trial.unit, trial.slot)))
        ident = self.identities.get(identity_key(trial.destination))
        material = ident.material if ident is not None else ""
        temp = float(ident.nozzle_temp) if ident is not None and ident.nozzle_temp else 0.0
        if material != trial.material or temp != trial.nozzle_temp:
            return ("the filament identity of %s:%d changed since begin (now %r at %.0f, frozen %r at %.0f)"
                    % (trial.unit, trial.slot, material, temp, trial.material, trial.nozzle_temp))
        snap = self.printer.snapshot()
        if snap.session != trial.printer_session:
            return "printer session changed since trial entry; abort/recover"
        if snap.active_head != head:
            return "the active extruder is %s's, not %s's" % (snap.active_head, head)
        mounted = getattr(self.printer, "mounted", None)
        is_mounted = mounted(head) if mounted is not None else snap.mounted.get(head, False)
        if not is_mounted:
            return "head %s is not mounted: %s" % (head, self._mount_evidence(head))
        at_park = getattr(self.printer, "at_park", None)
        if at_park is not None:
            ok, why = at_park(head)
            if not ok:
                return "the toolhead is not at the park target: %s" % why
        if need_temp:
            ok, why = self.temp_observed_ready(head, trial.nozzle_temp if trial.reverse_temp is None else trial.reverse_temp)
            if not ok:
                return ThermalRefusal(why)
        return ""

    def temp_observed_ready(self, head: str, target: float):
        """OBSERVATION ONLY: the head's current temperature within `ready_band_c` of `target` AND its
        target equal to `target`. Never calls `set_temp`, never waits. `(ok, reason)`."""
        cur, tgt = self.printer.snapshot().temps[head]
        band = self.config.ready_band_c
        if not math.isfinite(tgt) or abs(tgt - target) > 0.01:
            return False, ("head %s's heater target is %.0f, not the frozen %.0f (nothing reheats it here)"
                           % (head, tgt, target))
        if not math.isfinite(cur) or abs(cur - target) >= band:
            return False, ("head %s is at %.1f C, not within %g of the frozen %.0f (nothing waits for it here)"
                           % (head, cur, band, target))
        return True, ""

    # ------------------------------------------------------------------ Q-preflight
    def _preflight_qualify(self, head: str, caps, target: float) -> List[str]:
        """Only the actions the qualification performs: selection, park, the sensor the edge feed ends
        on, extrude and retract, the frozen temperature and the capture numbers. NOT purge, wipe,
        purge_units or the capture token: no token is granted to get through preflight."""
        problems = []
        preflight = getattr(self.printer, "preflight", None)
        if preflight is not None:
            problems += list(preflight(("change_tool", "park")))
        if not caps.toolhead_sensor:
            problems.append("head %s has no presence sensor (toolhead_sensor): the edge feed ends on that "
                            "sensor" % head)
        if not isinstance(target, (int, float)) or not math.isfinite(target) or target <= 0:
            problems.append("no nozzle temperature for %s: set the filament identity (OPENACE_SET_FILAMENT) "
                            "before qualifying" % head)
        if not self._whole(caps.capture_mm) or caps.capture_mm <= 0:
            problems.append("[openace_head %s] capture_mm is not set (%r); measure the inlet switch to gear nip "
                            "distance and set it" % (head, caps.capture_mm))
        if not self._whole(caps.capture_step_mm) or not 1 <= caps.capture_step_mm <= 10:
            problems.append("[openace_head %s] capture_step_mm must be a whole number of millimetres in 1..10, "
                            "not %r" % (head, caps.capture_step_mm))
        name = type(self.printer).__name__
        if getattr(self.printer, "extrude", None) is None:
            problems.append("the %s printer adapter has no extrude, so it cannot run the capture pair" % name)
        if getattr(self.printer, "retract", None) is None:
            problems.append("the %s printer adapter has no retract, so it cannot clean up after a trial" % name)
        if getattr(self.printer, "settle_motion", None) is None:
            problems.append("the %s printer adapter has no settle_motion, so it cannot prove the toolhead idle "
                            "before a commanded step" % name)
        preflight_qualify = getattr(self.printer, "preflight_qualify", None)
        if preflight_qualify is not None:
            problems += [str(p) for p in preflight_qualify(head, target)]
        return problems

    # ------------------------------------------------------------------ stage runner and the failure row
    def _run_stage(self, trial: Trial, stage: str, body, *args) -> QualifyOutcome:
        op = trial.next_op(stage)
        operation = self.operation_manager.open_stage(
            op, trial.head, "qualification-stage", trial.op, guard=self._stage_guard(trial))
        operation.begin_printer(self._printer_operation_horizon())
        try:
            body(trial, op, *args)
        except _ThermalPause as pause:
            self._finish_abort(op)
            operation.finish(Commit())
            trial.note = "thermal readiness refused without extruder submission: %s" % pause
            return QualifyOutcome(False, stage, trial.note, op, trial.id, trial.state)
        except _Halt as halt:
            return self._halt(trial, op, stage, halt.reason, halt.ace_stop)
        except Exception:
            self._halt(trial, op, stage, "internal error during %s" % stage, True)
            raise
        self._finish_abort(op)
        operation.finish(Commit())
        self.last_note = trial.note
        return QualifyOutcome(True, stage, trial.note, op, trial.id, trial.state)

    def _stage_guard(self, trial: Trial):
        return None

    def _halt(self, trial: Trial, op: str, stage: str, reason: str, ace_stop: bool) -> QualifyOutcome:
        """The failure row: shared stop/uncertainty bookkeeping, never `_fail`'s release-and-end.
        Reservations and `operation` stay held whatever the stop confirmation says; the trial is
        `stopped`; the sensor is restored (a partial failure restores what was recorded)."""
        self._finish_abort(op)
        self.scheduler.cancel_all(reason)
        notes = []  # type: List[str]
        if trial.head in self.buffer_owners and not self._stop_buffer(trial.head):
            notes.append("buffer assist stop unconfirmed; run OPENACE_RECOVER")
        if ace_stop:
            self._ace_stop(trial, op, notes)
        self._restore_all(trial, notes)
        # The stage is over. Its exact stop or motion obligations stay on its operation record;
        # a clean stopped trial is represented only by the trial lease.
        self._finish_abort(op)
        operation = self.operation_manager.handle(op)
        if operation is not None:
            operation.finish_supervised(reason)
        trial.pending_half = None
        trial.state = "stopped"
        trial.note = "stopped after %s failed: %s" % (stage, reason) + ("; " + "; ".join(notes) if notes else "")
        self.last_error = trial.note
        return QualifyOutcome(False, stage, trial.note, op, trial.id, trial.state)

    def _close(self, trial: Trial) -> None:
        """Closed: reservations released, every op of the trial ended. Head state is the caller's."""
        for op in trial.stage_ops:
            self.operation_manager.resolve(op)
        self.operation_manager.resolve(trial.op)
        trial.pending_half = None
        trial.state = "closed"

    # ------------------------------------------------------------------ small helpers
    def _refused(self, stage: str, trial: Trial, why: str) -> QualifyOutcome:
        return QualifyOutcome(False, stage, why, "qualify:%s" % stage, trial.id, trial.state)

    def _state_name(self) -> str:
        return self._trial.state if self._trial is not None else "none"

    @staticmethod
    def _ways_out(trial: Trial) -> str:
        if trial.state == "aborted":
            return "OPENACE_RECOVER"
        if trial.state == "stopped" and trial.reverse_temp is not None:
            return "STAGE=stop or STAGE=abort then OPENACE_RECOVER (reverse trial cannot use cleanup)"
        if trial.state == "stopped" and trial.uncertain:
            return "STAGE=abort then OPENACE_RECOVER, or OPENACE_RECOVER directly"
        return " / ".join("STAGE=%s" % s for s in QualifyMixin._next_stages(trial))

    @staticmethod
    def _whole(value) -> bool:
        return isinstance(value, int) and not isinstance(value, bool)
