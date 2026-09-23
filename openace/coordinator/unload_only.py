"""Unload a head's filament back toward its ACE without loading anything (OPENACE_UNLOAD).

Operator (2026-09-20): the vendor screen's own unload cannot be used on this machine once openACE
owns the T commands -- the screen's "extruder 2" sends T1, which openACE maps to a virtual tool --
so spool changes need an openACE path: mount the head, park, heat, run the same tip-shape unload a
swap runs, retract the hub clearance, mark the head empty, and optionally walk the filament back to
the ACE's own parking point in bounded steps.
"""
import math

from ..interfaces.types import EventKind
from ..model.loaded import Evidence, HeadLoad
from ..model.topology import Destination
from .reservations import unit_keys


class UnloadOnlyMixin:
    TO_UNIT_STEP_MM = 300
    TO_UNIT_MAX_STEPS = 12

    def unload_head(self, head: str, to_unit: bool = False):
        from .select import Outcome
        op = self._op("unload")
        self.abort_requested = ""
        paused = getattr(self, "paused", None)
        if paused:
            return Outcome(False, "paused", "openACE is paused after a failed %s (%s); run OPENACE_RECOVER CLEAR_PAUSE=1 "
                           "to clear first" % (paused["stage"], paused["reason"]), op)
        stop_refusal = self._unit_stop_refusal(*self.units)
        if stop_refusal:
            return Outcome(False, "preflight", stop_refusal, op)
        if head not in self.topology.heads:
            return Outcome(False, "preflight", "unknown head %s" % head, op)
        load = self.loaded.get(head)
        if load.state == "empty" and load.verified_empty:
            return Outcome(True, "done", "head %s is already empty" % head, op)
        if load.state != "loaded" or not load.verified or load.destination is None or load.destination.is_direct:
            return Outcome(False, "preflight", "head %s loaded state is not a verified ACE load; run OPENACE_RECOVER HEAD=%s"
                           % (head, head), op)
        old = load.destination
        caps = self.printer.capabilities().heads[head]
        unload_temp = float(load.identity.nozzle_temp) if load.identity and load.identity.nozzle_temp else 0.0
        if not unload_temp:
            return Outcome(False, "preflight", "no unload temperature for head %s: set the filament identity "
                           "(OPENACE_SET_FILAMENT)" % head, op)
        adaptive = bool(self._adaptive_sources(old))   # per-move telemetry available, as a swap decides it
        recipe, problems = self._unload_recipe(old, load, adaptive=adaptive)
        if problems:
            return Outcome(False, "preflight", "; ".join(problems), op)
        if adaptive and self.config.read_learned_path:
            try:
                learned = self.config.read_learned_path(old, self._adaptive_fingerprint(old))
            except Exception:
                learned = None
            if learned is not None:
                recipe["path_clear_mm"] = int(math.ceil(learned))
        recipe["clearance_known"] = recipe["path_clear_mm"] > 0
        self._selection_unload_recipe = recipe
        self._selection_adaptive_sources = []
        self._selection_adaptive_deadline = None
        keys = ["head:%s" % head, "printer:motion"] + unit_keys(old.unit, old.slot, self.units[old.unit].capabilities())
        if not self.reservations.acquire(keys, op):
            busy = [k for k in keys if self.reservations.holder(k) not in (None, op)]
            return Outcome(False, "reserve", "resources busy: %s" % busy, op)
        problems = self._preflight(old, caps, needs_change=False, unloading=True, load_temp=unload_temp, purge_mm3=0.0)
        if problems:
            self.reservations.release(op)
            return Outcome(False, "preflight", "; ".join(problems), op)
        self._begin_op(op, head)
        self._begin_printer_operation()
        self.last_note = ""
        try:
            r = self.printer.set_temp(head, unload_temp, op + ":heat")
            if not r.ok:
                return self._fail("heat", "set_temp rejected: %s" % r.reason, op, head)
            snap = self.printer.snapshot()
            if snap.active_head != head:
                if not self._printer_event(EventKind.HEAD_SELECTED, op + ":select", self.config.select_timeout_s,
                                           lambda sub: self.printer.select_head(head, sub),
                                           verify=lambda: self.printer.snapshot().active_head == head, op=op):
                    return self._fail("select_head", "head %s selection failed" % head, op, head)
            elif not snap.mounted.get(head, False):
                if not self._printer_event(EventKind.HEAD_SELECTED, op + ":mount", self.config.select_timeout_s,
                                           lambda sub: self.printer.select_head(head, sub),
                                           verify=lambda: self.printer.snapshot().mounted.get(head, False), op=op):
                    return self._fail("select", "head %s is the active extruder but is not mounted and could "
                                      "not be: %s" % (head, self._mount_evidence(head)), op, head)
            # Same rule as a swap: the disk says unknown before any filament moves.
            if self.loaded.mark_unknown(head, interrupted=True) is False:
                out = self._fail("persist", "could not record the unload on disk before moving filament; "
                                 "fix persistence (save_variables) and retry", op, head)
                self.loaded.set(head, load)         # nothing moved: the verified record still holds
                return out
            if not self._action("park", head, op, lambda sub: self.printer.park(head, sub)):
                why = self.last_action_reason
                return self._fail("park", "park did not complete%s" % (": %s" % why if why else ""), op, head)
            quiet_problem = self._quiet_sensor(head, op)
            if quiet_problem:
                return self._fail("quiet", quiet_problem, op, head)
            self._selection_adaptive_deadline = self.clock.now() + self.config.adaptive_timeout_s
            if not self._heater_ready(head, unload_temp, op + ":unload_heat"):
                return self._fail("unload", "head %s did not reach unload temperature %.0f" % (head, unload_temp), op, head)
            why = self._automatic_unload(recipe, op)
            retry_reasons = []
            while why and self._unload_retryable(why) and len(retry_reasons) < self.config.unload_retries \
                    and not self._aborting(op) and (self._unload_needs_reseat(old) or recipe.get("adaptive")):
                retry_reasons.append(why)
                if self._unload_needs_reseat(old):
                    reseat = self._reseat_for_unload(old, load, unload_temp, op)
                    if reseat:
                        why = "%s; re-seat failed: %s" % (why, reseat)
                        break
                    why = self._automatic_unload(recipe, op, retry=True)
                else:
                    why = self._automatic_unload(recipe, op, retry=True, clearance_only=True)
            if retry_reasons:
                self.unload_status["retries"] = retry_reasons
            if why:
                self.unload_status["state"] = "failed"
                self.unload_status["reason"] = why
                self._pause(None, old, "unload", why)
                return self._fail("unload", why, op, head)
            self.loaded.set(head, HeadLoad.empty(Evidence.TOOLHEAD_SENSOR))
            self._head_tool.pop(head, None)
            note = ""
            if to_unit:
                note = self._retract_to_unit(old, op)
                if self.stop_pending.get(old.unit):
                    # The head is empty, but the unit has an unresolved stop: report it as a failure
                    # so reservations stay held until OPENACE_RECOVER confirms.
                    return self._fail("retract_to_unit", note or "ACE stop unconfirmed after the retract to the unit", op, head)
            restore = self._restore_quieted(op)          # the runout sensor quieted for the unload
            if restore:
                note = (note + "; " + restore) if note else restore
            self.printer.set_temp(head, 0.0, op + ":cool")
            self._end_op(op)
            self.reservations.release(op)
            self._end_printer_operation()
            return Outcome(True, "done", note, op)
        except Exception:
            self.abort(op, "internal error during unload", head)
            raise

    def _retract_to_unit(self, old: Destination, op: str) -> str:
        """Walk the filament back into the ACE in bounded steps until the slot reports empty (the ACE 2
        does NOT hold filament at its outlet sensor on a plain retract: live 2026-09-20, slot 1 came
        straight out of the gear, which is what a spool change wants). A step that observes (almost)
        nothing is a bound spool or the end of the filament, not a reason to keep commanding."""
        unit = self.units[old.unit]
        total = 0.0
        for step in range(self.TO_UNIT_MAX_STEPS):
            snap = unit.snapshot()
            slot = snap.slots[old.slot] if old.slot < len(snap.slots) else None
            if slot is not None and (slot.present is False or getattr(slot, "filament_state", None) == 0):
                return "filament left the ACE (slot %s:%d reports empty) after %d mm" % (old.unit, old.slot, total)
            back = self._adaptive_backoff(old, op, 1000 + step, self.TO_UNIT_STEP_MM, rollback=True,
                                          require_clear=False, command_limit=1)
            observed = float(back.get("actual_mm") or 0.0)
            total += observed
            if back.get("reason") and observed < 10.0:
                return "filament stopped moving at the ACE after %d mm (bound spool or filament end); pull it by hand" % total
            if back.get("reason"):
                return "retract to the ACE stopped after %d mm: %s" % (total, back["reason"])
            if observed < 10.0:
                return "filament stopped moving at the ACE after %d mm (bound spool or filament end); pull it by hand" % total
        return "retract to the ACE reached its step limit after %d mm; slot still reports filament" % total
