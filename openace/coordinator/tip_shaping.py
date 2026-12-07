"""openACE's own tip shaping (TIP-01, spec sections 2.3 to 2.5).

The coordinator owns the sequence; the printer target only runs moves. For one unload:

  1. choose the profile (`choose_tip`: slot or hand-fed-head override, material map, the recipe's class
     rules, `recipe:pla`) and freeze it with its unload temperature and the head's limits, before
     anything heats or moves;
  2. heat or cool to the unload temperature and settle (`heat_and_settle`), polling the stop;
  3. save the print's G-code state once (`save_tip_state`);
  4. run the profile's segments (`run_tip_segment`), each its own submission, checking for a stop before
     each one, and switching the ACE's rollback assist on after the barrier before the first pull;
  5. on EVERY exit (success, stop, failure; never after a shutdown): the rollback assist off if it was
     armed, then the state restore, which is always the last G-code state command.

A stop is an operator stop, never a fault: it ends the tip shape as "stopped".
"""
from ..domain import tip_recipe as tr
from ..model.tip_profiles import TipProfileBook, material_known, unload_temperature

# A cold idle head with no material and no print target: the recipe's default unload temperature.
COLD_FALLBACK_TARGET_C = 250.0
from .typed_failure import OutcomeClass as C
from .unload import StoppedAtTip, UnloadFailure


def default_tip_book() -> TipProfileBook:
    """The shipped recipe, or a book that refuses every unload and says why (section 2.7: no crash)."""
    try:
        return TipProfileBook(tr.load_recipe())
    except tr.RecipeError as exc:
        return TipProfileBook(None, str(exc))


class TipShapingMixin:
    # ------------------------------------------------------------------ public
    def tip_stop_pending(self) -> str:
        """The stop reason while a tip shape is running and a stop applies to it, else "". Read by the
        checkpoint between moves."""
        running = getattr(self, "_tip_running", None)
        if not running:
            return ""
        op = running[0]
        why = self._aborting(op)
        if why:
            return why
        return "the filament change already finished" if self._closed(op) else ""

    def tip_running(self):
        """`(head, profile name)` while a tip shape runs, else None (edits of that profile are refused)."""
        running = getattr(self, "_tip_running", None)
        return (running[1], running[2]) if running else None

    # ------------------------------------------------------------------ choosing
    def choose_tip(self, old, material):
        """`(tip, problems)`: the frozen choice for unloading `old` (a Destination; `unit` None for a
        hand-fed head). `tip` = {"profile", "why", "temp_c", "limits", "remainder_mm", "net_mm"}."""
        book = getattr(self, "tip_book", None)
        if book is None or book.recipe is None:
            why = book.recipe_problem if book is not None else "no tip-shaping recipe"
            return None, ["tip shaping is unavailable: %s" % why]
        limits_of = getattr(self.printer, "tip_limits", None)
        if limits_of is None:
            return None, ["the printer target cannot run openACE's tip shaping"]
        limits, problem = limits_of(old.head)
        if limits is None:
            return None, ["tip shaping cannot be checked for this head: %s" % problem]
        target = self._tip_fallback_target(old.head, material, limits)
        slot_key = "%s:%d" % (old.unit, old.slot) if old.unit is not None else None
        choice = book.select(slot_key, old.head, material, target)
        profile = choice.profile
        problems = []
        refused = book.refused.get((profile.name, old.head))
        if refused:
            problems.append(refused)
        # Finding 5: the profile's rules run again at every unload, for this head only.
        problems.extend(tr.shape_problems(profile))
        temp = unload_temperature(book.recipe, profile, material, limits.max_temp)
        problems.extend("%s, %s tip shape: %s" % (limits.label, profile.display, p)
                        for p in tr.head_problems(profile, limits, temp_c=temp))
        if problems:
            return None, problems
        return {"profile": profile, "why": choice.why, "temp_c": temp, "limits": limits,
                "remainder_mm": tr.remainder_mm(profile, limits),
                "net_mm": tr.totals(profile).net_retract_mm}, []

    def _tip_fallback_target(self, head, material, limits):
        """The head target the recipe's temperature fallback reads when no material is known. A cold
        idle head (target below min_extrude_temp) says nothing about its filament: the last target this
        print set for the head, else the recipe default (TIP-01 review)."""
        target = self.printer.snapshot().temps.get(head, (0.0, 0.0))[1]
        if material_known(material):
            return target
        floor = limits.min_extrude_temp if limits.min_extrude_temp is not None else 0.0
        if target is None or target < floor:
            last = getattr(self, "last_print_target", None)
            remembered = last(head) if callable(last) else None
            target = remembered if isinstance(remembered, (int, float)) and remembered > 0 \
                else COLD_FALLBACK_TARGET_C
        return target

    # ------------------------------------------------------------------ running
    def _tip_publish(self, **fields):
        last = dict(getattr(self, "tip_last", None) or {})
        last.update(fields)
        self.tip_last = last

    def _tip_stop(self, op, reason=""):
        why = self._aborting(op) or reason or "stopped"
        return UnloadFailure({C.OPERATOR_ABORT}, "tip shaping stopped: %s" % why)

    def run_tip_shape(self, recipe, op):
        """Shape the tip of `recipe["source"]` with the frozen `recipe["tip"]`. Returns "" or an
        UnloadFailure; on success `recipe` gains `reverse_target`, `tip_net_mm` and the remainder."""
        old = recipe["source"]
        tip = recipe["tip"]
        profile, head, temp = tip["profile"], old.head, float(tip["temp_c"])
        head_label = tip["limits"].label
        self.tip_last = {"head": head, "head_label": head_label, "profile": profile.name,
                         "net_mm": tip["net_mm"], "target_c": temp, "result": "running", "reason": ""}
        self._tip_running = (op, head, profile.name)
        self._tip_e_start = None
        self._tip_failure = None
        armed = saved = False
        failure = ""
        try:
            failure = self._tip_heat(old, op, temp)
            if not failure:
                failure = self._tip_on_head(old, op)
            if not failure:
                ok, why = self.printer.save_tip_state(head, op)
                if not ok:
                    failure = UnloadFailure({C.TARGET_ACTION_FAILED},
                                            "tip shaping could not start: %s" % why)
                else:
                    saved = True
                    self._tip_e_start = self._extruder_position(head)   # for the log lines only
            for n, segment in enumerate(tr.segments(profile) if not failure else ()):
                if self._aborting(op) or self._closed(op):
                    failure = self._tip_stop(op)
                    break
                if n == 0 and self._tip_hold(op):
                    # UX-07 R1: a stop held before the first segment: nothing to finish, nothing shaped.
                    failure = StoppedAtTip(self._take_tip_stop(op), False)
                    break
                if segment.arm and not armed:
                    why = self.rollback_assist_on()
                    if why:
                        failure = (self._tip_stop(op) if self._aborting(op) else UnloadFailure(
                            {C.DEVICE_ERROR}, "%s; stopping the tip shaping rather than pulling unassisted"
                            % why))
                        break
                    armed = True
                    self.unload_status["tip_rollback_assist_armed_at_segment"] = n
                failure = self._tip_segment(old, op, n, segment)
                if failure:
                    break
        finally:
            shutdown = self._printer_shut_down()
            if armed and not shutdown:
                self._tip_failure = failure       # TIP-02 review M1: no clear after a failing tip shape
                try:
                    why = self.rollback_assist_off()
                finally:
                    self._tip_failure = None
                if why and not failure:
                    failure = UnloadFailure({C.STOP_UNCONFIRMED}, why)
            if saved and not shutdown:
                ok, why = self.printer.restore_tip_state(head, op)
                if not ok and not failure:
                    failure = UnloadFailure({C.TARGET_ACTION_FAILED}, why)
            self._tip_running = None
            stopped = bool(failure) and C.OPERATOR_ABORT in getattr(failure, "classes", ())
            self._tip_publish(result="stopped" if stopped else "failed" if failure else
                              ("failed" if shutdown else "done"),
                              reason=str(failure) if failure else "")
        if failure:
            return failure
        recipe["reverse_target"] = temp
        recipe["tip_net_mm"] = float(tip["net_mm"])
        return ""

    def _printer_shut_down(self) -> bool:
        probe = getattr(self.printer, "is_shutdown", None)
        try:
            return bool(probe()) if probe is not None else False
        except Exception:
            return False

    def _tip_on_head(self, old, op):
        """The head must be the active extruder: checked before heating and again before segment 1."""
        active = self.printer.snapshot().active_head
        if active != old.head:
            return UnloadFailure({C.TARGET_ACTION_FAILED},
                                 "the head to unload is not the active one; the tip shape would drive "
                                 "another head")
        return ""

    def _tip_heat(self, old, op, temp):
        failure = self._tip_on_head(old, op)
        if failure:
            return failure
        current = self.printer.snapshot().temps.get(old.head, (0.0, 0.0))[0]
        timeout = (self.config.tip_cool_timeout_s if current > temp + 2.0 else self.config.heat_timeout_s)
        heat = getattr(self.printer, "heat_and_settle", None)
        if heat is None:
            return UnloadFailure({C.TARGET_ACTION_FAILED}, "the printer target cannot heat for tip shaping")
        self.unload_status["tip_heat"] = {"target_c": temp, "timeout_s": timeout}
        result = self._action("tip_heat", old.head, op,
                              lambda s: heat(old.head, temp, s,
                                             abort_check=lambda: self._aborting(op) or self._tip_hold(op),
                                             timeout_s=timeout),
                              sub=op + ":tip:heat", timeout_s=timeout + self.config.action_timeout_s)
        if result.ok:
            return ""
        if not self._aborting(op) and not self._closed(op) and self._tip_hold(op):
            # UX-07 R1: the heat (or cool) ended for a held stop: the change stops before the tip.
            return StoppedAtTip(self._take_tip_stop(op), False)
        if self._aborting(op) or self._closed(op) or (result.data or {}).get("stopped"):
            return self._tip_stop(op)
        return UnloadFailure({C.TARGET_ACTION_FAILED}, "tip shaping heat failed: %s" % result.reason,
                             {"before_motion": True})

    def _tip_segment(self, old, op, n, segment):
        sub = "%s:tip:%d" % (op, n)
        moves = [(m.e, m.f, m.dwell_s) for m in segment.moves]
        issued = {}

        def issue(s):
            issued["called"] = True
            r = self.printer.run_tip_segment(old.head, moves, s)
            issued["ok"] = r.ok
            return r
        seconds = sum(m.seconds for m in segment.moves)
        try:
            done = self._action("tip_segment", old.head, op, issue, sub=sub,
                                timeout_s=self.config.action_timeout_s + seconds)
        except Exception:
            if issued.get("called"):
                self.operation_manager.hold_extruder(op, sub, "tip shaping raised after submission")
            raise
        if done.ok:
            return ""
        if not self._nothing_submitted(issued) and not self.operation_manager.submission_stopped(sub):
            self.operation_manager.hold_extruder(op, sub, "tip shaping has no completed motion barrier")
        if self._aborting(op) or self._closed(op):
            return self._tip_stop(op)
        return UnloadFailure({C.TARGET_ACTION_FAILED}, "tip shaping failed: %s" % done.reason,
                             {"before_motion": self._nothing_submitted(issued)})
