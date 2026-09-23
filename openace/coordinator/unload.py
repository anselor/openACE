"""Qualified automatic reverse recipe. Commanded distances never establish slot arrival."""
import math
from types import SimpleNamespace
from .edge_feed import MotionProgress
from ..interfaces.types import EventKind
from ..model.lane_data import identity_key


class AutoUnloadMixin:
    def _unload_recipe(self, old, load, adaptive=False):
        key = "%s:%d" % (old.unit, old.slot)
        caps = self.printer.capabilities().heads[old.head]
        step = caps.capture_step_mm
        distance = self.config.path_clear_mm.get(key)
        unit_caps = self.units[old.unit].capabilities()
        # Operator rule (2026-09-20): with the ACE's assisted retract available there is no reason
        # for coordinated 5 mm pairs. Default to rollback assist wherever the unit supports it and
        # its stop race has been checked; `unload_mode: pairs` remains an explicit opt-out.
        default_mode = "rollback_assist" if getattr(unit_caps, "rollback_assist", False) else "pairs"
        mode = self.config.unload_modes.get(key, default_mode)
        problems = []
        if mode not in ("pairs", "rollback_assist"):
            problems.append("unload_mode must be pairs or rollback_assist")
        if mode == "rollback_assist":
            if not getattr(unit_caps, "rollback_assist", False):
                problems.append("unit does not support rollback assist")
        if not caps.toolhead_sensor:
            problems.append("automatic unload requires a presence sensor on head %s (toolhead_sensor)" % old.head)
        if not self._whole(step) or not 1 <= step <= 5:
            problems.append("automatic reverse step must be a whole number in 1..5")
        if adaptive and distance is None:
            distance = 0
        if not self._whole(distance) or not (0 if adaptive else 1) <= distance <= 1000:
            problems.append("[openace_path %s] path_clear_mm must be measured (1..1000)" % key)
        material = load.identity.material if load.identity else ""
        preflight = getattr(self.printer, "auto_unload_recipe", None)
        if preflight is None:
            problems.append("printer adapter has no qualified automatic unload recipe")
            recipe = None
        else:
            recipe, errors = preflight(old.head, material)
            problems.extend(errors)
            if recipe is not None:
                for amount in recipe.get("remainders", {}).values():
                    if not isinstance(amount, (int, float)) or not math.isfinite(amount) or not 1 <= amount <= 200:
                        problems.append("automatic reverse envelope must be finite and 1..200 mm before tip shaping")
                if not recipe.get("remainders"):
                    problems.append("automatic reverse recipe has no class envelopes")
        if problems:
            return None, problems
        # Freeze the source, config, identity and session before selection/heating.
        return {"source": old, "mode": mode, "step": step, "path_clear_mm": distance,
                "material": material, "identity": self.identities.get(identity_key(old)),
                "session": self.units[old.unit].snapshot().session,
                "unit_identity": self._unit_identity(self.units[old.unit]),
                "printer_session": self.printer.snapshot().session, "recipe": recipe,
                "adaptive": adaptive, "clearance_observed_mm": 0.0,
                "telemetry_generations": {}}, []

    def _auto_guard(self, recipe, op, target=None, require_clear=False):
        old = recipe["source"]
        settle = getattr(self.printer, "settle_motion", None)
        if settle is None:
            self._raise_motion_hold(op, op + ":settle", "no motion barrier")
            return "printer adapter has no motion barrier"
        try:
            ok, why = settle()
        except Exception:
            self._raise_motion_hold(op, op + ":settle", "motion barrier raised")
            raise
        if not ok:
            self._raise_motion_hold(op, op + ":settle", why)
            return "motion barrier failed: " + why
        if self._aborting(op):
            return "aborted: " + self._aborting(op)
        unit = self.units[old.unit]
        snap = unit.snapshot()
        if (not snap.connected or snap.session != recipe["session"]
                or self._unit_identity(unit) != recipe["unit_identity"]):
            return "unload source disconnected or changed session/identity"
        if self.stop_pending.get(old.unit):
            return "unload source has an unresolved stop"
        why = self._source_slot_empty(snap, old)
        if why:
            return why
        if (self.topology.head_for_slot(old.unit, old.slot) != old.head
                or self.identities.get(identity_key(old)) != recipe["identity"]):
            return "unload source wiring/filament identity changed"
        ps = self.printer.snapshot()
        if ps.session != recipe["printer_session"]:
            return "printer session changed"
        if ps.active_head != old.head or not ps.mounted.get(old.head, False):
            return "unload head is no longer mounted"
        at_park = getattr(self.printer, "at_park", None)
        if at_park is None:
            return "printer cannot verify purge position"
        ok, why = at_park(old.head)
        if not ok:
            return "unload head is no longer parked: " + why
        caps = self.printer.capabilities().heads[old.head]
        present = self._presence(old.head, caps)
        if present is None or (require_clear and present is not False):
            return "qualified inlet is unavailable or no longer clear"
        if target is not None:
            ok, why = self.temp_observed_ready(old.head, target)
            if not ok:
                return why
        return ""

    def _unload_attempt(self, sub, motor, mm):
        record = {"id": sub, "motor": motor, "mm": mm, "outcome": "uncertain"}
        self.unload_status["attempts"].append(record)
        return record

    def _auto_ace_retract(self, recipe, op, sub, mm, deadline=None):
        if not recipe.get("adaptive"):
            return self._auto_ace_retract_once(recipe, op, sub, mm, deadline)
        progress = MotionProgress(mm, mm)
        deadline = deadline if deadline is not None else self.clock.now() + self.config.capture_step_timeout_s
        last_telemetry = None
        try:
            while not progress.done:
                amount = progress.next_mm()
                if not amount:
                    old = recipe["source"]
                    return progress.refusal("%s:%d retract" % (old.unit, old.slot))
                why = self._auto_guard(recipe, op)
                if why:
                    return why
                part = sub if progress.commands == 1 else sub + ":catchup:%d" % progress.commands
                why = self._auto_ace_retract_once(recipe, op, part, amount, deadline)
                record = recipe.get("last_reverse_observation")
                if record is not None and record.get("id") == part and record.get("actual_mm") is not None:
                    progress.record(amount, record["actual_mm"])
                    last_telemetry = record.get("telemetry")
                if why:
                    return why
            return ""
        finally:
            # Codex review 2026-09-20: whatever the exit (done, a failed command, a refusal, a guard),
            # the travel this submission observed is published under the PARENT id so the caller
            # credits it and a retry continues from where the filament is.
            if progress.commands:
                recipe["last_reverse_observation"] = {"id": sub, "actual_mm": progress.observed,
                                                      "commanded_mm": progress.commanded,
                                                      "command_count": progress.commands,
                                                      "telemetry": last_telemetry}

    def _auto_ace_retract_once(self, recipe, op, sub, mm, deadline=None):
        old = recipe["source"]
        unit = self.units[old.unit]
        left = self.config.capture_step_timeout_s if deadline is None else deadline - self.clock.now()
        if left <= 0:
            return "clearance deadline exhausted"
        telemetry_entry = None
        if recipe.get("adaptive"):
            if not getattr(unit, "supports_motion_telemetry", False):
                return "adaptive source reverse requires attributable per-move telemetry"
            telemetry_entry = {"id": sub, "mm": mm}
            context = SimpleNamespace(telemetry_generations=recipe.setdefault("telemetry_generations", {}))
            self._measure_telemetry_before(context, telemetry_entry, unit, old.slot)
            recipe.pop("last_reverse_observation", None)
        record = self._unload_attempt(sub, "ace", mm)
        issued = {}
        def issue(s):
            issued["called"] = True
            r = unit.retract(old.slot, mm, left, s)
            issued["ok"] = r.ok
            return r
        self._track_slot(op, old.unit, old.slot)
        ok = self._motion(unit, old.slot, sub, issue, left)
        if not ok:
            if self._nothing_submitted(issued):
                self.unload_status["attempts"].remove(record)
            return "ACE reverse failed: " + self.last_motion_reason
        stop_budget = self.config.stop_confirm_s
        if deadline is not None:
            remaining = deadline - self.clock.now()
            if remaining <= 0:
                return "clearance deadline exhausted before stop confirmation"
            self.config.stop_confirm_s = min(stop_budget, remaining)
        try:
            if not self._confirmed_stop(unit, old.slot, sub + ":stop"):
                return "ACE reverse stop unconfirmed"
        finally:
            self.config.stop_confirm_s = stop_budget
        if deadline is not None and self.clock.now() > deadline:
            return "clearance stop exceeded deadline"
        record["outcome"] = "done"
        if telemetry_entry is not None:
            why = self._auto_guard(recipe, op)
            if why:
                return why
            self._measure_telemetry(telemetry_entry, unit, old.slot)
            try:
                telemetry = self._measure_validate_telemetry(context, telemetry_entry, unit, old.slot, forward=False)
            except Exception as exc:
                return "adaptive reverse observation unavailable; operator assessment required: " + str(exc)
            observed = abs(telemetry["decoder_mm"])
            telemetry_entry["actual_mm"] = observed
            recipe["last_reverse_observation"] = telemetry_entry
            record["telemetry"] = telemetry_entry["telemetry"]
            # Live 2026-09-20: a 1094 mm clearance read a few mm over, a 3 mm band rejected it, nothing
            # was credited, and the retry re-ran the FULL clearance and pulled the filament out of the
            # ACE. Operator rule: an over-read is accepted as is and credited; only a shortfall of
            # more than 10 mm earns a further move (MotionProgress). The ACE's slot-empty flag, not a
            # length band, is what stops a runaway (see _source_slot_empty).
        return ""

    def _auto_extruder_retract(self, old, op, sub, mm):
        record = self._unload_attempt(sub, "ext", mm)
        issued = {}
        def issue(s):
            issued["called"] = True
            r = self.printer.retract(old.head, mm, s)
            issued["ok"] = r.ok
            return r
        try:
            ok = self._action("retract", old.head, op, issue, sub=sub)
        except Exception:
            if issued.get("called"):
                self._hold_extruder(op, sub, "automatic retract raised after submission")
            raise
        if not ok:
            if self._nothing_submitted(issued):
                self.unload_status["attempts"].remove(record)
            elif sub not in self._sub_stopped:
                self._hold_extruder(op, sub, "automatic retract lacks completed barrier")
            return "extruder reverse failed: " + self.last_action_reason
        record["outcome"] = "done"
        return ""

    def _automatic_unload(self, recipe, op, retry=False, clearance_only=False):
        self._unload_in_progress = None
        """`retry=True` (operator, 2026-09-20): the filament is already tip-shaped and back at the
        inlet after a stuck reverse -- no tip-shape macro, no extrusion; just the assisted retract again."""
        old = recipe["source"]
        self.unload_status = {"source": "%s:%d" % (old.unit, old.slot), "attempts": [],
                              "path_clear_mm": recipe["path_clear_mm"], "mode": recipe["mode"], "state": "tip_shape"}
        why = self._auto_guard(recipe, op)
        if why:
            return why
        caps = self.printer.capabilities().heads[old.head]
        if clearance_only:
            # Retry of a stalled hub-clearance retract: the inlet is already clear; nothing else moves.
            if self._presence(old.head, caps) is not False:
                return "inlet reads present again after the clearance stalled; assess the path manually"
            return self._clearance_retract(recipe, op)
        if self._presence(old.head, caps) is not True:
            return "automatic unload requires inlet present before tip shaping; assess unknown path manually"
        # Operator (2026-09-20): the ACE's auto-advance must be OFF before the tip-shape macro and
        # before any reverse. Assist still pushing while the extruder pulls back loads the head's
        # intake fitting (it popped off the printer). Confirmed stop, whether or not an owner exists.
        if old.head in self.buffer_owners:
            if not self._stop_buffer(old.head):
                return "feed assist could not be confirmed off before unload; run OPENACE_RECOVER"
        elif not self._confirmed_stop(self.units[old.unit], old.slot, op + ":assist_off_before_unload", assist=True):
            return "feed assist could not be confirmed off before unload; run OPENACE_RECOVER"
        self.unload_status["assist_off_before_unload"] = True
        self._unload_in_progress = (old, op)   # for _OPENACE_ROLLBACK_ASSIST_ON from inside the tip macro
        ps = self.printer.snapshot()
        # Arm before the vendor macro; the edge may arrive during its own retraction.
        edge_stop = {"issued": False, "error": ""}
        def clear_edge(e):
            matches = (e.source == "printer" and e.session == ps.session and e.seq > ps.seq
                       and e.kind == EventKind.SENSOR_CHANGED and e.data.get("head") == old.head
                       and e.data.get("present") is False)
            owner = self.buffer_owners.get(old.head)
            if matches and recipe["mode"] == "rollback_assist" and owner is not None:
                # Immediate safety STOP, no wait from the sensor callback. The action's barrier
                # and a separately correlated confirmed assist-off follow in the normal flow.
                edge_stop["issued"] = True
                owner["edge_stop"] = True
                try:
                    reply = self.units[old.unit].stop(old.slot, op + ":rollback:edge-stop")
                    if not reply.ok:
                        edge_stop["error"] = "inlet-edge rollback stop rejected"
                except Exception:
                    edge_stop["error"] = "inlet-edge rollback stop raised"
                if edge_stop["error"]:
                    self.stop_pending[old.unit] = True
            return matches
        edge = self._arm(clear_edge, self.config.action_timeout_s + self.config.heat_timeout_s +
                         200 * (self.config.capture_step_timeout_s + self.config.action_timeout_s), op)
        try:
            if retry:
                # Retry after a stuck reverse: the tip is already shaped; only the reverse runs again,
                # with the recipe's largest declared remainder as its envelope.
                remainders = [v for v in recipe["recipe"]["remainders"].values()
                              if isinstance(v, (int, float)) and math.isfinite(v) and 0 < v <= 200]
                bound = int(max(remainders)) if remainders else 200
                target = None
            else:
                sub = op + ":unload_prep"
                issued = {}
                def tip_issue(s):
                    issued["called"] = True
                    r = self.printer.unload_prep(old.head, recipe["material"], s)
                    issued["ok"] = r.ok
                    return r
                try:
                    done = self._action("unload_prep", old.head, op, tip_issue,
                                        timeout_s=self.config.action_timeout_s + self.config.heat_timeout_s)
                except Exception:
                    if issued.get("called"):
                        self._hold_extruder(op, sub, "tip shaping raised after submission")
                    raise
                if not done:
                    if not self._nothing_submitted(issued) and sub not in self._sub_stopped:
                        self._hold_extruder(op, sub, "tip shaping has no completed motion barrier")
                    return "tip shaping failed: " + self.last_action_reason
                data = self.last_action_data
                target, remainder, cls = data.get("target"), data.get("remainder"), data.get("class")
                expected = recipe["recipe"]["remainders"].get(cls)
                if (not isinstance(target, (int, float)) or not math.isfinite(target) or target <= 0
                        or not isinstance(remainder, (int, float)) or not math.isfinite(remainder)
                        or remainder != expected or not 0 < remainder <= 200):
                    return "tip shaping returned invalid/unqualified reverse recipe"
                # Floor conservatively: never command more than the frozen maximum recipe.
                bound = int(remainder)
            self.unload_status.update(state="reverse", reverse_limit_mm=bound, target=target)
            if edge.result == "event" and self._presence(old.head, caps) is not False:
                return "inlet changed back after its clear edge; assess the path manually"
            if recipe["mode"] == "rollback_assist":
                why = self._auto_assisted_reverse(recipe, op, target, bound, caps)
                if why:
                    return why
            else:
                # OPERATOR RULE (2026-09-19 incident): the inlet switch can stick engaged. If it still
                # reads present after 2x the inlet-to-nip distance of paired reverse, the sensor is
                # stuck or the filament is not moving: stop here, never run the long rollback or load.
                clear_limit = int(getattr(self.config, "inlet_clear_limit_mm", 50) or 50)
                reversed_mm = 0
                for i, mm in enumerate(self.capture_steps(bound, recipe["step"])):
                    why = self._auto_guard(recipe, op)
                    if why:
                        return why
                    if self._presence(old.head, caps) is False:
                        break
                    if reversed_mm >= clear_limit:
                        return ("%s inlet sensor still reads present after %d mm of observed paired reverse "
                                "(limit %d mm = 2x inlet-to-nip); sensor stuck or the filament tip sits deeper "
                                "than a normal load; inspect the head before any further motion"
                                % (old.head, reversed_mm, clear_limit))
                    why = self._auto_guard(recipe, op, target)
                    if why:
                        return why
                    sub = op + ":reverse:%d" % i
                    why = self._auto_extruder_retract(old, op, sub + ":ext", mm)
                    if why:
                        return why
                    why = self._auto_guard(recipe, op)  # no thermal requirement for the ACE half
                    if why:
                        return why
                    why = self._auto_ace_retract(recipe, op, sub + ":ace", mm)
                    if why:
                        return why
                    # Count what the filament actually did (ACE encoder), not what was commanded:
                    # live, each 5 mm pair read 3 mm while the head-side slack took up the rest.
                    observed = (recipe.get("last_reverse_observation") or {}).get("actual_mm")
                    reversed_mm += observed if isinstance(observed, (int, float)) and observed >= 0 else mm
            if edge_stop["error"]:
                return edge_stop["error"]
            if edge.result != "event" or self._presence(old.head, caps) is not False:
                return "inlet did not provide a fresh clear edge within reverse envelope"
            # A rollback assist armed from inside the tip macro (hook) must not outlive the reverse.
            if old.head in self.buffer_owners and not self._stop_buffer(old.head):
                return "rollback assist stop unconfirmed after the reverse; recovery required"
            return self._clearance_retract(recipe, op)
        finally:
            edge.cancel()

    @staticmethod
    def _source_slot_empty(snap, old):
        """Operator rule (2026-09-20): the ACE's own per-slot filament flag going empty means the
        filament has been pulled back out of the gear. Nothing may retract it further; it has to be
        reloaded by hand."""
        try:
            slot = snap.slots[old.slot]
        except (IndexError, TypeError, AttributeError):
            return ""
        if slot.present is False or getattr(slot, "filament_state", None) == 0:
            return ("unload source %s:%d reports no filament: the filament has left the ACE; reload the "
                    "spool, then run OPENACE_RECOVER" % (old.unit, old.slot))
        return ""

    def _clearance_retract(self, recipe, op):
        """The hub clearance as ONE command (shortfall carry-over inside the retract). On a retry the
        command is what is still missing from the saved clearance (operator, 2026-09-20: a stall in this
        phase retries here, from where the filament is; nothing is fed back to the head)."""
        old = recipe["source"]
        self.unload_status["state"] = "clearance"
        clearance_timeout = (self.config.adaptive_timeout_s if recipe.get("adaptive")
                             else self.config.retract_timeout_s)
        deadline = self.clock.now() + clearance_timeout
        if recipe.get("adaptive") and getattr(self, "_selection_adaptive_deadline", None) is not None:
            deadline = min(deadline, self._selection_adaptive_deadline)
        done = float(recipe.get("clearance_observed_mm", 0.0) or 0.0)
        remaining = int(math.ceil(max(0.0, recipe["path_clear_mm"] - done)))
        if remaining <= 0:
            remaining = 0
        maximum = int(getattr(self.units[old.unit].capabilities(), "max_feed_mm", 0) or 0) or max(remaining, 1)
        for i, mm in enumerate(self.capture_steps(remaining, max(50, maximum)) if remaining else []):
            why = self._auto_guard(recipe, op, require_clear=True)
            if why:
                return why
            if recipe.get("adaptive"):
                why = self._adaptive_retract_source(recipe, op, op + ":path:%d:%d" % (recipe.get("clearance_tries", 0), i), mm, deadline)
            else:
                why = self._auto_ace_retract(recipe, op, op + ":path:%d:%d" % (recipe.get("clearance_tries", 0), i), mm, deadline)
            if why:
                recipe["clearance_tries"] = recipe.get("clearance_tries", 0) + 1
                return why
            why = self._auto_guard(recipe, op, require_clear=True)
            if why:
                return why
        if self.clock.now() > deadline:
            return "clearance deadline exhausted during final verification"
        self.unload_status["state"] = "recipe_complete"
        self.unload_status["evidence"] = ("fresh inlet clear plus correlated reverse telemetry; hub clearance not established"
                                           if recipe.get("adaptive") else
                                           "fresh inlet clear plus qualified commanded recipe; slot arrival not established")
        return ""

    def rollback_assist_on(self):
        """Called by the vendor tip-shape macro (hook `_OPENACE_ROLLBACK_ASSIST_ON`) right before its
        fast pulls: the ACE switches to assisted unload so it pays filament out while the extruder
        pulls, instead of the pull loading the head's intake fitting (operator, 2026-09-20). Outside
        an openACE unload it does nothing and says so."""
        pending = getattr(self, "_unload_in_progress", None)
        if not pending:
            return "no openACE unload in progress; rollback assist not armed"
        old, op = pending
        why = self._start_buffer(old, op, direction="rollback")
        if why:
            return "rollback assist could not be armed: %s" % why
        self.unload_status["rollback_assist_from_macro"] = True
        return ""

    def _auto_assisted_reverse(self, recipe, op, target, bound, caps):
        """Assist only spans monotonic reverse moves, never mixed vendor tip shaping."""
        old = recipe["source"]
        if self._presence(old.head, caps) is False:
            return ""  # tip macro supplied the fresh edge; do not arm a free strand
        why = self._auto_guard(recipe, op, target)
        if why:
            return why
        why = self._start_buffer(old, op, direction="rollback")
        if why:
            return why
        error = ""
        # With the ACE pulling in step, the extruder simply reverses until the inlet clears; the
        # inlet-edge callback stops the assist the moment it does, so a move is at most
        # assisted_reverse_step_mm (one inlet-to-nip) beyond the edge -- not 5 mm pairs.
        step = max(recipe["step"], min(int(self.config.assisted_reverse_step_mm), bound))
        try:
            for i, mm in enumerate(self.capture_steps(bound, step)):
                why = self._auto_guard(recipe, op)
                if why:
                    error = why
                    break
                if self._presence(old.head, caps) is False:
                    break
                why = self._auto_guard(recipe, op, target)
                if why:
                    error = why
                    break
                # The barrier in the second guard yields: the inlet may clear during it and
                # the callback may already have stopped assist. Do not retract against idle ACE.
                if self._presence(old.head, caps) is False:
                    break
                why = self._auto_extruder_retract(old, op, op + ":rollback:%d:ext" % i, mm)
                if why:
                    error = why
                    break
        finally:
            # Every retract action has completed its barrier (or retains printer:motion).
            # An uncertain assist stop always prevents subsequent bounded mode-1 commands.
            if not self._stop_buffer(old.head):
                error = "rollback assist stop unconfirmed; recovery required"
        return error

    def _adaptive_retract_source(self, recipe, op, sub, mm, deadline=None):
        """One bounded, observed source withdrawal. Observation is not evidence of an empty hub."""
        if not recipe.get("adaptive"):
            return "adaptive retract requires an adaptive unload recipe"
        maximum = int(getattr(self.units[recipe["source"].unit].capabilities(), "max_feed_mm", 0) or 0) or 50
        if not self._whole(mm) or not 1 <= mm <= max(50, maximum):
            return "adaptive source retract must be whole millimetres in 1..%d" % max(50, maximum)
        why = self._auto_guard(recipe, op, require_clear=True)
        if why:
            return why
        old = recipe["source"]
        unit = self.units[old.unit]
        if not getattr(unit, "supports_motion_telemetry", False):
            return "adaptive source reverse requires attributable per-move telemetry"
        why = self._auto_ace_retract(recipe, op, sub, mm, deadline)
        record = recipe.get("last_reverse_observation")
        if record and record["id"] == sub and record.get("actual_mm") is not None:
            # Credit what was observed even when the step then failed: a retry must continue from
            # where the filament IS, never repeat the whole clearance (live 2026-09-20).
            recipe["clearance_observed_mm"] = recipe.get("clearance_observed_mm", 0.0) + record["actual_mm"]
            self.unload_status["clearance_observed_mm"] = recipe["clearance_observed_mm"]
            self.unload_status.setdefault("clearance_observations", []).append(record)
        if why:
            return why
        why = self._auto_guard(recipe, op, require_clear=True)
        if why:
            return why
        if not record or record["id"] != sub:
            return "adaptive reverse observation is missing for this submission"
        return ""
