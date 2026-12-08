"""Unload a head's filament back toward its ACE without loading anything (OPENACE_UNLOAD).

Operator (2026-09-20): the vendor screen's own unload cannot be used on this machine once openACE
owns the T commands -- the screen's "extruder 2" sends T1, which openACE maps to a virtual tool --
so spool changes need an openACE path: mount the head, park, heat, run the same tip-shape unload a
swap runs, retract the hub clearance, mark the head empty, and optionally walk the filament back to
the ACE's own parking point in bounded steps.
"""
import logging
import math

from ..interfaces.types import EventKind
from ..model.loaded import Evidence, HeadLoad
from ..model.topology import Destination
from .reservations import unit_keys
from .operations import Abort, Commit
from .wording import retry_words


class UnloadOnlyMixin:
    TO_UNIT_STEP_MM = 300
    TO_UNIT_MAX_STEPS = 12

    def unload_head(self, head: str, to_unit: bool = False, cool: bool = True):
        """`cool=False`: part of a selection (a strand withdrawn before a hand-fed tool), which keeps
        the heater for what follows instead of turning it off."""
        from .select import Outcome
        op = self._op("unload")
        self.operation_manager.request_abort("", ())
        self._stop_window = self._deferred_stop = self._tip_window = None   # a stop here is never held (owner: unchanged)
        # An earlier failed change is a record, not a gate (see `select_destination`).
        self._supersede_pause("unloading %s" % head)
        stop_refusal = self._settle_stops(*self.units)
        if stop_refusal:
            return Outcome(False, "preflight", stop_refusal, op)
        if head not in self.topology.heads:
            return Outcome(False, "preflight", "unknown head %s" % head, op)
        self._in_transit_recycle = None
        self._in_transit_reseat = None
        self._in_transit_blocked = None
        self._found_in_tube = self._guard_refusal = self._pair_refusal = None
        load = self._corroborate_persisted(head, self.printer.capabilities().heads[head])
        if self._needs_identify(head, load, self.printer.capabilities().heads[head]):
            # RB-28 P1: identify the filament openACE did not load, then unload it like any other.
            found, why = self.identify_occupant(head)
            if not found:
                self._pause(None, Destination(head), "identify", why)
                return Outcome(False, "identify", why, op)
            load = self._corroborate_persisted(head, self.printer.capabilities().heads[head])
        blocked, self._in_transit_blocked = self._in_transit_blocked, None
        if blocked is not None and blocked[0] == head:
            return Outcome(False, "preflight", blocked[1], op)
        if load.state == "empty" and load.verified_empty:
            if self._reservation_keys_for_parked(head):
                # Owner decision 2026-11-30 point 4: an Unload leaves nothing of this head out of rest.
                return self._bring_home_parked(head, op)
            return Outcome(True, "done", "head %s is already empty" % head, op)
        if load.state == "loaded" and load.destination is not None and load.destination.is_direct:
            # RB-28 P4: openACE has no motor behind hand-fed filament. It frees it (tip shape, one
            # extruder reverse out of the gears) and says to pull it out; the sensor clearing settles it.
            return self.free_hand_filament(head, load, op, None)
        if load.state != "loaded" or not load.verified or load.destination is None or load.destination.is_direct:
            return Outcome(False, "preflight", "head %s's contents are not confirmed by its filament sensor yet; %s"
                           % (head, retry_words(self)), op)
        old = load.destination
        caps = self.printer.capabilities().heads[head]
        unload_temp = float(load.identity.nozzle_temp) if load.identity and load.identity.nozzle_temp else 0.0
        if not unload_temp:
            return Outcome(False, "preflight", "no unload temperature for head %s: set the filament identity "
                           "(OPENACE_SET_FILAMENT)" % head, op)
        rb25 = self._rb25(old)
        # per-move telemetry available, as a swap decides it (RB-25: any measuring unit's slot)
        adaptive = bool(self._adaptive_sources(old)) or rb25
        recipe, problems = self._unload_recipe(old, load, adaptive=adaptive)
        if problems:
            return Outcome(False, "preflight", "; ".join(problems), op)
        if rb25:
            # RB-25 (spec section 3): an explicit Unload goes all the way back to rest, in measured
            # steps; an unknown head distance falls back to the normal rollback. Never 0 mm.
            self._plan_withdrawal(recipe, old, "rest")
        if not rb25:
            recipe["clearance_known"] = recipe["path_clear_mm"] > 0
        self._selection_unload_recipe = recipe
        self._selection_adaptive_sources = []
        self._selection_adaptive_deadline = None
        keys = ["head:%s" % head, "printer:motion"] + unit_keys(old.unit, old.slot, self.units[old.unit].capabilities())
        if rb25:
            # Every parked slot of this head may move too (taken back before, or home after): reserved.
            keys = list(dict.fromkeys(keys + self._reservation_keys_for_parked(head)))
        operation = self.operation_manager.open(op, head, "unload", keys)
        if operation is None:
            busy = [k for k in keys if self.operation_manager.holder(k) not in (None, op)]
            return Outcome(False, "reserve", "resources busy: %s" % busy, op)
        problems = self._preflight(old, caps, needs_change=False, unloading=True, load_temp=unload_temp, purge_mm3=0.0)
        if problems:
            operation.finish(Abort("; ".join(problems)))
            return Outcome(False, "preflight", "; ".join(problems), op)
        operation.begin_printer(self._printer_operation_horizon())
        self.last_note = ""
        self._progress("plan", ["position", "heat", "unload"])
        self._progress("phase", "position")
        try:
            r = self.printer.set_temp(head, unload_temp, op + ":heat")
            if not r.ok:
                return self._fail("heat", "set_temp rejected: %s" % r.reason, op, head)
            snap = self.printer.snapshot()
            if snap.active_head != head:
                self._progress("step", ("pick_up", None))
                if not self.motion_executor.printer_event(
                        EventKind.HEAD_SELECTED, op + ":select", self.config.select_timeout_s,
                        lambda sub: self.printer.select_head(head, sub),
                        verify=lambda: self.printer.snapshot().active_head == head,
                        operation_id=op).ok:
                    return self._fail("select_head", "head %s selection failed" % head, op, head)
            elif not snap.mounted.get(head, False):
                self._progress("step", ("pick_up", None))
                if not self.motion_executor.printer_event(
                        EventKind.HEAD_SELECTED, op + ":mount", self.config.select_timeout_s,
                        lambda sub: self.printer.select_head(head, sub),
                        verify=lambda: self.printer.snapshot().mounted.get(head, False),
                        operation_id=op).ok:
                    return self._fail("select", "head %s is the active extruder but is not mounted and could "
                                      "not be: %s" % (head, self._mount_evidence(head)), op, head)
            # Same rule as a swap: the disk names the outgoing source before any filament moves.
            if self.loaded.mark_in_transit(head, old, load.identity, outgoing=True) is False:
                out = self._fail("persist", "could not record the unload on disk before moving filament; "
                                 "fix persistence (save_variables) and retry", op, head)
                self.loaded.set(head, load)         # nothing moved: the verified record still holds
                return out
            park = self._park(head, op)
            if not park.ok:
                why = park.reason
                return self._fail("park", "park did not complete%s" % (": %s" % why if why else ""), op, head)
            quiet_problem = self._quiet_sensor(head, op)
            if quiet_problem:
                return self._fail("quiet", quiet_problem, op, head)
            self._selection_adaptive_deadline = self.clock.now() + self.config.adaptive_timeout_s
            if rb25:
                # Hub-jam rule: a parked slot of this head that may be in the hub goes back BEFORE the
                # head's own filament moves (an interrupted staging can leave one there).
                why = self._clear_path_for(head, op, home=True)
                if why:
                    if not self._is_idle_refusal(why):
                        self._pause(None, old, "unload", why)   # §3.0.1: an idle refusal leaves no pause
                    return self._fail("unload", why, op, head)
            self._progress("phase", "heat")
            if not self.motion_executor.heater_ready(
                    head, unload_temp, op + ":unload_heat", self.config.heat_timeout_s,
                    self.config.ready_band_c).ok:
                return self._fail("unload", "head %s did not reach unload temperature %.0f" % (head, unload_temp), op, head)
            self._progress("phase", "unload")
            why = self._reseat_stranded(head, old, load, unload_temp, op)
            why = why or self._automatic_unload(recipe, op)
            retry_reasons = []
            while why and self._unload_retryable(why, old.unit) and len(retry_reasons) < self.config.unload_retries \
                    and not self._aborting(op) and not self._closed(op) and not self._unload_stalled() \
                    and (self._unload_needs_reseat(old) or recipe.get("adaptive")):
                retry_reasons.append(str(why))
                if self._unload_needs_reseat(old):
                    reseat = self._reseat_for_unload(old, load, unload_temp, op)
                    if reseat:
                        why = why.amended("%s; re-seat failed: %s" % (why, reseat))
                        break
                    why = self._automatic_unload(recipe, op, retry=True)
                else:
                    why = self._automatic_unload(recipe, op, retry=True, clearance_only=True)
            if retry_reasons:
                self.unload_status["retries"] = retry_reasons
            purged = False
            if why and self._is_retained(why) and not self._aborting(op) and not self._closed(op):
                # RB-28 P2: filament the slot does not pull back is purged; the head ends empty.
                why, purged = self._settle_retained(head, op, old, unload_temp, why, recipe)
            if why:
                pause_stage = self._unload_pause_stage(why)
                why = str(why)                     # status and pause carry plain JSON text
                self.unload_status["state"] = "failed"
                self.unload_status["reason"] = why
                if not self._is_idle_refusal(why):
                    self._pause(None, old, pause_stage, why)   # RB-25C: an idle pair stop is a refusal
                return self._fail("unload", why, op, head)
            if (not purged and recipe.get("adaptive")
                    and float(recipe.get("clearance_observed_mm", 0.0) or 0.0) <= 0):
                # Never record the head empty after a 0 mm withdrawal (hardware 2026-11-29: only the
                # tip-shaping pulls ran, the head was recorded empty, and the next slot jammed into
                # this one at the hub). The record stays; the next press tries again.
                why = ("%s:%d was only pulled clear of the nozzle, not back along its tube; it is still on "
                       "record in head %s" % (old.unit, old.slot, head))
                self._pause(None, old, "unload", why)
                return self._fail("unload", why, op, head)
            self.loaded.set(head, HeadLoad.empty(Evidence.TOOLHEAD_SENSOR))
            self._head_tool.pop(head, None)
            note = ""
            if rb25:
                if not purged:
                    self._record_withdrawal(recipe)
                home = self._pull_home_head(head, op, skip=old)
                if home:
                    logging.warning("openace: after unloading %s: %s", head, home)
                    note = (note + "; " + home) if note else home
            if to_unit:
                note = self._retract_to_unit(old, op)
                if self.stop_pending.get(old.unit):
                    # The head is empty, but the unit has an unresolved stop: report it as a failure
                    # so reservations stay held until OPENACE_RECOVER confirms.
                    return self._fail("retract_to_unit", note or "ACE stop unconfirmed after the retract to the unit", op, head)
            restore = self.operation_manager.restore_quieted(op)
            if restore:
                note = (note + "; " + restore) if note else restore
            if cool:
                self.printer.set_temp(head, 0.0, op + ":cool")
            operation.finish(Commit(note))
            return Outcome(True, "done", note, op)
        except Exception as original:
            critical = self.operation_manager.cleanup_exception(
                op, original, lambda: self.abort(op, "internal error during unload", head), "unload",
                completed_cleanup=lambda: self._cleanup_unhanded_assist(op))
            if critical is not None:
                raise critical from original
            raise

    def _hand_out_text(self, head, wanted):
        return ("head %s has hand-loaded filament. Pull it out of head %s%s" % (
            head, head, " to use %s" % self._label(wanted) if wanted is not None and not wanted.is_direct else ""))

    def free_hand_filament(self, head, load, op, wanted):
        """RB-28 P4: heat, tip-shape with the head's hand identity, one extruder reverse out of the gears,
        then the alert to pull it out (`wanted`: the ACE tool asked for, named in the alert). Always ends
        not-ok: the next press goes on once the head's sensor reads clear."""
        from .select import Outcome
        source = load.destination
        alert = self._hand_out_text(head, wanted)
        caps = self.printer.capabilities().heads[head]
        present = self._presence(head, caps)
        freed = self.__dict__.setdefault("_hand_freed", set())
        if present is None:
            return Outcome(False, "hand_loaded", self._unreadable_text(head), op)
        if present is False:
            # Pulled out: the sensor settles it (P0).
            freed.discard(head)
            self.loaded.set(head, HeadLoad.empty(Evidence.TOOLHEAD_SENSOR))
            self._head_tool.pop(head, None)
            return Outcome(True, "done", "head %s is empty" % head, op)
        if head in freed:
            # Already freed by an earlier press: nothing more moves until the person pulls it out.
            return Outcome(False, "hand_loaded", alert, op)
        material = load.identity.material if load.identity else ""
        tip, problems = self.choose_tip(source, material)
        if problems:
            return Outcome(False, "hand_loaded", "%s (it could not be freed first: %s)" % (alert, "; ".join(problems)), op)
        keys = ["head:%s" % head, "printer:motion"]
        operation = self.operation_manager.open(op, head, "unload", keys)
        if operation is None:
            busy = [k for k in keys if self.operation_manager.holder(k) not in (None, op)]
            return Outcome(False, "reserve", "resources busy: %s" % busy, op)
        operation.begin_printer(self._printer_operation_horizon())
        self.last_note = ""
        try:
            snap = self.printer.snapshot()
            if snap.active_head != head or not snap.mounted.get(head, False):
                self._progress("step", ("pick_up", None))
                if not self.motion_executor.printer_event(
                        EventKind.HEAD_SELECTED, op + ":select", self.config.select_timeout_s,
                        lambda sub: self.printer.select_head(head, sub),
                        verify=lambda: (self.printer.snapshot().active_head == head
                                        and self.printer.snapshot().mounted.get(head, False)),
                        operation_id=op).ok:
                    return self._fail("select_head", "head %s selection failed" % head, op, head)
            park = self._park(head, op)
            if not park.ok:
                return self._fail("park", "park did not complete%s" % (": %s" % park.reason if park.reason else ""),
                                  op, head)
            recipe = {"source": source, "tip": tip}
            self.unload_status = {"state": "hand_out", "source": str(source)}
            self._unload_in_progress = (source, op)
            try:
                why = self.run_tip_shape(recipe, op)
            finally:
                self._unload_in_progress = None
            if why:
                return self._fail("unload", "%s (freeing it stopped: %s)" % (alert, why), op, head)
            caps = self.printer.capabilities().heads[head]
            mm = max(1, min(40, int(caps.capture_mm or 0) + 5 if caps.capture_mm else 40))
            result = self._action("retract", head, op, lambda sub: self.printer.retract(head, mm, sub),
                                  sub=op + ":hand_out")
            if not result.ok:
                return self._fail("unload", "%s (the extruder reverse failed: %s)" % (alert, result.reason),
                                  op, head)
            freed.add(head)
            operation.finish(Commit(alert))
            return Outcome(False, "hand_loaded", alert, op)
        except Exception as original:
            critical = self.operation_manager.cleanup_exception(
                op, original, lambda: self.abort(op, "internal error while freeing hand-fed filament", head),
                "hand-fed removal")
            if critical is not None:
                raise critical from original
            raise

    def _bring_home_parked(self, head, op):
        """Unload of an empty head whose slots openACE left waiting at the hub: bring them home."""
        from .select import Outcome
        keys = list(dict.fromkeys(["head:%s" % head, "printer:motion"] + self._reservation_keys_for_parked(head)))
        operation = self.operation_manager.open(op, head, "unload", keys)
        if operation is None:
            busy = [k for k in keys if self.operation_manager.holder(k) not in (None, op)]
            return Outcome(False, "reserve", "resources busy: %s" % busy, op)
        operation.begin_printer(self._printer_operation_horizon())
        self.last_note = ""
        self._progress("plan", ["position", "unload"])
        self._progress("phase", "position")
        try:
            snap = self.printer.snapshot()
            if snap.active_head != head or not snap.mounted.get(head, False):
                self._progress("step", ("pick_up", None))
                if not self.motion_executor.printer_event(
                        EventKind.HEAD_SELECTED, op + ":select", self.config.select_timeout_s,
                        lambda sub: self.printer.select_head(head, sub),
                        verify=lambda: (self.printer.snapshot().active_head == head
                                        and self.printer.snapshot().mounted.get(head, False)),
                        operation_id=op).ok:
                    return self._fail("select_head", "head %s selection failed" % head, op, head)
            park = self._park(head, op)
            if not park.ok:
                return self._fail("park", "park did not complete%s" % (": %s" % park.reason if park.reason else ""),
                                  op, head)
            self._progress("phase", "unload")
            self._brought_home = []
            why = self._pull_home_head(head, op)
            if why:
                parked = [d for d in (Destination(h, u, s) for (u, s), h in sorted(self.topology.wiring.items())
                                      if h == head) if self.loaded.parked(d)]
                self._pause(None, parked[0] if parked else Destination(head), "unload", why)
                return self._fail("unload", why, op, head)
            moved = ", ".join("%s:%d" % (d.unit, d.slot) for d in self._brought_home)
            note = "head %s was empty; %s brought home" % (head, moved) if moved else "head %s is already empty" % head
            operation.finish(Commit(note))
            return Outcome(True, "done", note, op)
        except Exception as original:
            critical = self.operation_manager.cleanup_exception(
                op, original, lambda: self.abort(op, "internal error during unload", head), "unload",
                completed_cleanup=lambda: self._cleanup_unhanded_assist(op))
            if critical is not None:
                raise critical from original
            raise

    def _retract_to_unit(self, old: Destination, op: str) -> str:
        """Walk the filament back into the ACE in bounded steps until the slot reports empty (the ACE 2
        does NOT hold filament at its outlet sensor on a plain retract: live 2026-09-20, slot 1 came
        straight out of the gear, which is what a spool change wants). A step that observes (almost)
        nothing is a bound spool or the end of the filament, not a reason to keep commanding."""
        unit = self.units[old.unit]
        total = 0.0
        counts = [0.0, 0.0]            # RB-34 (M3): the encoder's and the motor's own sums (None once missing)
        label = self._label(old) if hasattr(self, "_label") else "%s:%d" % (old.unit, old.slot)

        def after():
            """'N mm' (the smaller count, credited) and what each counter read."""
            words = "%d mm" % total
            if counts[0] is not None and counts[1] is not None:
                words += " (encoder %d mm, motor %d mm)" % (counts[0], counts[1])
            return words
        for step in range(self.TO_UNIT_MAX_STEPS):
            snap = unit.snapshot()
            slot = snap.slots[old.slot] if old.slot < len(snap.slots) else None
            if slot is not None and slot.present is False:
                return "filament left the ACE (slot %s reports empty) after %s" % (label, after())
            back = self._adaptive_backoff(old, op, 1000 + step, self.TO_UNIT_STEP_MM, rollback=True,
                                          require_clear=False, command_limit=1)
            # RB-34: progress by the smaller usable count (`actual_mm`, lo)
            observed = float(back.get("actual_mm") or 0.0)
            total += observed
            for i, key in enumerate(("decoder_mm", "motor_mm")):
                value = back.get(key)
                counts[i] = None if counts[i] is None or not isinstance(value, (int, float)) else counts[i] + value
            if back.get("reason") and observed < 10.0:
                return ("filament stopped moving at the ACE after %s (bound spool or filament end); pull it by hand"
                        % after())
            if back.get("reason"):
                return "retract to the ACE stopped after %s: %s" % (after(), back["reason"])
            if observed < 10.0:
                return ("filament stopped moving at the ACE after %s (bound spool or filament end); pull it by hand"
                        % after())
        return "retract to the ACE reached its step limit after %s; slot still reports filament" % after()
