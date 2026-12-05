"""Abort and recovery: stop what can be stopped, confirm it stopped, never guess identity."""
from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Optional, Set, Tuple

from .wording import retry_words
from ..interfaces.types import (SENSOR_MOTION, SENSOR_NONE, Event, EventKind)
from ..interfaces.types import slot_presence_refusal
from ..model.lane_data import identity_key
from ..model.loaded import Evidence, FilamentIdentity, HeadLoad
from ..model.topology import Destination
from .operations import Abort, HoldForOperator, OperationManager
from .reservations import unit_keys
from .assist_state import ASSIST_DROPPED
from .scheduler import WaitPurpose
from .typed_failure import DEVICE_ERROR_CAUSES, slot_reading


@dataclass
class RecoveryReport:
    ok: bool
    # What recovery could not settle yet, as plain physical preconditions -- never a question about
    # what is in a head (RB-28).
    waiting: List[str] = field(default_factory=list)
    applied: List[str] = field(default_factory=list)


class RecoveryMixin:
    def _slot_grips(self, d) -> bool:
        return self._strand_hold(d) == "grips"      # the predicate selection and unload use

    def hold_external_printer_motion(self, op_id: str, reason: str) -> None:
        """A vendor handoff may have queued moves before raising, outside an operation body."""
        self.operation_manager.adopt_hold(op_id, None, reason=reason)
        self.operation_manager.ensure_lease(op_id, ("printer:motion",))

    def _init_recovery(self) -> None:
        self.last_error = None  # type: Optional[str]
        self.operation_manager = OperationManager(self.printer)
        self._unexpected_observations = {}  # latest event per configured unit/slot, not an event log
        self._replaced_unit_stops = {}      # unit id -> the previous device whose stop is unconfirmed
        self.automatic_press = False        # set while openACE itself presses RESUME (runout auto-load)

    @property
    def stop_pending(self):
        """Read-only derived unit-stop view retained as public status schema."""
        return {unit_id: self.operation_manager.unit_pending(unit_id)
                for unit_id in self.units}

    def _mark_stop_pending(self, unit_id: str, op_id: Optional[str] = None, slot: Optional[int] = None):
        key = (self.operation_manager.owner_for_scope(op_id) if op_id else None) \
            or op_id or "stop:%s" % unit_id
        existed = self.operation_manager.handle(key) is not None
        operation = self.operation_manager.ensure(key, None, "stop-hold")
        if slot is not None:
            operation.track_slot(unit_id, slot)
        unit = self.units.get(unit_id)
        if unit is not None:
            lease_slot = slot if slot is not None else 0
            self.operation_manager.ensure_lease(
                key, unit_keys(unit_id, lease_slot, unit.capabilities()))
        self.operation_manager.add_unresolved(key, unit_id)
        # A synthetic stop owner has no workflow body that will later choose HoldForOperator. It is
        # a recovery obligation from birth, not an active workflow. Existing workflow owners remain
        # active until their own terminal decision incorporates this obligation.
        if not existed:
            self.operation_manager.hold(key, (unit_id,))

    def hold_stops_of_replaced_unit(self, unit_id: str, previous: str) -> None:
        """Review of AUD-05 A1: another ACE now answers as `unit_id`, while the previous one had a stop
        it never confirmed. Stop obligations are keyed by unit id, so the new device must not confirm
        them: the previous ACE may still be feeding. They stay, with a critical alert, until that ACE
        is back (`release_stops_of_replaced_unit`) or the person's next press after the alert was
        shown (`_recover_obligations`; no restart, which would end a paused print)."""
        if self.operation_manager.unit_pending(unit_id):
            self._replaced_unit_stops[unit_id] = {"previous": str(previous), "shown": False}

    def release_stops_of_replaced_unit(self, unit_id: str) -> None:
        self._replaced_unit_stops.pop(unit_id, None)

    def replaced_unit_stops(self) -> dict:
        return {unit_id: held["previous"] for unit_id, held in self._replaced_unit_stops.items()
                if self.operation_manager.unit_pending(unit_id)}

    def _replaced_stop_text(self, unit_id: str) -> str:
        held = self._replaced_unit_stops.get(unit_id) or {}
        return ("the ACE that was connected as unit %s before (%s) has not confirmed that it stopped and "
                "may still be feeding; power it off or unplug it, then press Resume"
                % (unit_id, held.get("previous")))

    def _retry_words(self) -> str:
        return retry_words(self)

    def settle_stops(self, *unit_ids) -> str:
        """Public form of `_settle_stops` for the binding's own guards (unit edits)."""
        return self._settle_stops(*unit_ids)

    def _settle_stops(self, *unit_ids) -> str:
        """The next press does the next sensible thing (owner): an unconfirmed stop is confirmed now,
        as recovery would, before the action is refused for it. Returns the refusal that remains."""
        refusal = self._unit_stop_refusal(*unit_ids)
        busy = getattr(self, "has_active_operations", None)
        if not refusal or (busy is not None and busy()) or self.operation_manager.blocks_submission():
            return refusal                 # someone else's work owns these stops
        report = RecoveryReport(True)
        try:
            self._recover_obligations(report)
        except Exception:
            logging.exception("openace: settling unconfirmed stops failed")
        for line in report.applied:
            if line.startswith("cleared the error on "):
                describe = getattr(self.config, "source_label", None)
                what = line[len("cleared the error on "):]
                try:
                    unit_id, slot = what.split(":")
                    from ..model.topology import Destination
                    head = self.topology.head_for_slot(unit_id, int(slot))
                    what = describe(Destination(head, unit_id, int(slot))) if describe and head else what
                except Exception:
                    pass
                logging.warning("openace: cleared an error on %s before going on", what)
        return self._unit_stop_refusal(*unit_ids)

    def _unit_stop_refusal(self, *unit_ids) -> str:
        """Unify coordinator and driver's obligations BEFORE admitting any action.

        Idle wire status is not stop confirmation. Driver obligations can exist before a failure
        callback reaches this coordinator; request expiry must not make those obligations disappear.
        Promote them to recovery work, never clear them as a side effect of an admission check.
        """
        blocked = []
        for unit_id in dict.fromkeys(unit_ids):
            unit = self.units.get(unit_id)
            if unit is None:
                blocked.append("unit %s is no longer configured" % unit_id)
                continue
            slots = unit.stop_obligations()
            unresolved = self.operation_manager.unit_pending(unit_id)
            if slots or unresolved:
                self._mark_stop_pending(unit_id, slot=slots[0] if slots else None)
            if self.operation_manager.unit_pending(unit_id) and unit_id in self._replaced_unit_stops:
                blocked.append(self._replaced_stop_text(unit_id))
            elif self.operation_manager.unit_pending(unit_id):
                blocked.append("unit %s has an unresolved stop (it has not confirmed that it stopped%s); "
                               "check its connection, then %s"
                               % (unit_id, " on slots %s" % (list(slots),) if slots else "", self._retry_words()))
        return "; ".join(blocked)

    def abort_status(self) -> dict:
        """Abort scope and the last unexpected-motion observation per source slot.

        A resolved observation remains historical diagnostics; it does not keep the abort latched.
        Independent head-assessment questions are not stop or motion obligations.
        """
        reason = self.operation_manager.abort_reason()
        return {"requested": bool(reason), "reason": reason,
                "scopes": sorted(self.operation_manager.aborting_operations()),
                "observations": [dict(value) for _, value in sorted(self._unexpected_observations.items())]}

    def abort_reason(self) -> str:
        return self.operation_manager.abort_reason()

    def preserve_unit_stop_obligations(self, *unit_ids) -> str:
        """Import driver-owned stop obligations before a reconnect replaces the unit object."""
        return self._unit_stop_refusal(*unit_ids)

    # ----- operation registry -----
    def active_operations(self):
        """Typed operation summaries for shutdown and status checks."""
        return self.operation_manager.active_statuses()

    def has_unconfirmed_printer_motion(self) -> bool:
        """Printer barriers can be unresolved even with zero unit-stop obligations.

        Expose this evidence query without making status readers inspect operation records.
        """
        return bool(self.operation_manager.motion_holds())

    def operation_statuses(self):
        return self.operation_manager.statuses()

    def operation_sources(self):
        return self.operation_manager.tracked_slots()

    def has_active_operations(self):
        return bool(self.operation_manager.active_statuses())

    def register_shutdown_obligation(self, op_id, unit_id):
        self._mark_stop_pending(unit_id, op_id)

    # ----- abort -----
    def abort(self, op_id: str, reason: str, head: Optional[str] = None) -> str:
        """Stop what can be stopped and confirm it. Returns the reason as reported: a sensor restore
        that failed on the way out is appended to it (R-runout), never raised."""
        plan = self.operation_manager.mark_aborting(op_id, head)
        self._take_deferred_stop(op_id)          # a held stop ends with its operation, however it ends
        note = self.operation_manager.restore_quieted(op_id)
        if note:
            reason = "%s; %s" % (reason, note)
        self.last_error = reason
        self.operation_manager.end_printer(op_id)
        # This operation is now DOING its abort, so the abort no longer applies to it (R37): the stop
        # confirmations below must be allowed to wait, and the flag clears when the last aborted
        # operation reaches its terminal state rather than lingering into the next one.
        self._finish_abort(op_id)
        if head is not None:
            # A change that moved filament recorded that itself (in-transit, before the first motion);
            # an abort before any motion leaves what the head holds exactly as it was.
            self._head_tool.pop(head, None)
        self.scheduler.cancel_operation(op_id)
        for h, owner in list(self.buffer_owners.items()):
            if owner.abort_scope == op_id or h == head:
                self._stop_buffer(h)
        self.operation_manager.clear_assist_tokens(op_id)
        unresolved = set()  # type: Set[str]
        for unit_id, slot in plan.slots:
            unit = self.units[unit_id]
            if not unit.snapshot().connected:
                unresolved.add(unit_id)
                continue
            if not self._confirmed_stop(unit, slot, op_id + ":abort_stop"):
                unresolved.add(unit_id)
                continue
            if unit.snapshot().slots[slot].motion == "assisting" and \
                    not self._confirmed_stop(unit, slot, op_id + ":abort_assist_off", assist=True):
                unresolved.add(unit_id)
        if unresolved:
            for unit_id in unresolved:
                self.operation_manager.add_unresolved(op_id, unit_id)
        motion_holds = self.operation_manager.motion_holds(op_id)
        if unresolved or motion_holds:
            # Held, not released. An unconfirmed ACE stop and an unconfirmed toolhead are the same kind
            # of obligation: openACE is still waiting for evidence, and until it has it the resources
            # this operation was using are not available to anything else.
            motion_reason = motion_holds[0][1] if motion_holds else ""
            self.operation_manager.finish(
                op_id, HoldForOperator(reason, tuple(sorted(unresolved)), motion_reason))
        else:
            self.operation_manager.finish(op_id, Abort(reason))
        if self.operation_manager.ready_to_resolve(op_id):
            self.operation_manager.resolve(op_id, reason)
        self._finish_abort(op_id)  # an abort arriving during the stop wait ends here too
        return reason

    # ----- printer submissions -----
    def _register_submission(self, sub: str, op_id: str, session: int) -> int:
        """Record what a printer request belongs to, ONCE, at submission (R46). Returns its index."""
        return self.operation_manager.register_submission(op_id, sub, session)

    # ----- printer events -----
    def on_printer_event(self, ev: Event) -> None:
        """Record what the adapter said about MOTION, then let the waiter machinery have the event.

        A waiter that has already timed out or been cancelled drops the event it was waiting for, and
        before this the motion evidence went with it: a macro that overran its action timeout and then
        failed its barrier left `abort()` releasing `printer:motion` on the strength of an event nobody
        read. What the adapter says about motion is not addressed to a waiter -- it is addressed to the
        coordinator -- so it lands whether or not anyone is still listening (sign-off finding 3, the
        partner's second pass).
        """
        self._note_motion_event(ev)
        self.scheduler.deliver(ev)

    def _note_motion_event(self, ev: Event) -> None:
        op_id = self.operation_manager.submission_owner(ev.op_id)
        result = self.operation_manager.note_printer_event(
            ev, EventKind.ACTION_DONE, EventKind.ACTION_FAILED)
        if result == "cleared" and op_id is not None:
            # Release only what is already held AFTER an abort, and only when nothing else holds it --
            # an unconfirmed ACE stop on this operation keeps every one of its reservations, because
            # the toolhead being idle says nothing about a unit that may still be feeding.
            touched = {unit for unit, _slot in self.operation_manager.slots(op_id)}
            if self.operation_manager.ready_to_resolve(op_id) \
                    and not any(self.operation_manager.unit_pending(unit) for unit in touched):
                self.operation_manager.resolve(op_id)

    # ----- unit events -----
    def on_unit_event(self, ev: Event) -> None:
        self._on_buffer_event(ev)
        if ev.kind == EventKind.MOTION_FAULT and ev.data.get("unexpected_motion"):
            unit = self.units.get(ev.source)
            if unit is None or unit.snapshot().session != ev.session:
                return
            slot = ev.data["slot"]
            key = "unexpected:%s:%s" % (ev.source, slot)
            if 0 <= slot < unit.capabilities().slots:
                self._unexpected_observations[(ev.source, slot)] = {
                    "source": ev.source, "slot": slot, "session": ev.session, "seq": ev.seq,
                    "reason": ev.data["reason"], "owner": key, "resolved": False}
            self.operation_manager.adopt_hold(
                key, None, ((ev.source, slot),), (ev.source,))
            self.operation_manager.ensure_lease(
                key, unit_keys(ev.source, slot, unit.capabilities()))
            # RB-28 (Invariant S): the slot that moved is the source in play for the head whose record
            # names it; any other head on the unit keeps its record. The moved slot itself is out of
            # rest when it is not that head's source.
            moved = Destination(self.topology.head_for_slot(ev.source, slot) or "", ev.source, slot)
            owner = moved.head and self.loaded.get(moved.head)
            if owner and owner.destination == moved:
                if not owner.moving:
                    self.loaded.mark_uncertain(moved.head, moved, moved=True)
            elif moved.head:
                self.loaded.set_parked(moved, None)
            self.request_abort(ev.data["reason"])
            if self.config.assist_fault is not None:
                self.config.assist_fault(ev.data["reason"], ev.source)
        if ev.kind == EventKind.CONNECTION_LOST:
            # The link is gone, the filament is where it was: keep the heads' destinations as
            # historical records for recovery to corroborate by the sensor (operator, 2026-09-20).
            # Provenance stays too, so the purge after the reconnect is the slicer's volume.
            self.loaded.demote_unit_to_persisted(ev.source)
            for op_id in self.operation_manager.operations_for_unit(ev.source):
                self.operation_manager.add_unresolved(op_id, ev.source)
            # Only waits that can depend on the lost unit end. An operation that neither moved a slot
            # on it nor reserved it carries on (hardware, 2026-11-29: a USB hub reset dropped ACE B
            # for a moment and ACE A's pull-back on another head's swap was cancelled with it). A wait
            # survives only if some operation owns it and nothing on its operation chain (an
            # operation and its sub-steps) uses the lost unit.
            lost = ev.source
            keep = lambda waiter: self.operation_manager.survives_unit_loss(waiter.operation_id, lost)
            self.scheduler.cancel_unless("unit %s disconnected" % lost, keep)
        elif ev.kind == EventKind.SLOT_INSERTED:
            snap = self.units[ev.source].snapshot()
            ident = snap.slots[ev.data["slot"]].identity
            if ident is not None and ident.source == "rfid":
                self.identities["%s:%d" % (ev.source, ev.data["slot"])] = ident
            # RB-25 (owner decision 2026-11-30 point 1): the ACE loaded a spool into the slot, so it is
            # at a clean rest: any parked record goes, and its next load may correct its head distance.
            noted = getattr(self, "note_slot_inserted", None)
            if noted is not None:
                noted(ev.source, ev.data["slot"])
            self._settle_refilled_slot(ev.source, ev.data["slot"])
        elif ev.kind == EventKind.SLOT_REMOVED:
            # Operator (2026-09-20, widened 2026-11-27): an emptied slot keeps its filament details,
            # in a print or out of one. A spool pulled and pushed back is almost always the same spool,
            # a paused print resumes without re-declaring it, and a slot that ran out still says what
            # it held. An RFID read on insertion, or an edit, replaces them.
            for op_id in self.operation_manager.operations_for_slot(ev.source, ev.data["slot"]):
                if op_id in {o.owner_id for o in self.buffer_owners.values()}:
                    continue  # persistent owners retain their obligation until explicit assist-off
                if (self.operation_manager.head(op_id) is None
                        and self.operation_manager.is_held(op_id)):
                    # Synthetic recovery holds have no executing workflow body.  Keep their unit
                    # obligation for RECOVER without cancelling waits owned by another operation.
                    continue
                self.abort(op_id, "slot %s:%d removed mid-operation" % (ev.source, ev.data["slot"]),
                           self.operation_manager.head(op_id))

    def _settle_refilled_slot(self, unit_id, slot):
        """RB-28 §2.4: a slot a head record names was refilled (its flag went empty -> present). The
        new spool sits at rest. Idle with the head sensor clear: the head is empty, and the new spool
        loads normally. Idle with the sensor present: the old tail is still in the head; the record
        stays, and the next change's pull-back leaves the sensor present, which is P2. Never during a
        print (the runout chain owns that) or while an operation uses the head."""
        head = self.topology.head_for_slot(unit_id, slot)
        if head is None or head not in self.topology.heads:
            return
        load = self.loaded.get(head)
        named = Destination(head, unit_id, slot)
        if load.destination != named or load.moving:
            return
        job_active = getattr(self.config, "job_active", None)
        if (job_active is not None and job_active()) or self.operation_manager.head_in_flight(head):
            return
        caps = self.printer.capabilities().heads.get(head)
        if caps is None or not caps.toolhead_sensor:
            return
        if self.printer.read_presence(head) is False:
            self.loaded.set(head, HeadLoad.empty(Evidence.TOOLHEAD_SENSOR))
            self._head_tool.pop(head, None)

    # ----- recover -----
    def recover(self, head: Optional[str] = None) -> RecoveryReport:
        """Confirm stops, clear latched errors and settle heads by their sensors (P0). Never asks what is
        in a head (RB-28): what it cannot settle it reports as `waiting`, in plain physical terms."""
        report = RecoveryReport(True)
        self._recover_obligations(report)
        self._recover_heads(report, head)
        return report

    def _recovery_motion(self, unit, slot, sub, issue, timeout_s):
        """The single recovery-motion wait primitive; its waiter is never subject to a workflow guard."""
        return self._motion(unit, slot, sub, issue, timeout_s, wait_purpose=WaitPurpose.RECOVERY)

    def _recover_obligations(self, report: RecoveryReport) -> None:
        """Steps 1, 1b and 2: pending stops, the motion barrier, and the releases they earn. Split from
        the head assessment."""
        self._unit_stop_refusal(*self.units)
        # 0. clear latched device errors first (live 2026-09-26). A slot the unit REPORTS in error cannot
        # have a stop confirmed -- a stop does not clear an ACE error -- so without this, recovery waits
        # on a confirmation that never comes and only a power cycle gets out.
        uncleared = set()   # units with a slot still in error: a stop there can never confirm (Codex)
        for unit_id, unit in self.units.items():
            snap = unit.snapshot()
            recovers = unit.capabilities().recovers_errors
            if not snap.connected:
                continue
            for slot in [s.index for s in snap.slots if s.motion == "error"]:
                if not recovers:
                    # A unit that cannot clear its own errors gets the stop pass below as before; for
                    # those, a stop is what ends an error.
                    self._mark_stop_pending(unit_id, "recover:error:%s" % unit_id, slot)
                    continue
                sub = "recover:clear_error:%s:%d" % (unit_id, slot)
                motion = self._recovery_motion(
                    unit, slot, sub,
                    lambda s, slot=slot, unit=unit: unit.recover_error(slot, s),
                    self.config.stop_confirm_s + 10)
                if motion.ok:
                    report.applied.append("cleared the error on %s:%d" % (unit_id, slot))
                    self._mark_stop_pending(unit_id, "recover:error:%s" % unit_id, slot)
                else:
                    report.ok = False
                    uncleared.add(unit_id)
                    self._mark_stop_pending(unit_id, "recover:error:%s" % unit_id, slot)
                    entry = next((s for s in unit.snapshot().slots if s.index == slot), None)
                    report.waiting.append("%s:%d error could not be cleared (%s); power-cycle the unit "
                                            "(unit fault %r, %s; possible causes: %s)"
                                            % (unit_id, slot, motion.reason, unit.snapshot().fault,
                                               slot_reading(entry), DEVICE_ERROR_CAUSES))
        # The next press after the alert was shown is the person's word that the previous ACE is off
        # (the lost-strand pattern): the hold goes, and the ACE answering now confirms the stop.
        # Only a person's press counts: openACE's own automatic RESUME neither shows nor releases.
        person = not getattr(self, "automatic_press", False)
        for unit_id, held in list(self._replaced_unit_stops.items()):
            if not self.operation_manager.unit_pending(unit_id) or (held["shown"] and person):
                self._replaced_unit_stops.pop(unit_id)
        replaced = self.replaced_unit_stops()
        for unit_id in replaced:
            if person:
                self._replaced_unit_stops[unit_id]["shown"] = True
        uncleared.update(replaced)            # the device answering now is not the one that owes the stop
        for h, owner in list(self.buffer_owners.items()):
            # A unit whose error could not be cleared keeps its uncertain owner until the power cycle: a
            # stop sent into that error can never confirm (Codex, 2026-09-27).
            # TIP-02 §3.3 (T12): an ASSIST_DROPPED owner too; step 0 has just cleared its slot.
            if owner.state in ("uncertain", ASSIST_DROPPED) and owner.unit not in uncleared:
                self._stop_buffer(h)
        for uid in self.units:
            if self._buffer_mode(self.units[uid]) and self.units[uid].snapshot().connected \
                    and uid not in uncleared and not self.operation_manager.unit_pending(uid) \
                    and not any(o.unit == uid for o in self.buffer_owners.values()):
                if not self._reconcile_buffer_unit(uid):
                    report.ok = False
                    report.waiting.append("unit %s: buffer assist reconciliation failed" % uid)
        # 1. resolve pending stops with correlated/fresh evidence, per unit
        pending_units = self.operation_manager.pending_units() | {
            unit_id for unit_id, unit in self.units.items() if unit.stop_obligations()}
        cleared = set()   # operations whose last evidence obligation was cleared in this pass
        for unit_id in sorted(pending_units):
            if unit_id in replaced:
                report.ok = False
                report.waiting.append(self._replaced_stop_text(unit_id))
                continue
            if unit_id in uncleared:
                continue
            unit = self.units[unit_id]
            if not unit.snapshot().connected:
                report.ok = False
                report.waiting.append("unit %s is disconnected and has not confirmed that it stopped; "
                                        "reconnect it, then %s" % (unit_id, self._retry_words()))
                continue
            # Attempt every slot -- do not short-circuit on the first failure, since each slot needs its
            # own stop command issued regardless of whether an earlier slot's stop was confirmed.
            affected = self.operation_manager.pending_unit_versions(unit_id)
            results = [self._confirmed_stop(unit, slot, "recover:stop:%s:%d" % (unit_id, slot),
                                            assist=False)
                       for slot in range(unit.capabilities().slots)]
            if all(results):
                cleared.update(self.operation_manager.clear_unit_evidence(unit_id, affected))
                for h, owner in list(self.buffer_owners.items()):
                    if owner.unit == unit_id and owner.state != "enabled":
                        self._drop_buffer_owner(h)
                        self.operation_manager.resolve(owner.owner_id)
                if self._buffer_mode(unit):
                    self._buffer_sessions[unit_id] = unit.snapshot().session
                report.applied.append("confirmed all slots stopped on %s" % unit_id)
            else:
                report.ok = False
                report.waiting.append("unit %s: could not confirm stop" % unit_id)
                self._mark_stop_pending(unit_id, "recover:stop:%s" % unit_id)
        # 1b. re-run the motion barrier for any operation whose toolhead state is unknown. Only a
        # barrier that RETURNS is evidence that the machine is idle, so nothing else may clear this.
        obligations = self.operation_manager.recovery_obligations()
        for item in obligations:
            op_id, why = item.op_id, item.motion_reason
            if not why:
                continue
            verify = getattr(self.printer, "verify_motion_stopped", None)
            if verify is None:
                report.ok = False
                report.waiting.append("%s: the printer cannot verify that motion stopped (%s); "
                                        "restart Klipper before printing" % (op_id, why))
                continue
            ok, reason = verify()
            if ok:
                self.operation_manager.resolve_motion_hold(op_id)
                cleared.add(op_id)
                report.applied.append("confirmed the toolhead is idle after %s" % op_id)
            else:
                report.ok = False
                report.waiting.append("%s: %s (%s); the printer stays reserved" % (op_id, reason, why))
        # 2. release operations only when EVERY involved unit AND the printer itself is resolved
        candidates = {item.op_id for item in self.operation_manager.recovery_obligations()} | cleared
        for op_id in sorted(candidates):
            if not self.operation_manager.ready_to_resolve(op_id):
                continue
            # Synthetic unexpected-motion owners enter request_abort's scope just like operations,
            # but only recovery can end them. Finish THIS resolved scope, never clear another running
            # operation's abort or wait for unrelated heads to acquire filament identity evidence.
            self._finish_abort(op_id)
            for observation in self._unexpected_observations.values():
                if observation["owner"] == op_id:
                    observation["resolved"] = True
            self.operation_manager.resolve(op_id)
            report.applied.append("released reservations of %s" % op_id)
        # A new fault may have arrived while the confirmed-stop loop yielded. It was deliberately
        # excluded from `affected`, so protect it after the old holder releases its lease and make the
        # caller rerun recovery rather than reporting a clean result.
        remaining = self.operation_manager.recovery_obligations()
        for item in remaining:
            for unit_id in item.unresolved_units:
                unit = self.units.get(unit_id)
                if unit is None:
                    continue
                slot = next((slot for uid, slot in item.slots if uid == unit_id), 0)
                self.operation_manager.ensure_lease(
                    item.op_id, unit_keys(unit_id, slot, unit.capabilities()))
        if remaining and report.ok:
            report.ok = False
            report.waiting.append(
                "something else needed checking while this ran; %s" % self._retry_words())

    def _recover_heads(self, report: RecoveryReport, head: Optional[str]) -> None:
        """Step 3: reconcile heads with fresh evidence only."""
        heads = [head] if head else list(self.topology.heads)
        for h, d in self.settle_single_route_heads():
            if h in heads:
                report.applied.append("%s: its only route %s; sensor reads filament -> loaded (assumed "
                                      "from that route)" % (h, d))
        for h in heads:
            load = self.loaded.get(h)
            caps = self.printer.capabilities().heads[h]
            # `has_sensor` is the PROMOTION gate and nothing else: only a qualified presence sensor may
            # become `Evidence.TOOLHEAD_SENSOR`. What the operator is SHOWN is a separate question, and
            # `_presence` answers it for an unqualified sensor too (D2, ruling 6).
            has_sensor = caps.toolhead_sensor
            present = self._presence(h, caps)
            if load.destination is not None and not load.destination.is_direct \
                    and load.destination.unit in self.units \
                    and not self.units[load.destination.unit].snapshot().connected:
                report.ok = False
                report.waiting.append("head %s: unit %s disconnected; cannot verify" % (h, load.destination.unit))
                continue
            # Track 1 I7, as amended by the operator (2026-10-04: "trust the head sensor"). A qualified
            # sensor's presence reading is trusted in both directions: a clear reading records the head
            # empty whatever the record said -- a verified or restored load, or an unknown held on
            # purpose. An unreadable sensor is not a reading and settles nothing. Presence never says
            # WHICH filament is there, so a present reading still never relabels a record (F5, R1).
            # The clear reading speaks only for the head: stop obligations were judged above, and
            # nothing here claims the hub or tube is clear.
            if has_sensor and present is None:
                # RB-28 P5: an unreadable sensor is neither a demotion nor a waiver. The record stays,
                # and everything that needs a reading waits for one.
                report.ok = False
                report.waiting.append(self._unreadable_text(h))
                continue
            if has_sensor and load.verified_empty and present is True:
                # R-j: filament openACE did not put there. A single-route head is that route's (P0);
                # otherwise it is sourceless, and the next load or unload identifies it (P1).
                single = self._single_route(h)
                if single is not None and self._settle_from_route(h, single):
                    report.applied.append("%s: its only route %s; sensor reads filament -> loaded "
                                          "(assumed from that route)" % (h, single))
                    continue
                # AUD-05 A12: noted, not a hold. The next load or unload identifies it (P1); a Resume
                # with nothing to load continues on what the sensor reads.
                self.loaded.mark_unknown(h, interrupted=True)
                report.applied.append(self._unloaded_filament_text(h))
                continue
            if has_sensor and present is True and load.moving \
                    and load.destination is not None:
                report.applied.append("%s: an interrupted change left filament from %s at the head; the next "
                                      "selection or OPENACE_UNLOAD pulls it back (and a selection loads again)"
                                      % (h, load.destination))
                continue
            if has_sensor and present is False \
                    and load.evidence in (Evidence.IN_TRANSIT_OUT, Evidence.IN_TRANSIT) \
                    and load.destination is not None and not load.destination.is_direct \
                    and self._slot_grips(load.destination):
                # An incoming filament cut short is kept on record the same way (2026-11-29: Stop during
                # A2's feed; RECOVER recorded the head empty and the next load jammed against A2).
                # The clear reading speaks for the head, not the tube: the change was cut short with this
                # filament on the move, and its slot still holds it.
                report.applied.append("%s: an interrupted change left filament from %s in the tube, short of "
                                      "the head; the next selection or OPENACE_UNLOAD brings it back and "
                                      "unloads it" % (h, load.destination))
                continue
            if has_sensor and present is False:
                held = self.loaded.is_held_unknown(h)
                was = ("recorded loaded from %s" % load.destination if load.state == "loaded"
                       else "held unknown%s" % ("; last source %s" % load.destination
                                                if load.destination is not None else "") if held else "")
                self.loaded.set(h, HeadLoad.empty(Evidence.TOOLHEAD_SENSOR))
                if was:
                    report.applied.append("%s recorded empty: head sensor reads clear (was %s)" % (h, was))
                else:
                    # Never recorded, or a previously established empty: the established empty-head policy.
                    report.applied.append("%s: sensor clear -> empty" % h)
            elif load.state == "loaded" and load.verified:
                continue
            elif load.state == "empty" and load.verified_empty:
                continue
            elif (load.state == "loaded" and load.evidence == Evidence.PERSISTED and has_sensor
                  and present is True and load.destination is not None
                  and self.topology.has_destination(load.destination)
                  and not (load.destination.unit in self.units and slot_presence_refusal(
                      load.destination.unit, load.destination.slot,
                      self.units[load.destination.unit].snapshot().slots))):
                # Operator (2026-09-20): a load that was verified before a restart, whose qualified
                # inlet sensor still reads present, is still that load. The persisted record
                # supplies the identity; the sensor corroborates presence.
                self.loaded.set(h, HeadLoad.loaded(load.destination, load.identity or FilamentIdentity(),
                                                   Evidence.TOOLHEAD_SENSOR))
                report.applied.append("%s: persisted load %s corroborated by sensor presence -> loaded"
                                      % (h, load.destination))
            elif (has_sensor and present is True and load.state == "unknown" and load.destination is None):
                # Sourceless filament at a head with two or more routes: P1 identifies it at the next
                # load or unload. Nobody is asked what it is, and nothing waits on it (AUD-05 A12).
                report.applied.append(self._unloaded_filament_text(h))
            else:
                report.ok = False
                report.waiting.append("head %s: %s" % (h, self._why_unverified(h, caps, present)))

    def _unreadable_text(self, head):
        """RB-28 P5's alert: a physical problem to check, never a question."""
        return "head %s's filament sensor cannot be read. Check it, then press Resume" % head

    def _unloaded_filament_text(self, head):
        """RB-28: what a person reads about filament openACE did not put in a head. Information, not a
        question: the next load or unload identifies it."""
        return ("head %s has filament openACE did not load; it is checked at the next load or unload"
                % head)

    def _single_route(self, head):
        cands = [d for d in self.topology.destinations() if d.head == head]
        return cands[0] if len(cands) == 1 else None

    def _settle_from_route(self, head, d) -> bool:
        """P0: the head's sensor reads filament and `d` is its only route, so the filament is `d`'s.
        An ACE route must still hold it (slot present, unit connected); otherwise nothing is settled."""
        if not d.is_direct:
            unit = self.units.get(d.unit)
            if unit is None:
                return False
            snap = unit.snapshot()
            if not snap.connected or slot_presence_refusal(d.unit, d.slot, snap.slots):
                return False
        ident = self.identities.get(identity_key(d), FilamentIdentity())
        self.loaded.forget_last_through(head)          # PURGE-02: openACE did not load it
        self.loaded.set(head, HeadLoad.loaded(d, ident, Evidence.TOOLHEAD_SENSOR))
        return True

    def settle_single_route_heads(self) -> list:
        """P0 (RB-28): a head with exactly one route -- hand-fed only, or one ACE slot -- has one
        possible source. When its sensor reads filament and no source is on record, the head is loaded
        from that route, its identity the route's (reported as assumed); a clear sensor is settled by
        recovery's own rule. Nothing is asked (owner, 2026-11-27 / 2026-11-30). Returns (head, route)
        for each head it settled."""
        settled = []
        heads = self.printer.capabilities().heads
        for h in self.topology.heads:
            single = self._single_route(h)
            caps = heads.get(h)
            if single is None or caps is None or not caps.toolhead_sensor:
                continue
            load = self.loaded.get(h)
            if load.state != "unknown" or load.destination is not None:
                continue
            try:
                present = self._presence(h, caps)
            except Exception:
                present = None
            if present is True and self._settle_from_route(h, single):
                settled.append((h, single))
        return settled

    def settle_direct_heads(self) -> list:
        """The settle the binding's start-up timer runs: every single-route head (see
        `settle_single_route_heads`). Returns the heads it settled."""
        return [h for h, _d in self.settle_single_route_heads()]

    # ----- presence -----
    def _presence(self, head: str, caps) -> Optional[bool]:
        """What is at this head, from the freshest thing that can say (D2, ruling 5).

        The live event path is the source during an OPERATION, where an arrival has to stop the feed as
        it happens. Recovery is not an operation, and what that path leaves behind is a record of the
        last edge -- which may be nothing at all, if none has occurred since the adapter started.
        Recovery therefore asks the adapter to read the sensor once, on demand; no timer is armed and
        none is left behind (Global Constraint R12).

        A sensor that cannot report presence at all -- none configured, or a motion sensor -- is never
        read and never guessed at.
        """
        if not caps.sensor_reports_presence:
            return None
        # The fresh reading, and NOTHING ELSE. Preferring the
        # cached observation was wrong in the one direction that matters: a head whose sensor read
        # clear when the adapter started, and at which filament has since arrived without an edge
        # reaching openACE, had that start-up `False` promoted to a VERIFIED empty -- recovery
        # recording, on sensor evidence, that a loaded head is empty.
        #
        # Falling back to that cache when the fresh read comes back None was the same mistake wearing
        # a different hat. "The sensor could not be read" is not a reading, and the last edge is not a
        # substitute for one: it is a statement about a moment that has passed, which is exactly what
        # recovery exists to stop trusting. An unavailable reading is UNKNOWN, the operator is told
        # so, and nothing is recorded -- for an unqualified sensor too, where the reading is only ever
        # shown and stale data presented as current would be the worst of both.
        read = getattr(self.printer, "read_presence", None)
        return read(head) if read is not None else None

    @staticmethod
    def _sensor_note(caps, present: Optional[bool]) -> str:
        """How to describe what the sensor contributed, when it contributed no evidence."""
        state = caps.sensor
        if state == SENSOR_NONE:
            return "no toolhead sensor is configured for this head (unverified by hardware)"
        if state == SENSOR_MOTION:
            return ("%s reports motion, not presence, so it is not arrival evidence (unverified by "
                    "hardware)" % (caps.sensor_name or "the configured sensor"))
        if present is None:
            return ("%s could not be read, so its reading is unavailable and nothing corroborates "
                    "this (unverified by hardware)" % (caps.sensor_name or "the configured sensor"))
        return ("%s reports filament %s, but it is NOT qualified for this head, so that reading is an "
                "observation only and openACE did not record it as evidence"
                % (caps.sensor_name or "the configured sensor", "present" if present else "absent"))

    def _why_unverified(self, head: str, caps, present: Optional[bool]) -> str:
        """The reason this head still needs a confirmation, naming the case the operator is actually in.

        Four different situations used to share one sentence, "no toolhead sensor", and three of them
        were wrong: a head whose switch sensor was wired, configured and working was told it had none.
        """
        state = caps.sensor
        name = caps.sensor_name or "the configured sensor"
        if state == SENSOR_NONE:
            return "no toolhead sensor is configured for this head"
        if state == SENSOR_MOTION:
            return ("%s is a motion sensor: it reports that filament moved, never that it is there, so "
                    "it is never presence evidence" % name)
        if present is None:
            return ("%s could not be read, so its reading is unavailable and presence is unknown" % name)
        return "its filament is not confirmed yet; the next load or unload checks it"
