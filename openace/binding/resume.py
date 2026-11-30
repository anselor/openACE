"""The lifetime of one RESUME attempt, including the vendor handoff.

Preparation returning True is not completion: the target may still refuse RESUME. A failed
handoff retains the print's required tool and does not turn a completed startup replay back
into unfinished startup work. Physical treatment stays in the coordinator's normal workflows.
"""
from dataclasses import dataclass, field
import logging
import sys
import weakref
from typing import Any, Dict, List, Optional

from openace.model.maps import resolve
from openace.interfaces.faults import OpenACEFault, ROUTING_UNKNOWN, INTERNAL_ERROR, RETRY_AFTER_RECOVERY
from openace.binding.continuation import ContinuationJournal


@dataclass
class FaultEntry:
    sequence: int
    category: str
    reason: str
    retry: str
    head: Optional[str]
    unit: Optional[str]
    slot: Optional[int]
    session: Optional[int]
    resolved: bool = False

    def status(self):
        return dict(self.__dict__)


@dataclass
class PauseRecord:
    generation: int
    required_tool: Optional[int]
    pause: Optional[Dict[str, Any]]
    replay: Optional[Dict[str, Any]]
    error: Any
    fault_sequence: int
    error_revision: int
    preparation_complete: bool = False
    vendor_pause_attempted: bool = False
    pause_in_progress: bool = False
    job_identity: tuple = ()
    last_good_tool: Optional[int] = None
    latch: Optional[Dict[str, Any]] = None
    faults: List[FaultEntry] = field(default_factory=list)
    resume_states: Optional[Dict[str, Any]] = None
    handoff_hold: bool = False
    handoff_failures: int = 0
    resume_state_error: Optional[str] = None
    handoff_interrupted: bool = False
    handoff_cleanup_error: Optional[str] = None
    admission_pause: Optional[Dict[str, Any]] = None
    interruption_state: Optional[Dict[str, Any]] = None
    interruption_state_error: Optional[str] = None
    print_intent: Optional[Dict[str, Any]] = None
    internal_error_id: Optional[str] = None
    internal_retry_used: bool = False
    internal_resolved: bool = False
    continuation: Optional[ContinuationJournal] = None


@dataclass(frozen=True)
class CommandScope:
    owner: object = field(repr=False)
    generation: int
    job_identity: tuple
    record: Optional[PauseRecord] = field(repr=False)
    job_active: bool
    from_sd: bool
    start_boundary: bool
    handoff_boundary: Optional[PauseRecord] = field(repr=False)
    pause_boundary: Optional[PauseRecord] = field(repr=False)
    macros: tuple


class ResumeTransaction:
    def __init__(self, host):
        self.host = host
        self.running = False
        self.stage = None        # None | "filament" (openACE's own retry) | "printer" (the printer's resume)
        self.pending = None
        self.standalone_pause = None
        self.handoff_boundary = None
        self.pause_boundary = None
        self.fault_receipts = weakref.WeakKeyDictionary()
        self._command_scope_owner = object()
        self._requesting = False

    def checkpoint_command(self, gcmd):
        """Consume a retained filament fault at a synchronous command boundary."""
        return self.host._checkpoint(gcmd)

    def command_checkpoint(self, gcmd, scope=None):
        """One scoped checkpoint for yielding target/heat actions.

        A cancel or replacement retires this action; a current filament fault
        uses its existing unwind/pause owner. Native exceptions remain untouched.
        """
        scope = self.capture_command_scope() if scope is None else scope
        def checkpoint():
            if not self.command_scope_is_current(scope):
                self.retire_command(scope)
                return True
            return self.checkpoint_command(gcmd)
        return checkpoint

    def heater_macro_handler(self, name, handler):
        """Wrap a target-declared heat/wait macro in a resumable boundary."""
        return self.host._make_start_macro_wrapper(name, handler, kind="heater")

    def replaying_file_command(self):
        """A retained file command replay is file work even inside operator RESUME.

        The G-code mutex keeps unrelated console commands outside this synchronous
        scope. This does not apply to the later opaque vendor RESUME handoff.
        """
        record = self.pending
        host = self.host
        return bool(self.running and host._resuming and record is not None
                    and host.job_active and record.generation == host._job_generation
                    and record.job_identity == host._job_identity())

    def capture_command_scope(self):
        """Capture admission before an owned command yields; never a status DTO."""
        host = self.host
        return CommandScope(self._command_scope_owner, host._job_generation, host._job_identity(),
                            self.pending, host.job_active, host._cmd_from_sd(), host._start_boundary is not None,
                            self.handoff_boundary, self.pause_boundary, tuple(sorted(host._macros_in_script())))

    def command_scope_is_current(self, scope):
        host = self.host
        return (isinstance(scope, CommandScope) and scope.owner is self._command_scope_owner
                and (scope.generation, scope.job_identity) == (host._job_generation, host._job_identity())
                and (not scope.job_active or host.job_active)
                and (scope.record is None or self.pending is scope.record)
                and (scope.handoff_boundary is None or self.handoff_boundary is scope.handoff_boundary)
                and (scope.pause_boundary is None or self.pause_boundary is scope.pause_boundary))

    def command_scope_is_retired(self, scope):
        return (isinstance(scope, CommandScope) and scope.owner is self._command_scope_owner
                and not self.command_scope_is_current(scope))

    def retire_command(self, scope):
        """Unwind an old declared macro without assigning its work to the current job."""
        if not self.command_scope_is_retired(scope):
            raise ValueError('only an admitted retired command scope may unwind')
        fault = OpenACEFault(ROUTING_UNKNOWN, 'the command scope was retired', retry=RETRY_AFTER_RECOVERY)
        if scope.handoff_boundary is not None or scope.pause_boundary is not None:
            kind = self.host.ResumeInterrupted if scope.handoff_boundary is not None else self.host.PauseInterrupted
            exc = kind(fault.describe())
            exc.fault, exc.attempt = fault, (scope.handoff_boundary if scope.handoff_boundary is not None
                                           else scope.pause_boundary)
            raise exc
        if scope.start_boundary:
            exc = self.host.SelectionInterrupted(fault.describe())
            exc.fault = fault
            exc.scope_retired = True
            exc.admitted_scope = scope
            raise exc
        if scope.macros:
            # No owner can consume an unwind safely for an arbitrary macro. Do not return
            # into its old physical tail or attach its work to a replacement job.
            raise self.host.printer.command_error('openace: retired command in unprotected macro %s; '
                                                  'its remaining body cannot continue' % ', '.join(scope.macros))
        return None

    def interruption(self, fault):
        """Only this active handoff may unwind a known openACE fault from an operator RESUME.

        The G-code mutex prevents console interleaving. This context surrounds only vendor dispatch,
        not the entire preparation/recovery attempt, and never classifies an arbitrary exception.
        """
        record = self.handoff_boundary
        host = self.host
        if (not isinstance(fault, OpenACEFault) or not self.running or record is None
                or record is not self.pending or not host.job_active or host.printer.is_shutdown()
                or record.generation != host._job_generation or record.job_identity != host._job_identity()):
            return None
        exc = host.ResumeInterrupted(fault.describe())
        exc.fault, exc.attempt = fault, record
        return exc

    def clear(self):
        self.pending = None
        self.standalone_pause = None

    def repair_revision(self, record):
        """Bind a target-approved disposition to this job, fault and current source evidence."""
        host = self.host
        d = resolve(record.required_tool, host._job_map, host.store.default_map)
        identity = (host.store.identities.get(d.head if d.is_direct else "%s:%d" % (d.unit, d.slot))
                    if d is not None else None)
        load = host.store.loaded.get(d.head) if d is not None else None
        runtime = host.units.get(d.unit) if d is not None and not d.is_direct else None
        snap = runtime.driver.snapshot() if runtime is not None and runtime.driver is not None else None
        return (record.generation, id(record), host._fault_sequence, host.store.config_revision,
                record.required_tool, repr(identity), repr(load.destination) if load is not None else None,
                repr(load.identity) if load is not None else None, load.state if load is not None else None,
                snap.session if snap is not None else None,
                snap.device.key if snap is not None and snap.device is not None else None)

    def confirm_repair(self, gcmd):
        """Explicit manual disposition, scoped to a recovered paused job and its evidence."""
        host, record = self.host, self.pending
        if gcmd.get('CONFIRM', None) != '1':
            raise gcmd.error('openace: continuation repair requires literal CONFIRM=1')
        if (record is None or record.continuation is None or self.running
                or not host.job_active or not host._resume_is_paused()
                or record.generation != host._job_generation
                or record.job_identity != host._job_identity()
                or host.operation is not None or host._pending_fault is not None
                or host.printer.is_shutdown()):
            raise gcmd.error('openace: repair requires the current recovered paused continuation')
        stage_name = gcmd.get('STAGE')
        stage = next((s for s in record.continuation.plan.stages if s.name == stage_name), None)
        if stage is None or not stage.repairable:
            raise gcmd.error('openace: this continuation has no repairable stage ' + stage_name)
        revision = self.repair_revision(record)
        destination = resolve(record.required_tool, host._job_map, host.store.default_map)
        if destination is None or host.coordinator is None:
            raise gcmd.error('openace: the required tool has no usable destination')
        problems = host.coordinator.resume_destination_problems(destination, require_assist=False)
        if problems:
            raise gcmd.error('openace: repair is blocked: ' + '; '.join(problems))
        result = host.printer_actions.verify_resume_repair(
            stage, destination.head, record.print_intent, record.resume_states)
        if (self.pending is not record or self.running or host._pending_fault is not None
                or revision != self.repair_revision(record) or not host._resume_is_paused()):
            raise gcmd.error('openace: repair evidence changed; confirmation was not accepted')
        if not result.ok:
            raise gcmd.error('openace: ' + result.reason)
        accepted = record.continuation.confirm_repair(stage_name, revision, result.evidence)
        if not accepted.ok:
            raise gcmd.error('openace: ' + accepted.reason)
        gcmd.respond_info('openace: %s remainder accepted as manually repaired; motion remains unknown. '
                          'RESUME will skip that remainder.' % stage_name)

    def pause_dispatch_current(self):
        """Authorize only the original PAUSE dispatch, or unwind its stale body.

        Inspect this before lifecycle reconciliation: an internal command from
        an obsolete macro must not adopt a cancelled job or capture a new pause.
        """
        record = self.pause_boundary
        host = self.host
        if record is None:
            return False
        if (record is self.pending and record.pause_in_progress and host.job_active
                and not host.printer.is_shutdown() and record.generation == host._job_generation
                and record.job_identity == host._job_identity()):
            return True
        fault = OpenACEFault(ROUTING_UNKNOWN, "the PAUSE transaction changed during vendor parking")
        exc = host.PauseInterrupted(fault.describe())
        exc.fault, exc.attempt = fault, record
        raise exc

    def native_release_allowed(self, gcmd):
        """Only the verified handoff may release an active job's native reader.

        A configured rename alias is not a second continuation protocol. During
        a handoff, scope loss must unwind the OLD macro without touching a new
        job; returning a refusal would let that macro's physical tail continue.
        """
        host = self.host
        if self.running:
            record = self.handoff_boundary
            current = (record is not None and self.pending is record and host.job_active
                       and not host.printer.is_shutdown() and record.generation == host._job_generation
                       and record.job_identity == host._job_identity())
            if current:
                if record.continuation is not None and not record.continuation.release_authorized():
                    fault = OpenACEFault(ROUTING_UNKNOWN,
                        'native reader release requires this attempt\'s completed return and terminal release stage')
                    exc = host.ResumeInterrupted(fault.describe())
                    exc.fault, exc.attempt = fault, record
                    raise exc
                host._checkpoint(gcmd)
                if host._fault_sequence == record.fault_sequence:
                    return True
            fault = OpenACEFault(ROUTING_UNKNOWN,
                                 "the RESUME transaction changed before native reader release")
            if record is not None:
                exc = host.ResumeInterrupted(fault.describe())
                exc.fault, exc.attempt = fault, record
                raise exc
            exc = host.FilamentActionInterrupted(
                "native reader release is refused before RESUME verification")
            exc.fault = fault
            raise exc
        if host.job_active:
            if host._macros_in_script():
                host._refuse(gcmd, OpenACEFault(ROUTING_UNKNOWN,
                    "native reader release requires the verified RESUME transaction",
                    recovery="Run RESUME after correcting the retained fault"))
            else:
                gcmd.respond_raw("!! openace: %s cannot bypass recovery and replay; use RESUME" %
                                 gcmd.get_command())
            return False
        return True

    def request(self, gcmd, native, resume_registered=True):
        """A native resume command (M24, or the renamed native RESUME) sent while a job is active
        and no RESUME is running is a person or a front end asking to resume: it gets the RESUME
        transaction, exactly as RESUME does, by dispatching RESUME itself so every wrapper
        registered around it runs in its usual order.

        The transaction's own final native resume never comes here: its callers test `running`
        first and go straight to `native_release_allowed`. A native resume that arrives while this
        request is still being dispatched and before the transaction has started means the RESUME
        command did not lead to this transaction (another wrapper released first, or RESUME is not
        wrapped): the transaction is then run here, once, with the native handler as the printer's
        continuation, so the dispatch can never loop.
        """
        host = self.host
        if host._job_depth > 0:
            # Inside a start command with unfinished work retained: the start's own release, not a
            # request to resume. Unchanged: the start boundary pauses and RESUME replays it.
            if self.native_release_allowed(gcmd):
                return native(gcmd)
            return None
        if self._requesting or not resume_registered:
            return self.run(gcmd, native)
        self._requesting = True
        try:
            # The parameters given with the native command (VELOCITY=, ...) go to the RESUME that runs.
            params = gcmd.get_command_parameters() if hasattr(gcmd, "get_command_parameters") else {}
            # A traditional command (M24) is parsed by Klipper as {"M": "24", "VELOCITY": "=50"}: drop
            # the command's own letter and the leading "=" of an extended word.
            words = " ".join("%s=%s" % (k, str(v).lstrip("=")) for k, v in sorted(params.items())
                             if k and k not in ("M", "G", "N", "*") and v is not None
                             and str(v).lstrip("=") and " " not in str(v))
            host.gcode.run_script_from_command(("RESUME " + words).strip())
        finally:
            self._requesting = False
        return None

    def begin_unestablished_job(self):
        """An unannounced/restarted print cannot inherit the previous print's continuation.

        Hardware holds stay in OperationManager and the unit drivers; only job-scoped replay and
        admission data are retired here.
        """
        self.host._job_generation += 1
        self.clear()
        self.host.native_suspension.cancel()

    def get_pause(self):
        if not self.host.job_active:
            return self.standalone_pause
        record = self.pending
        return (record.admission_pause if record is not None
                and record.generation == self.host._job_generation
                and record.job_identity == self.host._job_identity() else None)

    def set_pause(self, value):
        """Admission may clear; required tool, original failure and restore evidence survive."""
        if not self.host.job_active:
            self.standalone_pause = dict(value) if value is not None else None
            return
        if value is None:
            if self.pending is not None and self.pending.generation == self.host._job_generation:
                self.pending.admission_pause = None
            return
        record = self.retain(value.get("tool"), pause=value)
        record.admission_pause = dict(value)

    def adoption_context(self):
        """Only an explicit map for this unestablished print can adopt its unfinished command."""
        record = self.pending
        if (record is not None and record.generation == self.host._job_generation
                and record.job_identity == self.host._job_identity()
                and record.job_identity[2] == "unestablished"):
            return record
        return None

    def adopt_job(self, record):
        """Transfer obligations, not old routing assumptions, after explicit OPENACE_JOB_MAP."""
        host = self.host
        if record is None or self.pending is not record or host._job_generation != record.generation + 1:
            return
        record.generation = host._job_generation
        record.job_identity = host._job_identity()
        if record.replay is not None:
            record.replay = dict(record.replay, job=record.job_identity)
        if record.latch is not None:
            record.latch = dict(record.latch, generation=record.generation)
        if record.pause is not None:
            destination = resolve(record.required_tool, host._job_map, host.store.default_map)
            record.pause = dict(record.pause, destination=str(destination),
                                head=destination.head if destination is not None else None,
                                from_tool=None, job=host.routing.revision)
        if record.admission_pause is not None:
            record.admission_pause = dict(record.pause)

    @property
    def latch(self):
        return self.pending.latch if self.pending is not None else None

    @latch.setter
    def latch(self, value):
        if value is not None:
            record = self.retain()
            record.latch = value
            self.note_fault(value["fault"], value.get("session"))
        elif self.pending is not None:
            self.pending.latch = None

    @property
    def replay(self):
        return self.pending.replay if self.pending is not None else None

    @replay.setter
    def replay(self, value):
        if value is not None:
            self.retain(value.get("tool")).replay = value
        elif self.pending is not None:
            self.pending.replay = None

    def note_fault(self, fault, session):
        record = self.retain()
        sequence = self.host._fault_sequence
        self.fault_receipts[fault] = weakref.ref(record)
        if any(entry.sequence == sequence for entry in record.faults):
            return
        record.faults.append(FaultEntry(sequence, fault.category, fault.reason, fault.retry,
                                       fault.head, fault.unit, fault.slot, session))
        if fault.category == INTERNAL_ERROR:
            if record.internal_error_id is None:
                record.internal_error_id = 'job-%d:error-%d' % (record.generation, sequence)
            record.internal_resolved = False

    def has_recorded_fault(self, fault):
        """Identity receipt scoped to this pause, including a latch already consumed by a checkpoint.

        Weak keys and values retain neither old exception objects nor completed pause records.
        Similar text is not evidence that two observations are the same event.
        """
        receipt = self.fault_receipts.get(fault)
        record = self.pending
        return (record is not None and receipt is not None and receipt() is record
                and record.generation == self.host._job_generation
                and record.job_identity == self.host._job_identity())

    def acknowledge(self, through_sequence):
        if self.pending is not None:
            for entry in self.pending.faults:
                if entry.sequence <= through_sequence:
                    entry.resolved = True

    def status(self):
        record = self.pending
        if record is None:
            return None
        coordinator = self.host.coordinator
        blocked = bool(coordinator is not None and (
            any(coordinator.stop_pending.values()) or coordinator.has_unconfirmed_printer_motion()))
        replay = record.replay
        status = {"generation": record.generation, "job_identity": list(record.job_identity),
                "required_tool": record.required_tool, "last_good_tool": record.last_good_tool,
                "state": "resuming" if self.running else "paused",
                "terminal_state": "STOPPED_POSITION_UNCONFIRMED",
                "blocking_flags": (["STOP_UNCONFIRMED"] if blocked else [])
                                  + (["INTERNAL_ERROR_HOLD"] if record.handoff_hold or
                                     (record.internal_error_id is not None and not record.internal_resolved) else []),
                "vendor_pause_attempted": record.vendor_pause_attempted,
                "faults": [entry.status() for entry in record.faults],
                "replay": None if replay is None else {
                    "command": replay["macro"], "raw": replay["raw"],
                    "completed": bool(replay.get("replayed")),
                    "refresh_completed": bool(replay.get("refresh_done"))}}
        if record.resume_state_error is not None:
            status["resume_state_error"] = record.resume_state_error
        if record.handoff_interrupted:
            status["handoff"] = (record.continuation.status() if record.continuation is not None else
                                  {"completed": False, "restartable": False,
                                   "reason": "vendor continuation has no declared partial-restart contract"})
        if record.handoff_cleanup_error is not None:
            status["handoff_cleanup_error"] = record.handoff_cleanup_error
        if record.internal_error_id is not None:
            status["internal_error"] = {"id": record.internal_error_id,
                                        "retry_used": record.internal_retry_used,
                                        "resolved": record.internal_resolved}
        if record.interruption_state_error is not None:
            status["pause_evidence_error"] = record.interruption_state_error
        return status

    def retain(self, required_tool=None, pause=None, replay=None):
        """Capture unfinished print work when it fails, before an operator can clear its view."""
        host = self.host
        if (self.pending is None or self.pending.generation != host._job_generation
                or self.pending.job_identity != host._job_identity()):
            self.pending = PauseRecord(host._job_generation, required_tool,
                                         dict(pause) if pause else None,
                                         dict(replay) if replay else None,
                                         host.last_error, host._fault_sequence, host.error_revision)
            self.pending.job_identity = host._job_identity()
            self.pending.last_good_tool = host._resume_tool()
        else:
            if self.pending.required_tool is None:
                self.pending.required_tool = required_tool
            if self.pending.pause is None and pause:
                self.pending.pause = dict(pause)
            if self.pending.replay is None and replay:
                self.pending.replay = dict(replay)
        return self.pending

    def _stop_unreleased_assist(self, gcmd, attempt, previous_ids, current, original):
        """A failed preparation must not leave its newly restored assist running."""
        host = self.host
        coordinator = host.coordinator
        if (coordinator is None or not current() or host.printer.is_shutdown()
                or not host._resume_is_paused()):
            return
        owner_ids = {owner["id"] for owner in coordinator.buffer_status().values()} - previous_ids
        if not owner_ids:
            return
        try:
            coordinator.stop_buffers("RESUME did not release the paused print",
                                     owner_ids=owner_ids, scope_check=current)
        except Exception as exc:
            logging.exception("openace: stopping prepared RESUME assist failed")
            secondary = [exc]
            message = "RESUME assist cleanup raised %s: %s" % (type(exc).__name__, exc)
            if current():
                try:
                    coordinator.hold_assist_cleanup(owner_ids, message, scope_check=current)
                except Exception as hold_error:
                    secondary.append(hold_error)
                    logging.exception("openace: retaining RESUME assist cleanup evidence failed")
            if current():
                try:
                    host._fault_sequence += 1
                    self.note_fault(OpenACEFault(INTERNAL_ERROR, message, retry=RETRY_AFTER_RECOVERY), None)
                    attempt.internal_error_id = attempt.internal_error_id or "job-%d:error-%d" % (
                        attempt.generation, host._fault_sequence)
                    attempt.internal_resolved = False
                    host.last_error, host.error_scope = message, "filament"
                except Exception as evidence_error:
                    secondary.append(evidence_error)
                    logging.exception("openace: recording RESUME cleanup failure failed")
                try:
                    gcmd.respond_raw("!! openace: %s; the print stays paused; run OPENACE_RECOVER" % message)
                except Exception as reporting_error:
                    secondary.append(reporting_error)
                    logging.exception("openace: reporting RESUME cleanup failure failed")
            # Correlation and response publication are cleanup too. Neither
            # may replace the original native safety error or hide a new one.
            if original is not None and host.printer_actions.is_safety_exception(original):
                raise original from exc
            critical = next((error for error in secondary
                             if host.printer_actions.is_safety_exception(error)), None)
            if critical is not None:
                if critical is exc and original is None:
                    raise
                raise critical from (original if original is not None else exc)

    def _stage(self, stage):
        """Say where an accepted RESUME is, for a screen: openACE's own filament work, then the
        printer's own resume (heat and return), then nothing. Published at once, not at the next tick
        (owner 2026-11-28: the screen showed 'paused' with Resume enabled for 35 s after the press)."""
        self.stage = stage
        refresh = getattr(self.host, "_publish", None)
        if refresh is not None:
            try:
                refresh()
            except Exception:
                pass

    def run(self, gcmd, vendor):
        host = self.host
        if self.running:
            gcmd.respond_info("openace: RESUME is already in progress")
            return
        host._reconcile_print_state()
        if not host._resume_is_paused():
            establish = getattr(host, "establish_resume_pause", None)
            if establish is None or not establish(gcmd):
                gcmd.respond_info("openace: print is not paused; RESUME did nothing")
                return
        generation = host._job_generation
        coordinator = host.coordinator
        pause = getattr(coordinator, "paused", None)
        if self.pending is None or self.pending.generation != generation:
            replay = host._interrupted_start
            tool = pause.get("tool") if pause else None
            if tool is None and replay is not None:
                tool = replay.get("tool")
            if tool is None:
                tool = host._resume_tool()
            self.pending = PauseRecord(generation, tool, dict(pause) if pause else None,
                                         dict(replay) if replay else None, host.last_error,
                                         host._fault_sequence, host.error_revision)
            self.pending.job_identity = host._job_identity()
            self.pending.last_good_tool = host._resume_tool()
        attempt = self.pending
        start_establishes_tool = (attempt.replay is not None
                                 and attempt.replay.get("macro") in
                                 getattr(getattr(host, "adapter", None), "VENDOR_START_MACROS", ())
                                 and attempt.replay.get("tool") is None)
        if attempt.required_tool is None and not start_establishes_tool:
            attempt.required_tool = (pause.get("tool") if pause else None)
            if attempt.required_tool is None and host._interrupted_start is not None:
                attempt.required_tool = host._interrupted_start.get("tool")
            if attempt.required_tool is None:
                attempt.required_tool = host._resume_tool()
        if attempt.pause is None and pause:
            attempt.pause = dict(pause)
        attempt.error = host.last_error
        attempt.fault_sequence = host._fault_sequence
        attempt.error_revision = host.error_revision
        previous_assist_ids = ({owner["id"] for owner in coordinator.buffer_status().values()}
                               if coordinator is not None else set())
        self.running = True
        self._stage("filament")
        def same_attempt():
            # Every port may yield. Generation alone does not identify a pause: cancellation
            # can clear it without changing the generation, and a callback can replace it.
            return (host._job_generation == generation and host.job_active
                    and self.pending is attempt and host._job_identity() == attempt.job_identity)

        def unchanged():
            return (same_attempt() and host._pending_fault is None
                    and host._fault_sequence == attempt.fault_sequence)

        try:
            destination = resolve(attempt.required_tool, host._job_map, host.store.default_map)
            plan_query = getattr(host.printer_actions, "resume_continuation_plan", None)
            plan = (plan_query(gcmd.get_command_parameters(), destination.head)
                    if attempt.continuation is not None and plan_query is not None
                    and destination is not None else None)
            if not same_attempt():
                return
            if attempt.continuation is not None and (plan is None or not attempt.continuation.matches(plan)):
                gcmd.respond_raw("!! openace: the qualified RESUME contract or action inputs changed; "
                                 "the print stays paused; restore its original continuation contract")
                return
            # Refusal audit 2026-11-28 (rule: nothing may kill a print). An interrupted vendor RESUME
            # with no staged plan used to refuse every later RESUME with "restart the job": one
            # failed handoff of any kind ended the print. The printer's RESUME is restartable (it
            # restores the saved state and does nothing when not paused), so it is simply run again;
            # the worst case is a second priming blob.
            # A retained required-tool record survives CLEAR_PAUSE and intervening standalone
            # unloads. Coordinator pause is only the admission view used by existing workflows.
            host._resume_required_tool = attempt.required_tool
            if not host._prepare_resume(gcmd):
                return
            if not unchanged():
                gcmd.respond_raw("!! openace: the job or fault changed during recovery; the print stays paused")
                return
            if not host._resume_validate_tool(gcmd):
                return
            if not unchanged():
                gcmd.respond_raw("!! openace: the job or fault changed during final tool validation; the print stays paused")
                return
            attempt.internal_resolved = True
            self.acknowledge(attempt.fault_sequence)
            attempt.preparation_complete = True
            if not host._resume_prepare_handoff(gcmd):
                return
            if not unchanged():
                gcmd.respond_raw("!! openace: the job or fault changed during handoff preparation; the print stays paused")
                return
            # Startup replay can establish the required tool during preparation. Qualify the
            # actual destination only now, and requalify retained receipts after every yielding
            # preparation port. Never attach a new cursor to an old opaque interruption.
            destination = resolve(attempt.required_tool, host._job_map, host.store.default_map)
            plan = (plan_query(gcmd.get_command_parameters(), destination.head)
                    if plan_query is not None and destination is not None else None)
            if not unchanged():
                gcmd.respond_raw("!! openace: the job or fault changed during continuation qualification; the print stays paused")
                return
            if attempt.continuation is not None and (plan is None or not attempt.continuation.matches(plan)):
                gcmd.respond_raw("!! openace: the qualified RESUME contract or action inputs changed; "
                                 "the print stays paused; restore its original continuation contract")
                return
            if plan is not None and attempt.continuation is None:
                attempt.continuation = ContinuationJournal(plan)
            try:
                attempt.handoff_interrupted = True
                self.handoff_boundary = attempt
                self._stage("printer")
                if attempt.continuation is None:
                    vendor(gcmd)
                else:
                    def ready():
                        if not unchanged() or not host._resume_validate_tool(gcmd) or not unchanged():
                            return False
                        current_plan = plan_query(gcmd.get_command_parameters(), destination.head)
                        return unchanged() and attempt.continuation.matches(current_plan)
                    result = attempt.continuation.run(
                        lambda stage: host.printer_actions.run_resume_stage(
                            stage, gcmd, destination.head, attempt.print_intent, attempt.resume_states),
                        same_attempt, ready, revision_key=lambda: self.repair_revision(attempt))
                    if not same_attempt():
                        return
                    if not result.ok:
                        host._resume_hold_handoff(gcmd, result.reason)
                        gcmd.respond_raw("!! openace: RESUME continuation is held: %s" % result.reason)
                        return
                # Native RESTORE queues its return MOVE. The command mutex keeps the reader from
                # dispatching the next line until this barrier returns; macro return alone proves
                # neither arrival nor a safe handoff. Keep the pause record through this yield.
                if same_attempt():
                    settled, reason = host.printer_actions.settle_motion()
                    if not same_attempt():
                        return  # the barrier yielded; never contain another job's pause
                    if not settled:
                        host._resume_hold_handoff(gcmd, "RESUME return motion unconfirmed: " + reason)
                        gcmd.respond_raw("!! openace: RESUME return motion is unconfirmed; the print stays paused: "
                                         + reason)
                        return
            except Exception as exc:
                self.handoff_boundary = None
                owned = (isinstance(exc, host.ResumeInterrupted) and exc.attempt is attempt
                         and isinstance(exc.fault, OpenACEFault))
                if host._job_generation == generation and host.job_active and self.pending is attempt:
                    if owned and host._pending_fault is None:
                        host._fault_sequence += 1
                        host._pending_fault = {"fault": exc.fault, "generation": generation,
                                               "session": exc.fault.session}
                    attempt.handoff_failures += 1
                    try:
                        host._resume_hold_handoff(gcmd, "%s: %s" % (type(exc).__name__, exc))
                    except Exception as cleanup_error:
                        logging.exception("openace: RESUME containment failed")
                        original_critical = (host.printer.is_shutdown() or
                                             (isinstance(exc, host.printer.command_error) and not owned))
                        if original_critical:
                            raise exc from cleanup_error
                        if host.printer.is_shutdown() or isinstance(cleanup_error, host.printer.command_error):
                            raise cleanup_error from exc
                if owned and not host.printer.is_shutdown():
                    gcmd.respond_raw("!! openace: RESUME interrupted: %s; the print stays paused" % exc.fault.describe())
                    return
                # Unclassified Klipper command errors are not declared recoverable by message.
                if host.printer.is_shutdown() or isinstance(exc, host.printer.command_error):
                    raise
                gcmd.respond_raw("!! openace: vendor RESUME failed; the print stays paused: %s" % exc)
                return
            finally:
                self.handoff_boundary = None
            if not same_attempt():
                return
            if not unchanged():
                # Vendor RESUME can yield too. The latch's native suspension is retained; no
                # unconditional final clear is permitted after this yield.
                gcmd.respond_raw("!! openace: the job or fault changed during RESUME; continuation was not accepted")
                host._resume_hold_handoff(gcmd, "a new fault arrived during the vendor handoff")
                return
            valid = host._resume_validate_tool(gcmd)
            if not same_attempt():
                return  # never overwrite a replacement job's pause record
            if not unchanged() or not valid:
                host._resume_hold_handoff(gcmd, "required-tool evidence or fault changed during the vendor handoff")
                return
            if host._resume_is_paused():
                gcmd.respond_raw("!! openace: the vendor RESUME did not continue the print; the pause is retained")
                host._resume_hold_handoff(gcmd, "the vendor handoff returned without continuing the print")
                return
            if (host.error_scope == "filament" and host.error_revision == attempt.error_revision
                    and host._fault_sequence == attempt.fault_sequence):
                host.last_error = None
            host._interrupted_start = None
            host.retire_warnings()                 # the print continues: earlier complaints are history
            self.pending = None
        finally:
            try:
                self._stop_unreleased_assist(gcmd, attempt, previous_assist_ids,
                                            same_attempt, sys.exc_info()[1])
            finally:
                if self.pending is attempt and host._job_generation == generation:
                    if coordinator is not None and coordinator.paused is None and attempt.pause is not None:
                        coordinator.paused = dict(attempt.pause)
                host._resume_required_tool = None
                self.running = False
                self._stage(None)
