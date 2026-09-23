"""Abort and recovery: stop what can be stopped, confirm it stopped, never guess identity."""
from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Optional, Set, Tuple

from ..interfaces.types import (SENSOR_MOTION, SENSOR_NONE, Event, EventKind)
from ..interfaces.types import slot_presence_refusal
from ..model.lane_data import identity_key
from ..model.loaded import Evidence, FilamentIdentity, HeadLoad
from ..model.topology import Destination


@dataclass
class RecoveryReport:
    ok: bool
    questions: List[str] = field(default_factory=list)
    applied: List[str] = field(default_factory=list)


class RecoveryMixin:
    def _init_recovery(self) -> None:
        self.last_error = None  # type: Optional[str]
        self.last_motion_reason = ""
        self.stop_pending = {}  # type: Dict[str, bool]
        self._op_slots = {}     # type: Dict[str, List[Tuple[str, int]]]
        self._head_for_op = {}  # type: Dict[str, str]
        self._assist_tokens = {}  # type: Dict[Tuple[str, int], str]
        self._assist_failed = {}  # type: Dict[str, str]   # op_id -> reason when assist expiry stopped/failed
        self._unresolved = {}   # type: Dict[str, Set[str]]   # op_id -> units whose stop is unconfirmed
        self._unexpected_observations = {}  # latest event per configured unit/slot, not an event log
        # op_id -> why the PRINTER's motion state is unknown. An ACE's stop is confirmed by a status
        # sample; the toolhead's is confirmed by a motion barrier that returns, and when that barrier
        # is the thing that failed there is no such evidence. Marking the head unknown is not enough:
        # the reservation is what stops the NEXT operation issuing motion into a machine that may
        # still be moving, so it is held until a barrier completes (sign-off finding 3, the
        # binding's qualification).
        self._motion_uncertain = {}  # type: Dict[str, str]
        # Operations whose reservations `abort()` deliberately KEPT. Only one of these may be released
        # by a late event: an operation that is still running holds its own resources, and handing
        # them back from an event callback would take the printer away from work in progress.
        self._held_after_abort = set()  # type: Set[str]
        # sub-request id -> (operation, printer session, submission index), recorded ONCE at
        # submission and matched by EQUALITY afterwards (R46). A late event arrives with no waiter
        # left to ask, so this is the only way to know what its motion evidence is about -- and
        # re-deriving the parent by pattern-matching the id would make `select-1` match `select-10`.
        #
        # All three parts are needed. The SESSION: an adapter that restarted has a new one, and an
        # event from the old one describes a machine state that no longer exists. The INDEX: one
        # operation issues several actions, so "this operation's motion" is not a single fact -- a
        # park that completed cleanly says nothing about the purge barrier that failed after it, and
        # without the index that park's completion would clear the purge's hold.
        self._printer_subs = {}   # type: Dict[str, Tuple[str, int, int]]
        self._sub_index = {}      # type: Dict[str, int]   # op_id -> next submission index
        self._motion_at = {}      # type: Dict[str, int]   # op_id -> index of the last evidence applied
        # Per SUBMISSION: the highest event sequence accepted for it, and whether its stop evidence
        # has already been consumed. A submission answers once. A replayed event, or one arriving
        # behind an event already accounted for, describes nothing new -- and a second "stopped" for a
        # submission whose stop was already recorded is not a second piece of evidence, it is the same
        # one arriving twice.
        self._sub_seq_seen = {}   # type: Dict[str, int]
        self._sub_stopped = set()  # type: Set[str]
        # op_id -> the submission whose barrier is OUTSTANDING. Only that submission's own completion
        # clears it: a later action completing says the toolhead is idle NOW, which is an ordering
        # fact, not evidence about the barrier that never answered.
        self._motion_sub = {}     # type: Dict[str, str]
        # What the last printer action said when it did not complete (the adapter's reason on an
        # ACTION_FAILED, or the waiter's result), for the failure message.
        self.last_action_reason = ""
        # op_id -> the head whose runout sensor this operation quieted (R-runout). Restored on EVERY
        # exit of the operation: success, `_fail`, abort, the internal-error path -- all of which
        # end in `abort()` or in `_change_filament`'s success return.
        self._quieted = {}        # type: Dict[str, str]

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
            slots = getattr(unit, "stop_obligations", lambda: ())()
            unresolved = any(unit_id in units for units in self._unresolved.values())
            if slots or unresolved:
                self.stop_pending[unit_id] = True
            if self.stop_pending.get(unit_id):
                blocked.append("unit %s has an unresolved stop%s; run OPENACE_RECOVER" % (
                    unit_id, " on slots %s" % (list(slots),) if slots else ""))
        return "; ".join(blocked)

    def abort_status(self) -> dict:
        """Abort scope and the last unexpected-motion observation per source slot.

        A resolved observation remains historical diagnostics; it does not keep the abort latched.
        Independent head-assessment questions are not stop or motion obligations.
        """
        return {"requested": bool(self.abort_requested), "reason": self.abort_requested,
                "scopes": sorted(self._aborting_ops),
                "observations": [dict(value) for _, value in sorted(self._unexpected_observations.items())]}

    # ----- operation registry -----
    def _begin_op(self, op_id: str, head: str) -> None:
        self._head_for_op[op_id] = head

    def _end_op(self, op_id: str) -> None:
        """Centralized cleanup after successful completion or a fully resolved abort."""
        self._op_slots.pop(op_id, None)
        self._head_for_op.pop(op_id, None)
        self._unresolved.pop(op_id, None)
        self._motion_uncertain.pop(op_id, None)
        self._held_after_abort.discard(op_id)
        # Drop this operation's submission records. Comparing the stored TUPLE to the op id matched
        # nothing, so every entry leaked: the table grew for the life of the session and a finished
        # operation's id could still be matched by an event arriving afterwards.
        for sub in [s for s, known in self._printer_subs.items() if known[0] == op_id]:
            self._printer_subs.pop(sub, None)
            self._sub_seq_seen.pop(sub, None)
            self._sub_stopped.discard(sub)
        self._sub_index.pop(op_id, None)
        self._motion_at.pop(op_id, None)
        self._motion_sub.pop(op_id, None)
        self._assist_failed.pop(op_id, None)
        self._quieted.pop(op_id, None)
        for key in [k for k, o in self._assist_tokens.items() if o == op_id]:
            self._assist_tokens.pop(key, None)

    def _restore_quieted(self, op_id: str) -> str:
        """Put back the runout sensor this operation quieted, if it did (R-runout). Returns a note
        for the reported reason when the restore itself failed, "" otherwise; never raises."""
        head = self._quieted.pop(op_id, None)
        if head is None:
            return ""
        restore = getattr(self.printer, "restore_sensor", None)
        if restore is None:
            return ""
        try:
            ok, why = restore(head)
        except Exception as exc:                                  # the adapter promises not to; belt and braces
            ok, why = False, "%s: %s" % (type(exc).__name__, exc)
        return "" if ok else "runout sensor of head %s was not restored: %s" % (head, why)

    def _reconcile_stop_pending(self, unit_id: str) -> None:
        """stop_pending reflects OUTSTANDING obligations only: true iff some operation still lists the unit as unresolved."""
        self.stop_pending[unit_id] = any(unit_id in units for units in self._unresolved.values())

    def _track_slot(self, op_id: str, unit_id: str, slot: int) -> None:
        slots = self._op_slots.setdefault(op_id, [])
        if (unit_id, slot) not in slots:
            slots.append((unit_id, slot))

    # ----- abort -----
    def abort(self, op_id: str, reason: str, head: Optional[str] = None) -> str:
        """Stop what can be stopped and confirm it. Returns the reason as reported: a sensor restore
        that failed on the way out is appended to it (R-runout), never raised."""
        note = self._restore_quieted(op_id)
        if note:
            reason = "%s; %s" % (reason, note)
        self.last_error = reason
        self._end_printer_operation()   # an abort ends the operation for the printer adapter too (R34)
        # This operation is now DOING its abort, so the abort no longer applies to it (R37): the stop
        # confirmations below must be allowed to wait, and the flag clears when the last aborted
        # operation reaches its terminal state rather than lingering into the next one.
        self._finish_abort(op_id)
        if head is not None:
            # An aborted operation may have moved filament: the unknown is persisted so a restart
            # cannot resurrect the previous load.
            self.loaded.mark_unknown(head, interrupted=True)
            self._head_tool.pop(head, None)
        self.scheduler.cancel_all(reason)
        for h, owner in list(self.buffer_owners.items()):
            if owner["parent"] == op_id or h == head:
                self._stop_buffer(h)
        for key in [k for k, o in self._assist_tokens.items() if o == op_id]:   # invalidate this op's assist timers
            self._assist_tokens.pop(key, None)
        unresolved = set()  # type: Set[str]
        touched = set()     # type: Set[str]
        for unit_id, slot in self._op_slots.get(op_id, []):
            touched.add(unit_id)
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
            self._unresolved[op_id] = unresolved      # reservations kept until recover() confirms every unit
        if unresolved or op_id in self._motion_uncertain:
            # Held, not released. An unconfirmed ACE stop and an unconfirmed toolhead are the same kind
            # of obligation: openACE is still waiting for evidence, and until it has it the resources
            # this operation was using are not available to anything else.
            self._held_after_abort.add(op_id)
        else:
            self.reservations.release(op_id)
            self._end_op(op_id)
        self._finish_abort(op_id)  # an abort arriving during the stop wait ends here too
        for u in touched:
            self._reconcile_stop_pending(u)           # a rejected first stop that abort later confirmed is no longer pending
        return reason

    # ----- printer submissions -----
    def _raise_motion_hold(self, op_id: str, sub: str, reason: str) -> None:
        """This operation's toolhead state is unknown, and THIS submission is the one that owes the
        answer. Only its own completion may clear it."""
        self._motion_uncertain[op_id] = reason
        self._motion_sub[op_id] = sub


    def _register_submission(self, sub: str, op_id: str, session: int) -> int:
        """Record what a printer request belongs to, ONCE, at submission (R46). Returns its index."""
        index = self._sub_index.get(op_id, 0)
        self._sub_index[op_id] = index + 1
        self._printer_subs[sub] = (op_id, session, index)
        return index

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
        if ev.source != "printer" or ev.kind not in (EventKind.ACTION_DONE, EventKind.ACTION_FAILED):
            return
        known = self._printer_subs.get(ev.op_id)      # by equality, never by pattern (R46)
        if known is None:
            return
        op_id, session, index = known
        if ev.session != session:
            # A different printer session: this event describes a machine state that no longer exists,
            # and the operation it names is not the one running now. Neither a hold nor a release may
            # be built on it.
            return
        data = ev.data or {}
        # An adapter that says nothing about motion on a DONE has completed its barrier -- that is what
        # DONE means (R3). Silence on a FAILED says nothing either way, so it changes nothing.
        motion = data.get("motion", "stopped" if ev.kind == EventKind.ACTION_DONE else None)
        if motion is None:
            return
        if ev.seq <= self._sub_seq_seen.get(ev.op_id, -1):
            # Replayed, or arriving behind an event already accounted for FOR THIS SUBMISSION. Either
            # way it carries nothing the submission has not already said.
            return
        self._sub_seq_seen[ev.op_id] = ev.seq
        if index < self._motion_at.get(op_id, -1):
            # An EARLIER action of the same operation, answering late. Whatever it says is about the
            # machine as it was before the submission that has already been accounted for, so it can
            # neither raise a hold nor clear one (third pass, 2).
            return
        self._motion_at[op_id] = index
        if motion == "unknown":
            self._raise_motion_hold(op_id, ev.op_id,
                                    data.get("reason", "the motion barrier did not complete"))
            return
        if ev.op_id in self._sub_stopped:
            return                              # this submission's stop evidence was consumed already
        self._sub_stopped.add(ev.op_id)
        if self._motion_sub.get(op_id) == ev.op_id and op_id in self._motion_uncertain:
            self._motion_uncertain.pop(op_id, None)
            self._motion_sub.pop(op_id, None)
            # Release only what is already held AFTER an abort, and only when nothing else holds it --
            # an unconfirmed ACE stop on this operation keeps every one of its reservations, because
            # the toolhead being idle says nothing about a unit that may still be feeding.
            touched = set(unit for unit, _slot in self._op_slots.get(op_id, []))
            if op_id in self._held_after_abort and not self._unresolved.get(op_id) \
                    and not any(self.stop_pending.get(unit) for unit in touched):
                self.reservations.release(op_id)
                self._end_op(op_id)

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
            self._unresolved.setdefault(key, set()).add(ev.source)
            self._track_slot(key, ev.source, slot)
            self.stop_pending[ev.source] = True
            from .reservations import unit_keys
            self.reservations.acquire(unit_keys(ev.source, slot, unit.capabilities()), key)
            self.loaded.mark_unit_unknown(ev.source)
            self.request_abort(ev.data["reason"])
            if self.config.assist_fault is not None:
                self.config.assist_fault(ev.data["reason"])
        if ev.kind == EventKind.CONNECTION_LOST:
            # The link is gone, the filament is where it was: keep the heads' destinations as
            # historical records for recovery to corroborate by the sensor (operator, 2026-09-20).
            # Provenance stays too, so the purge after the reconnect is the slicer's volume.
            self.loaded.demote_unit_to_persisted(ev.source)
            for op_id, slots in self._op_slots.items():
                if any(u == ev.source for u, _ in slots):
                    self.stop_pending[ev.source] = True
            self.scheduler.cancel_all("unit %s disconnected" % ev.source)
        elif ev.kind == EventKind.SLOT_INSERTED:
            snap = self.units[ev.source].snapshot()
            ident = snap.slots[ev.data["slot"]].identity
            if ident is not None and ident.source == "rfid":
                self.identities["%s:%d" % (ev.source, ev.data["slot"])] = ident
        elif ev.kind == EventKind.SLOT_REMOVED:
            # Operator (2026-09-20): a spool pulled and replaced MID-PRINT is assumed to be the same
            # material, so the identity stays and a paused print resumes without re-declaring it
            # (an RFID read on insertion overrides it). Outside a print nothing is assumed: the
            # identity is dropped, as before.
            # "A print exists" (printing or PAUSED) is the predicate here, not "pulling now": a spool
            # swapped while the print is paused is the very case.
            active = getattr(self.config, "job_active", None) or getattr(self.config, "print_active", None)
            if not (active is not None and active()):
                self.identities.pop("%s:%d" % (ev.source, ev.data["slot"]), None)
            for op_id, slots in list(self._op_slots.items()):      # _op_slots holds tracked slots for ops not yet ended
                if op_id in {o["id"] for o in self.buffer_owners.values()}:
                    continue  # persistent owners retain their obligation until explicit assist-off
                if (ev.source, ev.data["slot"]) in slots:
                    self.abort(op_id, "slot %s:%d removed mid-operation" % (ev.source, ev.data["slot"]),
                               self._head_for_op.get(op_id))

    # ----- recover -----
    def recover(self, head: Optional[str] = None, confirm: Optional[Destination] = None) -> RecoveryReport:
        report = RecoveryReport(True)
        self._recover_obligations(report)
        self._recover_heads(report, head, confirm)
        return report

    def _recover_obligations(self, report: RecoveryReport) -> None:
        """Steps 1, 1b and 2: pending stops, the motion barrier, and the releases they earn. Split from
        the head assessment so a qualification trial (`QualifyMixin.recover`) can be closed between
        the two with its obligations already resolved and its head not yet assessed."""
        self._unit_stop_refusal(*self.units)
        for h, owner in list(self.buffer_owners.items()):
            if owner["state"] == "uncertain":
                self._stop_buffer(h)
        for uid in self.units:
            if self._buffer_mode(self.units[uid]) and self.units[uid].snapshot().connected \
                    and not self.stop_pending.get(uid) \
                    and not any(o["unit"] == uid for o in self.buffer_owners.values()):
                if not self._reconcile_buffer_unit(uid):
                    report.ok = False
                    report.questions.append("unit %s: buffer assist reconciliation failed" % uid)
        # 1. resolve pending stops with correlated/fresh evidence, per unit
        for unit_id, pending in list(self.stop_pending.items()):
            if not pending:
                continue
            unit = self.units[unit_id]
            if not unit.snapshot().connected:
                report.ok = False
                report.questions.append("unit %s disconnected; stop unconfirmed — reconnect and rerun OPENACE_RECOVER" % unit_id)
                continue
            # Attempt every slot -- do not short-circuit on the first failure, since each slot needs its
            # own stop command issued regardless of whether an earlier slot's stop was confirmed.
            results = [self._confirmed_stop(unit, slot, "recover:stop:%s:%d" % (unit_id, slot),
                                            assist=False)
                       for slot in range(unit.capabilities().slots)]
            if all(results):
                for units in self._unresolved.values():
                    units.discard(unit_id)
                for h, owner in list(self.buffer_owners.items()):
                    if owner["unit"] == unit_id and owner["state"] != "enabled":
                        self.buffer_owners.pop(h, None)
                        self.reservations.release(owner["id"])
                if self._buffer_mode(unit):
                    self._buffer_sessions[unit_id] = unit.snapshot().session
                report.applied.append("confirmed all slots stopped on %s" % unit_id)
                self._reconcile_stop_pending(unit_id)
            else:
                report.ok = False
                report.questions.append("unit %s: could not confirm stop" % unit_id)
                self.stop_pending[unit_id] = True   # a failed confirmation must not be reconciled away
        # 1b. re-run the motion barrier for any operation whose toolhead state is unknown. Only a
        # barrier that RETURNS is evidence that the machine is idle, so nothing else may clear this.
        cleared = set()   # type: Set[str]
        for op_id, why in sorted(self._motion_uncertain.items()):
            verify = getattr(self.printer, "verify_motion_stopped", None)
            if verify is None:
                report.ok = False
                report.questions.append("%s: the printer cannot verify that motion stopped (%s); "
                                        "restart Klipper before printing" % (op_id, why))
                continue
            ok, reason = verify()
            if ok:
                self._motion_uncertain.pop(op_id, None)
                cleared.add(op_id)
                report.applied.append("confirmed the toolhead is idle after %s" % op_id)
            else:
                report.ok = False
                report.questions.append("%s: %s (%s); the printer stays reserved" % (op_id, reason, why))
        # 2. release operations only when EVERY involved unit AND the printer itself is resolved
        for op_id in sorted(set(list(self._unresolved)) | cleared):
            if self._unresolved.get(op_id) or op_id in self._motion_uncertain:
                continue
            self.reservations.release(op_id)
            # Synthetic unexpected-motion owners enter request_abort's scope just like operations,
            # but only recovery can end them. Finish THIS resolved scope, never clear another running
            # operation's abort or wait for unrelated heads to acquire filament identity evidence.
            self._finish_abort(op_id)
            for observation in self._unexpected_observations.values():
                if observation["owner"] == op_id:
                    observation["resolved"] = True
            self._end_op(op_id)
            report.applied.append("released reservations of %s" % op_id)

    def _recover_heads(self, report: RecoveryReport, head: Optional[str], confirm: Optional[Destination],
                       skip: Iterable[str] = ()) -> None:
        """Step 3: reconcile heads with fresh evidence only. `skip` names heads that are NOT assessed --
        the head of an open qualification trial, whose state is `unknown` by rule until the trial
        resolves (a clear inlet read must not become a verified empty underneath it)."""
        heads = [head] if head else list(self.topology.heads)
        heads = [h for h in heads if h not in set(skip)]
        if confirm is not None and head is not None and confirm.head != head:
            report.ok = False
            report.questions.append("%s is not a destination of %s" % (confirm, head))
            confirm = None
        for h in heads:
            load = self.loaded.get(h)
            caps = self.printer.capabilities().heads[h]
            # `has_sensor` is the PROMOTION gate and nothing else: only a qualified presence sensor may
            # become `Evidence.TOOLHEAD_SENSOR`. What the operator is SHOWN is a separate question, and
            # `_presence` answers it for an unqualified sensor too (D2, ruling 6).
            has_sensor = caps.toolhead_sensor
            present = self._presence(h, caps)
            if confirm is not None and confirm.head == h:
                if not self.topology.has_destination(confirm):
                    report.ok = False
                    report.questions.append("%s is not a destination of %s" % (confirm, h))
                    continue
                if not confirm.is_direct:
                    usnap = self.units[confirm.unit].snapshot()
                    if not usnap.connected or self.stop_pending.get(confirm.unit):
                        report.ok = False
                        report.questions.append("%s: unit %s is disconnected or has an unresolved stop; cannot confirm" % (confirm, confirm.unit))
                        continue
                    presence_error = slot_presence_refusal(confirm.unit, confirm.slot, usnap.slots)
                    if presence_error:
                        report.ok = False
                        report.questions.append(presence_error)
                        continue
                ident = self.identities.get(identity_key(confirm), FilamentIdentity())
                if has_sensor and present is True:
                    # Sensor presence proves filament is present, never which filament; the identity here is
                    # user-supplied, so this is a user confirmation corroborated by the sensor -- not sensor evidence.
                    self.loaded.set(h, HeadLoad.loaded(confirm, ident, Evidence.USER_CONFIRMED))
                    report.applied.append("%s: recorded %s as loaded on user confirmation, corroborated by sensor presence" % (h, confirm))
                elif has_sensor and present is False:
                    report.ok = False
                    report.questions.append("head %s: sensor shows no filament; confirmation of %s rejected" % (h, confirm))
                else:
                    # Recorded on the OPERATOR's word alone. An unqualified sensor's reading is shown
                    # beside it because it is what the operator can act on, and it is never what the
                    # record rests on: promoting it here is exactly the promotion ruling 6 forbids.
                    self.loaded.set(h, HeadLoad.loaded(confirm, ident, Evidence.USER_CONFIRMED))
                    report.applied.append("%s: recorded %s as loaded on user confirmation, %s"
                                          % (h, confirm, self._sensor_note(caps, present)))
                continue
            if load.destination is not None and not load.destination.is_direct \
                    and not self.units[load.destination.unit].snapshot().connected:
                report.ok = False
                report.questions.append("head %s: unit %s disconnected; cannot verify" % (h, load.destination.unit))
                continue
            if has_sensor and present is False:
                self.loaded.set(h, HeadLoad.empty(Evidence.TOOLHEAD_SENSOR))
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
            else:
                report.ok = False
                cands = [d for d in self.topology.destinations() if d.head == h]
                hint = "; ".join("OPENACE_RECOVER HEAD=%s%s CONFIRM=1" % (h, "" if d.is_direct else " UNIT=%s SLOT=%d" % (d.unit, d.slot)) for d in cands)
                why = self._why_unverified(h, caps, present)
                report.questions.append("head %s: %s; candidates %s. Confirm with one of: %s" % (h, why, [str(d) for d in cands], hint))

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
        return "filament present but source unverified"
