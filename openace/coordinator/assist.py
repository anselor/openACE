"""ACE2 buffer-mode ownership. Regulation is not a length bound or a disconnect guarantee."""
from ..interfaces.types import slot_presence_refusal, EventKind
from ..model.loaded import Evidence, HeadLoad
from .reservations import unit_keys


class BufferAssistMixin:
    def _init_buffer_assist(self):
        self._preparing_select = None
        self.buffer_owners = {}       # head -> owner, including unconfirmed stops
        self._buffer_sessions = {}   # session reconciled by explicit assist-off/stop

    def _buffer_required(self, d):
        return not d.is_direct and getattr(self.units[d.unit], "requires_buffer_assist", False)

    def _buffer_mode(self, unit):
        return getattr(getattr(unit, "config", None), "assist_mode", "disabled") == "buffer"

    def _buffer_preflight(self, d):
        if not self._buffer_required(d):
            return ""
        if not self._buffer_mode(self.units[d.unit]):
            return "ACE2 load requires assist_mode: buffer; idle ACE2 blocks extruder pulling"
        # Live facts, never a config token (operator 2026-09-22): the unit is connected and the slot
        # reports filament. Feed assist itself is a driver/firmware behaviour of the ACE 2.
        snap = self.units[d.unit].snapshot()
        if not snap.connected:
            return "unit %s is not connected" % d.unit
        return slot_presence_refusal(d.unit, d.slot, snap.slots)   # positive presence only; empty/unknown distinct

    def buffer_status(self):
        return {h: {k: v for k, v in o.items() if k != "destination"}
                for h, o in self.buffer_owners.items()}

    def _buffer_fault(self, owner, reason, preserve_load=False):
        already = owner["state"] == "uncertain"
        stopping = owner["state"] == "stopping"
        owner["state"], owner["reason"] = "uncertain", reason
        # The real driver reports the assist's MOTION_FAULT before CONNECTION_LOST:
        # a fault raised by a link that is already gone -- or that says so -- is the same lost link,
        # and moves nothing.
        try:
            preserve_load = (preserve_load or not self.units[owner["unit"]].snapshot().connected
                             or "connection" in str(reason).lower())
        except Exception:
            pass
        if preserve_load:
            # A lost LINK moves nothing (operator, 2026-09-20): the head keeps its destination as a
            # historical record for recovery to corroborate by the sensor, and its purge provenance.
            load = self.loaded.get(owner["head"])
            if load.state == "loaded" and load.destination is not None:
                self.loaded.set(owner["head"], HeadLoad("loaded", load.destination, load.identity, Evidence.PERSISTED))
        else:
            self.loaded.mark_unknown(owner["head"])
            self._head_tool.pop(owner["head"], None)
        self.stop_pending[owner["unit"]] = True
        self._unresolved.setdefault(owner["id"], set()).add(owner["unit"])
        self.reservations.acquire(unit_keys(owner["unit"], owner["slot"],
                                           self.units[owner["unit"]].capabilities()), owner["id"])
        if not already and not stopping and owner["head"] in self._head_for_op.values():
            self.request_abort(reason)
        callback = self.config.assist_fault
        if callback is not None and not already:
            callback(reason)

    def _on_buffer_event(self, ev):
        for owner in list(self.buffer_owners.values()):
            if ev.source != owner["unit"] or ev.session < owner["session"]:
                continue
            if ev.kind == EventKind.CONNECTION_LOST:
                self._buffer_fault(owner, "assist connection lost; stop unconfirmed", preserve_load=True)
            elif ev.session == owner["session"] and ev.kind == EventKind.SLOT_REMOVED \
                    and ev.data.get("slot") == owner["slot"]:
                self._buffer_fault(owner, "assist slot lost filament; stop unconfirmed")
            elif ev.session == owner["session"] and ev.kind == EventKind.MOTION_FAULT \
                    and ev.op_id == owner["id"] + ":start":
                self._buffer_fault(owner, str(ev.data.get("reason", "assist fault")))

    def _start_buffer(self, d, op, qualification=False, direction="feed"):
        if direction not in ("feed", "rollback"):
            return "assist direction must be feed or rollback"
        if direction == "feed" and not self._buffer_required(d):
            return ""
        unit = self.units[d.unit]
        if not self._buffer_mode(unit):
            return "assist_mode: buffer is required"
        if direction == "rollback":
            if not unit.capabilities().rollback_assist:
                return "rollback assist is unsupported on this unit"
            # Operator (2026-09-20): rollback assist is the default unload on ACE 2; the driver's
            # stop protocol (confirmed stops, watchdogs) is the safeguard, not a config token.
        if not qualification and direction == "feed":
            why = self._buffer_preflight(d)
            if why:
                return why
        old = self.buffer_owners.get(d.head)
        if old is not None:
            if old["destination"] == d and old["session"] == unit.snapshot().session \
                    and old["state"] == "enabled" and old.get("direction", "feed") == direction:
                return ""
            return "assist owner is unresolved; recover before starting another"
        snap = unit.snapshot()
        owner = dict(id=self._op("buffer"), head=d.head, unit=d.unit, slot=d.slot,
                     session=snap.session, state="starting", reason="", destination=d,
                     qualification=qualification, parent=op, mode="buffer", direction=direction,
                     regulation="device buffer; no length bound or USB-loss guarantee")
        self.buffer_owners[d.head] = owner
        sub = owner["id"] + ":start"
        w = self._arm(lambda e: e.source == d.unit and e.session == snap.session and e.seq > snap.seq
                      and e.op_id == sub and e.kind in (EventKind.ASSIST_READY, EventKind.MOTION_FAULT),
                      self.config.stop_confirm_s, op)
        self._track_slot(op, d.unit, d.slot)
        try:
            result = (unit.assist(d.slot, True, sub) if direction == "feed"
                      else unit.assist(d.slot, True, sub, direction="rollback"))
            if result.ok:
                self._settle(w)
            else:
                w.cancel()
            if result.ok and w.result == "event" and w.event.kind == EventKind.ASSIST_READY \
                    and not self._aborting(op) and owner["state"] != "uncertain":
                owner["state"] = "enabled"
                return ""
        except Exception:
            self._buffer_fault(owner, "assist start raised; acceptance unknown")
            raise
        self._buffer_fault(owner, "assist start was not acknowledged")
        self._stop_buffer(d.head)
        return "assist start was not acknowledged; load refused"

    def _stop_buffer(self, head):
        owner = self.buffer_owners.get(head)
        if owner is None:
            return True
        if owner["state"] == "stopping":
            return False
        owner["state"] = "stopping"
        unit = self.units[owner["unit"]]
        # Never retry queued start motion after abort, including a start not written yet.
        cancel = getattr(unit, "cancel_pending", None)
        try:
            if cancel is not None:
                cancel(owner["id"])
            stopped = self._confirmed_stop(unit, owner["slot"], self._op("buffer-off"),
                                           assist=not owner.get("edge_stop", False))
        except Exception as exc:
            self._buffer_fault(owner, "buffer assist-off raised: %s" % exc)
            return False
        if not stopped:
            self._buffer_fault(owner, "buffer assist-off unconfirmed; run OPENACE_RECOVER")
            return False
        self.buffer_owners.pop(head, None)
        self._unresolved.pop(owner["id"], None)
        self._op_slots.pop(owner["id"], None)
        self.reservations.release(owner["id"])
        self._reconcile_stop_pending(owner["unit"])
        return True

    def assist_off(self, head):
        """Operator stop of a persistent owner; never a filament unload or state confirmation.

        Lifecycle/print checks belong to the binding. Stopping needs no heater, mounted-head or
        motion-enabled prerequisite. Existing stop evidence is retained on failure, and stopping
        one owner must not clear another operation's reservations or stop obligations.
        """
        if head not in self.topology.heads:
            return "head %s is not configured" % head
        if self.current_trial() is not None or self._head_for_op or self._preparing_select is not None:
            return "an operation or qualification trial is in progress; use its stop/abort path"
        if head not in self.buffer_owners:
            if any(self.stop_pending.values()) or any(self._unresolved.values()):
                return "assist is not owned, but a stop remains unresolved; run OPENACE_RECOVER"
            return ""
        if not self._stop_buffer(head):
            return "buffer assist-off unconfirmed; reservations retained; run OPENACE_RECOVER"
        return ""

    def stop_buffers(self, reason, uncertain=False):
        """Used even when there is no selection in flight. Shutdown uses the non-waiting form."""
        for head, owner in list(self.buffer_owners.items()):
            if uncertain:
                # A shutdown/disconnect cannot confirm anything: the head's state is unknown.
                self.loaded.mark_unknown(head)
                # The priority off must not overtake an unsent start that could turn assist back on
                # after shutdown. Cancel by the start's transport parent, not the ended selection.
                cancel = getattr(self.units[owner["unit"]], "cancel_pending", None)
                try:
                    if cancel is not None:
                        cancel(owner["id"])
                except Exception as exc:
                    reason = "%s; pending assist cancellation raised: %s" % (reason, exc)
                self._buffer_fault(owner, reason)
            elif owner["state"] == "uncertain" or not self.units[owner["unit"]].snapshot().connected:
                # Already faulted, or the link is gone: nothing to send, nothing moved; the record
                # keeps its historical destination and the stop stays unresolved.
                self._buffer_fault(owner, reason, preserve_load=True)
            elif not self._stop_buffer(head):
                # Live 2026-09-20: a completed print marked its loaded head unknown here for no
                # reason. Assist-off confirmed leaves the filament exactly where it was; only an
                # unconfirmed stop makes the record uncertain.
                self.loaded.mark_unknown(head)

    def run_with_assist(self, d, fn):
        """Run a vendor macro that pulls filament from the ACE (EXTRUDE_FILAMENT) inside a guarded
        printer operation with the feed assist on. Returns "" or the reason the head is now
        uncertain: an existing owner must be the enabled FEED owner of this
        destination in the unit's current connected session; the head, printer motion and (when the
        assist is started here) unit resources are reserved for the run; queued motion is settled
        even when the macro raised, and a missing or failed barrier is a motion obligation the
        operation keeps (reservations held, `recover` re-runs the barrier); the assist started here is
        always stopped again, its failure reported; an unsettled end or an unconfirmed assist-off
        marks the head unknown."""
        from .reservations import unit_keys
        if self.stop_pending.get(d.unit):
            return "unit %s has an unresolved stop; run OPENACE_RECOVER" % d.unit
        unit = self.units[d.unit]
        snap = unit.snapshot()
        if not snap.connected:
            return "unit %s is not connected" % d.unit
        owner = self.buffer_owners.get(d.head)
        if owner is not None and not (owner["state"] == "enabled" and owner["destination"] == d
                                      and owner["session"] == snap.session
                                      and owner.get("direction", "feed") == "feed"):
            return "assist owner on %s is %s (%s, %s); run OPENACE_RECOVER" % (
                d.head, owner["state"], owner.get("direction", "feed"), owner["destination"])
        started = owner is None
        op = self._op("purge")
        keys = ["head:%s" % d.head, "printer:motion"]
        if started:
            keys += unit_keys(d.unit, d.slot, unit.capabilities())
        else:
            leased = [k for k in unit_keys(d.unit, d.slot, unit.capabilities())
                      if self.reservations.holder(k) not in (None, owner["id"])]
            if leased:
                return "resources busy: %s" % leased
        if not self.reservations.acquire(keys, op):
            busy = [k for k in keys if self.reservations.holder(k) not in (None, op)]
            return "resources busy: %s" % busy
        problems = []
        settled = True                                   # nothing has moved until the vendor macro runs
        self._begin_op(op, d.head)
        self._begin_printer_operation()
        try:
            if started:
                why = self._start_buffer(d, op)
                if why:
                    problems.append("feed assist could not be started: %s" % why)
                    return "; ".join(problems)
            settled = False                              # the macro owes a barrier from here on
            try:
                fn()
            except Exception as exc:                     # the macro's own error is still reported
                problems.append("the vendor macro failed: %s" % exc)
            settle = getattr(self.printer, "settle_motion", None)
            if settle is None:
                why = "this printer adapter cannot settle motion"
            else:
                try:
                    settled, why = settle()
                except Exception as exc:
                    settled, why = False, "the motion barrier raised: %s" % exc
            if not settled:
                problems.append("motion did not settle after the purge: %s" % why)
                self._raise_motion_hold(op, op + ":settle", why)
            if started and not self._stop_buffer(d.head):
                problems.append("feed assist could not be confirmed off after the purge")
            if not settled or (started and d.head in self.buffer_owners):
                self.loaded.mark_unknown(d.head, interrupted=True)
            return "; ".join(problems)
        finally:
            # The outer exit path, reached by an exception too (Codex: an assist start that raised
            # AFTER the unit accepted it left the slot assisting): an assist this operation started
            # and has not confirmed off is stopped here, and the head is unknown if that fails.
            if started and d.head in self.buffer_owners:
                if not self._stop_buffer(d.head):
                    self.loaded.mark_unknown(d.head, interrupted=True)
            if settled and not (started and d.head in self.buffer_owners):
                self._end_op(op)
                self.reservations.release(op)
            else:
                self._held_after_abort.add(op)          # recover() confirms the barrier / the stop, then releases
                if started and d.head in self.buffer_owners:
                    self._unresolved[op] = {d.unit}
            self._end_printer_operation()

    def _reconcile_buffer_unit(self, unit_id):
        unit = self.units[unit_id]
        if not self._buffer_mode(unit):
            return True
        snap = unit.snapshot()
        if self._buffer_sessions.get(unit_id) == snap.session and not self.stop_pending.get(unit_id):
            return True
        if not snap.connected:
            return False
        # No owner is allowed to survive a session boundary unnoticed, even if a full buffer is idle.
        results = [self._confirmed_stop(unit, slot, self._op("buffer-reconcile"), assist=True)
                   for slot in range(unit.capabilities().slots)]
        if all(results):
            self._buffer_sessions[unit_id] = snap.session
            return True
        key = self._op("buffer-reconcile")
        self._unresolved[key] = {unit_id}
        self.stop_pending[unit_id] = True
        self.reservations.acquire(unit_keys(unit_id, 0, unit.capabilities()), key)
        return False

    def _prepare_buffer_selection(self, d, needs_change, op, keys):
        owners = {o["id"] for o in self.buffer_owners.values()}
        if any(self.reservations.holder(k) not in (None, op) and
               self.reservations.holder(k) not in owners for k in keys):
            return "resources busy"
        for head, owner in list(self.buffer_owners.items()):
            if owner["state"] != "enabled":
                return "assist stop unresolved; run OPENACE_RECOVER"
            if owner["destination"] == d and not needs_change and owner["state"] == "enabled":
                continue  # retain lease through every potentially yielding preparation below
            elif not self._stop_buffer(head):
                return "could not confirm previous head assist stopped"
        if self._buffer_required(d) and not self.buffer_owners.get(d.head):
            if not self._reconcile_buffer_unit(d.unit):
                return "could not reconcile buffer assist; run OPENACE_RECOVER"
        if self._aborting(op):
            return "selection preparation (cancelled): " + self._aborting(op)
        owner = self.buffer_owners.get(d.head)
        if owner is not None:
            # Atomic borrow: no yielding until the caller acquires the operation keys.
            self.reservations.release(owner["id"])
        return ""

    def _lease_buffer(self, head):
        owner = self.buffer_owners.get(head)
        if owner is not None:
            unit = self.units[owner["unit"]]
            assert self.reservations.acquire(unit_keys(owner["unit"], owner["slot"], unit.capabilities()),
                                             owner["id"]), "assist lease transfer must be atomic"

    def forget_head(self, head):
        if head not in self.topology.heads:
            return "head %s is not configured" % head
        if self.current_trial() is not None or self._head_for_op:
            return "an operation or qualification trial is in progress"
        self.loaded.mark_unknown(head)
        self._head_tool.pop(head, None)
        if not self._stop_buffer(head):
            return "head is unknown; assist stop remains unconfirmed"
        return ""
