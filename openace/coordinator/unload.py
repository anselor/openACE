"""Qualified automatic reverse recipe. Commanded distances never establish slot arrival."""
import json
import math
import logging
from .wording import retry_words
from .edge_feed import MotionProgress, UNREADABLE_SETTLE_S
from ..interfaces.types import EventKind, FailureClass
from .typed_failure import (OutcomeClass, TypedFailure, telemetry_values, slot_reading, SLOT_EMPTY_CAUSES,
                            SLOT_UNREADABLE_CAUSES, TELEMETRY_CAUSES)
from ..model.lane_data import identity_key
from .unit_caps import holds_filament_when_idle, measures_travel
from .observations import move_counts
from .assist_state import ASSIST_DROPPED, ASSIST_ENABLED, ASSIST_UNCERTAIN
from .assist import DROP_WORD


# Stage 2's unload types are the shared typed outcomes (typed_failure.py), used on the load side too.
UnloadClass = OutcomeClass


# Track 1: only measured no-progress and a refusal before any motion may be retried. A possibly
# executed reverse stays non-retryable even after a confirmed stop until track 3 can bound it.
# Refusal audit 2026-11-28 proposed widening this; tried and reverted the same night. The other
# classes either leave how far the filament already moved unknown (a faulted or budget-cut reverse:
# retracting the same distance again is how a spool is drawn out of the unit), or repeat a failure a
# retry cannot change (a cold head refuses the extruder retract every time). They pause, and RESUME
# starts the unload again from a sensor reading. Widen only with a bounded retract.
UNLOAD_RETRYABLE = frozenset((UnloadClass.NO_PROGRESS, UnloadClass.NOT_SUBMITTED))

# UNLOAD-01 (docs/design/2026-12-06-unload01-measure-dont-repeat.md). Dev-time constants, not settings.
UNLOAD_PROGRESS_MM = 5.0        # ACE encoder travel (about 4 quanta) that counts as a try that moved
UNLOAD_SLACK_MM = 30.0          # max(30, gap measured on a good unload): buffer spring travel; never lower
RETAINED_PURGE_MAX_MM = 500     # case (b): everything one purge of a broken strand may push
UNLOAD_STALL_TRIES = 2          # owner OD2: stop after this many no-progress tries in a row


class UnloadFailure(TypedFailure):
    """A failed unload step (see TypedFailure); a plain string is never retryable."""
    @property
    def retryable(self):
        return self.eligible(UNLOAD_RETRYABLE)


# UX-07 (owner, 2026-12-07): how far the head's E may sit forward of where the tip shape left it and the
# shaped tip still be trusted. Further forward, something pushed the filament back down (a prime line,
# a console G1 E, the screen's Extrude) and the tip is shaped again.
TIP_MEMORY_FORWARD_MM = 1.0


class StoppedAtTip(UnloadFailure):
    """UX-07: a held stop taken at the tip, not a failure. `shaped` True: the tip finished and nothing
    was pulled back; False: it was taken before the first segment (the tip heat), nothing was shaped.
    The selection reads it first, before any retry, settle or fault wording."""
    def __new__(cls, reason, shaped):
        self = UnloadFailure.__new__(cls, {UnloadClass.OPERATOR_ABORT}, reason, {"shaped": bool(shaped)})
        return self

    def __reduce__(self):
        return (type(self), (str(self), self.detail.get("shaped", False)))

    def amended(self, reason, *extra):
        """A new reason: still the stop taken at the tip, unless classes are added, which makes it an
        ordinary unload failure (the base class's `amended` would call this constructor wrongly)."""
        if extra:
            return UnloadFailure(self.classes | set(extra), reason, self.detail)
        return StoppedAtTip(reason, self.shaped)

    @property
    def shaped(self):
        return bool(self.detail.get("shaped"))


C = UnloadClass

# I5: one re-read of an unreadable slot flag after this settle (spec: bounded, <= 1 s).


class AutoUnloadMixin:
    @staticmethod
    def _nothing_submitted(issued) -> bool:
        """DEFINITE evidence that no command reached the unit or the printer, the only case in which a
        provisional attempt may be dropped: the primitive was never called (an abort was pending, so
        `_motion`/`_action` refused before issuing), or it RETURNED an `OpResult` with `ok` False. By
        the driver and adapter contracts an `ok` False result is a refusal made before anything was
        written to the port or dispatched as G-code (`Ace2Driver` rejects on the request path, the
        adapter before `run_script_from_command`). A primitive that raised after being called proves
        nothing either way and its entry stays uncertain."""
        return not issued.get("called") or ("ok" in issued and not issued["ok"])

    def _measure_telemetry(self, entry, unit, slot):
        """Attach the unit's observation of move `entry['id']` (plain data, for status)."""
        entry['telemetry_slot'] = slot
        entry['telemetry'] = self._observation_record(
            self._observation(unit.unit_id, unit.snapshot().session, entry['id']))

    def _unload_recipe(self, old, load, adaptive=False, path_clear=None):
        """`path_clear`: a route length the caller already has (the learned one), used when nothing
        is configured for this source."""
        key = "%s:%d" % (old.unit, old.slot)
        caps = self.printer.capabilities().heads[old.head]
        step = caps.capture_step_mm
        distance = self.config.path_clear_mm.get(key)
        if distance is None and path_clear is not None:
            distance = int(math.ceil(path_clear))
        unit_caps = self.units[old.unit].capabilities()
        # Operator rule (2026-09-20): with the ACE's assisted retract available there is no reason
        # for coordinated 5 mm pairs. Default to rollback assist wherever the unit supports it and
        # its stop race has been checked; `unload_mode: pairs` remains an explicit opt-out.
        default_mode = "rollback_assist" if unit_caps.assist.rollback else "pairs"
        mode = self.config.unload_modes.get(key, default_mode)
        problems = []
        if mode not in ("pairs", "rollback_assist"):
            problems.append("unload_mode must be pairs or rollback_assist")
        if mode == "rollback_assist":
            if not unit_caps.assist.rollback:
                problems.append("unit does not support rollback assist")
        if not caps.toolhead_sensor:
            problems.append("automatic unload requires a presence sensor on head %s (toolhead_sensor)" % old.head)
        if not self._whole(step) or not 1 <= step <= 5:
            problems.append("automatic reverse step must be a whole number in 1..5")
        if adaptive and distance is None:
            distance = 0
        if not self._whole(distance) or not (0 if adaptive else 1) <= distance <= 5000:
            problems.append("[openace_path %s] path_clear_mm must be measured (1..5000)" % key)
        material = load.identity.material if load.identity else ""
        # TIP-01: openACE chooses the tip shape first (slot override, material map, class rules) and
        # freezes it, with its unload temperature and this head's limits, before anything heats.
        tip, errors = self.choose_tip(old, material)
        problems.extend(errors)
        recipe = None
        preflight = getattr(self.printer, "auto_unload_recipe", None)
        if preflight is None:
            problems.append("printer adapter has no qualified automatic unload recipe")
        elif tip is not None:
            recipe, errors = preflight(old.head, tip["profile"])
            problems.extend(errors)
            if recipe is not None:
                for amount in recipe.get("remainders", {}).values():
                    if not isinstance(amount, (int, float)) or not math.isfinite(amount) or not 1 <= amount <= 200:
                        problems.append("automatic reverse envelope must be finite and 1..200 mm before tip shaping")
                if not recipe.get("remainders"):
                    problems.append("automatic reverse recipe has no tip-shape envelope")
        if problems:
            return None, problems
        # Freeze the source, config, identity and session before selection/heating.
        return {"source": old, "mode": mode, "step": step, "path_clear_mm": distance,
                "material": material, "identity": self.identities.get(identity_key(old)),
                "session": self.units[old.unit].snapshot().session,
                "unit_identity": self._unit_identity(self.units[old.unit]),
                "printer_session": self.printer.snapshot().session, "recipe": recipe, "tip": tip,
                "adaptive": adaptive, "clearance_observed_mm": 0.0}, []

    def _auto_guard(self, recipe, op, require_clear=False):
        old = recipe["source"]
        why = self._closed(op)      # I4: a finished operation issues nothing, not even a barrier
        if why:
            return why
        settle = getattr(self.printer, "settle_motion", None)
        if settle is None:
            self.operation_manager.handle(op).hold_motion(op + ":settle", "no motion barrier")
            return UnloadFailure({C.TARGET_ACTION_FAILED}, "printer adapter has no motion barrier")
        try:
            ok, why = settle()
        except Exception:
            self.operation_manager.handle(op).hold_motion(op + ":settle", "motion barrier raised")
            raise
        if not ok:
            self.operation_manager.handle(op).hold_motion(op + ":settle", why)
            return UnloadFailure({C.TARGET_ACTION_FAILED}, "motion barrier failed: " + why)
        why = self._closed(op)      # the barrier pumps the reactor: a callback abort may have run
        if why:
            return why
        if self._aborting(op):
            return UnloadFailure({C.OPERATOR_ABORT}, "aborted: " + self._aborting(op))
        unit = self.units[old.unit]
        snap = unit.snapshot()
        why = self._unload_source_admission(recipe, op, unit, snap)
        if why:
            return why
        if self._source_slot_unreadable(snap, old):
            why, snap = self._reread_source_slot(unit, op, old)
            if why:
                return why
            # F6: the re-read yielded to the reactor. Everything admitted before it is re-established
            # on the same evidence before any physical work: operation open (checked by the re-read),
            # session/identity and stop obligations (including any the driver newly lists, R2) here,
            # wiring, printer and slot presence below.
            unit = self.units.get(old.unit)
            if unit is None:
                return UnloadFailure({C.SESSION_OR_DEVICE_CHANGED}, "unload source is no longer configured")
            snap = unit.snapshot()
            why = self._unload_source_admission(recipe, op, unit, snap)
            if why:
                return why
            if self._source_slot_unreadable(snap, old):
                return UnloadFailure({C.SENSOR_UNREADABLE},
                                     "unload source %s:%d filament flag is unreadable; nothing further moves: "
                                     "check the unit, then %s (after %s; possible causes: %s)"
                                     % (old.unit, old.slot, retry_words(self), self._unload_travel(),
                                        SLOT_UNREADABLE_CAUSES))
        why = self._source_slot_empty(snap, old)
        if why and self._presence(old.head, self.printer.capabilities().heads[old.head]) is True:
            # RB-28 P2 (runout tail): the slot no longer holds the filament still at the head, so
            # nothing upstream can pull it back; the runout purge takes it out.
            return UnloadFailure({C.RETAINED}, "%s; filament still at head %s" % (why, old.head),
                                 {"released": True})
        if why:
            return UnloadFailure({C.INSPECT}, "%s (reads empty mid-retract after %s; %s; possible causes: %s)" % (
                why, self._unload_travel(), slot_reading(snap.slots[old.slot]), SLOT_EMPTY_CAUSES))
        if (self.topology.head_for_slot(old.unit, old.slot) != old.head
                or self.identities.get(identity_key(old)) != recipe["identity"]):
            return UnloadFailure({C.SESSION_OR_DEVICE_CHANGED}, "unload source wiring/filament identity changed")
        ps = self.printer.snapshot()
        if ps.session != recipe["printer_session"]:
            return UnloadFailure({C.SESSION_OR_DEVICE_CHANGED}, "printer session changed")
        if ps.active_head != old.head or not ps.mounted.get(old.head, False):
            return UnloadFailure({C.TARGET_ACTION_FAILED}, "unload head is no longer mounted")
        at_park = getattr(self.printer, "at_park", None)
        if at_park is None:
            return UnloadFailure({C.TARGET_ACTION_FAILED}, "printer cannot verify purge position")
        ok, why = at_park(old.head)
        if not ok:
            return UnloadFailure({C.TARGET_ACTION_FAILED}, "unload head is no longer parked: " + why)
        caps = self.printer.capabilities().heads[old.head]
        present = self._presence(old.head, caps)
        if present is None or (require_clear and present is not False):
            return UnloadFailure({C.SENSOR_UNREADABLE if present is None else C.INSPECT},
                                 "qualified inlet is unavailable or no longer clear")
        # No nozzle-temperature condition here (owner on hardware, 2026-11-28): "Tip shaping needs to
        # be at temp and capture/purge does as well. Pullback and feed should not care about the
        # temperature ... retracting with ACE pullback is a just in case measure in case a little is
        # still gripped by the extruder. But it should be above the hotend." A retried pull refused
        # with "heater target is 220, not the frozen 250" on filament that only needed pulling.
        # Klipper's own cold-extrude limit is the only thermal rule on the short extruder retract.
        return ""

    def _unload_travel(self):
        """What this unload has reversed so far, for the operator (00-evidence §9): the extruder and ACE
        commands that completed, and the ACE encoder's measurement where the unit measured it."""
        status = getattr(self, "unload_status", None) or {}
        attempts = status.get("attempts", [])
        finished = [a for a in attempts if a.get("outcome") in ("done", "stopped")]
        ext = sum(a.get("mm", 0) for a in finished if a.get("motor") == "ext")
        ace = sum(a.get("mm", 0) for a in finished if a.get("motor") == "ace")
        # RB-34 (L3): the encoder's and the motor's own counts, never the credit presented as "the encoder"
        measured, motors = [], []
        for a in finished:
            if a.get("motor") != "ace":
                continue
            if isinstance(a.get("decoder_mm"), (int, float)):
                measured.append(abs(float(a["decoder_mm"])))
            elif isinstance(a.get("telemetry"), dict) and isinstance(a["telemetry"].get("travel_mm"), (int, float)):
                measured.append(abs(a["telemetry"]["travel_mm"]))
            else:
                continue
            motors.append(a.get("motor_mm") if isinstance(a.get("motor_mm"), (int, float)) else None)
        words = ""
        if measured:
            words = ", %.0f mm measured by the ACE encoder" % sum(measured)
            if motors and None not in motors and abs(sum(motors) - sum(measured)) >= 1:
                words += " and %.0f mm by its motor" % sum(motors)
        text = "extruder %g mm, ACE %g mm commanded%s" % (ext, ace, words)
        totals = status.get("totals")
        if totals and totals.get("tries"):
            # UNLOAD-01: the assisted reverse gives the ACE no length; what it measured is the evidence.
            text += self._assisted_travel_words(totals)
        return text

    @staticmethod
    def _assisted_travel_words(totals):
        tries = int(totals.get("tries") or 0)
        unmeasured = int(totals.get("unmeasured_tries") or 0)
        words = "; over %d %s of the assisted reverse the extruder completed %g mm" % (
            tries, "try" if tries == 1 else "tries", totals.get("ext_completed_mm", 0))
        if unmeasured < tries:
            words += " and the ACE encoder measured %.0f mm coming back" % float(totals.get("ace_encoder_mm") or 0.0)
        if unmeasured:
            words += " (no ACE encoder reading on %d %s)" % (unmeasured, "try" if unmeasured == 1 else "tries")
        return words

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
        usable = True
        try:
            while not progress.done:
                amount = progress.next_mm()
                if not amount:
                    old = recipe["source"]
                    refusal = progress.refusal("%s:%d retract" % (old.unit, old.slot))
                    return UnloadFailure(refusal.classes, refusal)   # a spent budget is not no-progress
                why = self._auto_guard(recipe, op)
                if why:
                    return why
                part = sub if progress.commands == 1 else sub + ":catchup:%d" % progress.commands
                why = self._auto_ace_retract_once(recipe, op, part, amount, deadline)
                record = recipe.get("last_reverse_observation")
                if record is not None and record.get("id") == part and record.get("actual_mm") is not None:
                    # RB-34 (H1): progress by the smaller count; the larger is carried beside it (observed_high)
                    progress.record(amount, record["actual_mm"], record.get("high_mm"), record.get("decoder_mm"),
                                    record.get("motor_mm"))
                    usable = usable and record.get("decoder_usable", True) is not False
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
                                                      "high_mm": progress.observed_high,
                                                      "decoder_mm": progress.decoder_sum,
                                                      "motor_mm": progress.motor_sum,
                                                      "decoder_usable": usable,
                                                      "commanded_mm": progress.commanded,
                                                      "command_count": progress.commands,
                                                      "telemetry": last_telemetry}

    def _auto_ace_retract_once(self, recipe, op, sub, mm, deadline=None):
        old = recipe["source"]
        unit = self.units[old.unit]
        why = self._closed(op)
        if why:
            return why
        left = self.config.capture_step_timeout_s if deadline is None else deadline - self.clock.now()
        if left <= 0:
            return UnloadFailure({C.BUDGET_EXHAUSTED}, "clearance deadline exhausted")
        telemetry_entry = None
        if recipe.get("adaptive"):
            if not measures_travel(unit):
                return UnloadFailure({C.INTERNAL_ERROR},
                                     "adaptive source reverse requires attributable per-move telemetry")
            telemetry_entry = {"id": sub, "mm": mm}
            recipe.pop("last_reverse_observation", None)
        record = self._unload_attempt(sub, "ace", mm)
        issued = {}
        def issue(s):
            issued["called"] = True
            r = unit.retract(old.slot, mm, left, s)
            issued["ok"] = r.ok
            return r
        self.operation_manager.handle(op).track_slot(old.unit, old.slot)
        motion = self._motion(unit, old.slot, sub, issue, left)
        if not motion.ok:
            if self._nothing_submitted(issued):
                self.unload_status["attempts"].remove(record)
                cls = C.OPERATOR_ABORT if motion.evidence.kind == "abort" else C.NOT_SUBMITTED
                return UnloadFailure({cls}, "ACE reverse failed: " + motion.reason)
            return self._ace_reverse_fault(unit, old, op, sub, mm, motion, record)
        why = self._closed(op)
        if why:
            # I4: a callback abort finished the operation while this reverse ran; its own confirmed
            # stops covered this slot. Nothing further is issued, not even another stop.
            record["outcome"] = "done"
            return why
        stop_budget = self.config.stop_confirm_s
        if deadline is not None:
            remaining = deadline - self.clock.now()
            if remaining <= 0:
                return UnloadFailure({C.BUDGET_EXHAUSTED}, "clearance deadline exhausted before stop confirmation")
            self.config.stop_confirm_s = min(stop_budget, remaining)
        try:
            if not self._confirmed_stop(unit, old.slot, sub + ":stop"):
                return UnloadFailure({C.STOP_UNCONFIRMED}, "ACE reverse stop unconfirmed")
        finally:
            self.config.stop_confirm_s = stop_budget
        if deadline is not None and self.clock.now() > deadline:
            return UnloadFailure({C.BUDGET_EXHAUSTED}, "clearance stop exceeded deadline")
        record["outcome"] = "done"
        if telemetry_entry is not None:
            why = self._auto_guard(recipe, op)
            if why:
                return why
            self._measure_telemetry(telemetry_entry, unit, old.slot)
            travel, why, _seen = self._measured_travel(old.unit, unit.snapshot().session, sub)
            if not why and travel > 0:
                why = "wrong encoder direction (encoder %g mm)" % travel
            if why:
                # RB-34: only a missing or refused observation, or a wrong direction, ends here; a disagreement
                # between the counts never does (the unit credits the smaller)
                label = self._label(old) if hasattr(self, "_label") else "%s:%d" % (old.unit, old.slot)
                return UnloadFailure({C.INSPECT},
                                     "adaptive reverse observation unavailable; operator assessment required: %s "
                                     "(%s, %s; possible causes: %s)"
                                     % (why, label, telemetry_values(_seen) or "no counters reported",
                                        TELEMETRY_CAUSES))
            # RB-34: actual_mm the smaller usable count (lo: progress, clearance, far ends), high_mm the larger
            # (hi: the eject bound U), both raw counts for evidence and the slot's reverse ratio (§3.4.1)
            counts = move_counts(_seen)
            observed = counts.lo if counts is not None else abs(travel)
            telemetry_entry.update(actual_mm=observed, high_mm=counts.hi if counts is not None else observed,
                                   decoder_mm=(abs(counts.decoder) if counts is not None and counts.decoder is not None
                                               else (None if counts is not None else observed)),
                                   motor_mm=counts.motor if counts is not None else None,
                                   decoder_usable=counts.decoder_usable if counts is not None else True)
            record["decoder_mm"], record["motor_mm"] = telemetry_entry["decoder_mm"], telemetry_entry["motor_mm"]
            if hasattr(self, "_note_reverse") and telemetry_entry["decoder_mm"] is not None:
                motor = telemetry_entry["motor_mm"]
                self._note_reverse(old, mm, telemetry_entry["decoder_mm"],
                                   motor if motor is not None else telemetry_entry["decoder_mm"])
            recipe["last_reverse_observation"] = telemetry_entry
            record["telemetry"] = telemetry_entry["telemetry"]
            # Live 2026-09-20: a 1094 mm clearance read a few mm over, a 3 mm band rejected it, nothing
            # was credited, and the retry re-ran the FULL clearance and pulled the filament out of the
            # ACE. Operator rule: an over-read is accepted and credited by the smaller count (RB-34: live
            # 2026-12-08 A4's encoder read 389 mm where its motor counted 298); only a shortfall of more
            # than 10 mm earns a further move (MotionProgress). The ACE's slot-empty flag, not a length
            # band, is what stops a runaway (see _source_slot_empty).
        return ""

    def _ace_reverse_fault(self, unit, old, op, sub, mm, motion, record):
        """U5 (track 1, I1): an ACE reverse that was issued and did not end in MOTION_DONE may still be
        running. Confirm its stop before anything else; nothing further moves on this unit until then.
        A confirmed stop still leaves the position unknown (no justified displacement bound until
        track 3), so the outcome is not retryable either way."""
        event = motion.event
        data = event.data if event is not None else {}
        kind = motion.evidence.kind
        if kind == "abort" or self._closed(op):
            # the abort owns its stops (I4: also one that already finished the operation); obey it
            classes = {C.OPERATOR_ABORT, C.POSSIBLY_EXECUTED}
        elif event is not None and data.get("failure_class") == FailureClass.NOT_SUBMITTED:
            classes = {C.NOT_SUBMITTED}                          # the unit refused it: nothing moved
        elif event is not None and data.get("failure_class") is None:
            classes = {C.DEVICE_ERROR}                           # the unit reported a motion error
        else:
            classes = {C.POSSIBLY_EXECUTED}                      # ack/bound/transport, or no answer
        if kind in ("disconnect", "session_changed"):
            classes |= {C.SESSION_OR_DEVICE_CHANGED, C.POSSIBLY_EXECUTED}
        stopped = C.OPERATOR_ABORT not in classes and self._confirmed_stop(unit, old.slot, sub + ":stop")
        if not stopped and C.OPERATOR_ABORT not in classes:
            classes.add(C.STOP_UNCONFIRMED)                  # the executor recorded the stop pending
        observation = motion.observation
        travel = getattr(observation, "travel_mm", None)
        detail = {"commanded_mm": mm, "stop_confirmed": bool(stopped),
                  "observed_mm": abs(travel) if isinstance(travel, (int, float)) and math.isfinite(travel) else None,
                  "position": "unknown" if classes - {C.NOT_SUBMITTED} else "unchanged"}
        record.update(detail, outcome="stopped" if stopped else "uncertain", failure_classes=sorted(classes))
        reason = "ACE reverse failed: %s; %s" % (
            motion.reason, "stop confirmed" if stopped else
            "aborted" if C.OPERATOR_ABORT in classes else
            "the unit did not confirm that it stopped; %s" % (
                retry_words(self)))
        return UnloadFailure(classes, reason, detail)

    def _auto_extruder_retract(self, old, op, sub, mm):
        record = self._unload_attempt(sub, "ext", mm)
        issued = {}
        def issue(s):
            issued["called"] = True
            r = self.printer.retract(old.head, mm, s)
            issued["ok"] = r.ok
            return r
        try:
            action = self._action("retract", old.head, op, issue, sub=sub)
        except Exception:
            if issued.get("called"):
                self.operation_manager.hold_extruder(op, sub, "automatic retract raised after submission")
            raise
        if not action.ok:
            if self._nothing_submitted(issued):
                self.unload_status["attempts"].remove(record)
            elif not self.operation_manager.submission_stopped(sub):
                self.operation_manager.hold_extruder(op, sub, "automatic retract lacks completed barrier")
            # Track 1 adds no retries: the target contract (track 5) decides when this is recoverable.
            return UnloadFailure({C.TARGET_ACTION_FAILED}, "extruder reverse failed: " + action.reason,
                                 {"before_motion": self._nothing_submitted(issued)})
        record["outcome"] = "done"
        return ""

    def _automatic_unload(self, recipe, op, retry=False, clearance_only=False):
        """`retry=True` (operator, 2026-09-20): the filament is already tip-shaped and back at the
        inlet after a stuck reverse -- no tip-shape macro, no extrusion; just the assisted retract again.

        Returns "" or an `UnloadFailure`; an untyped reason is an internal error (fail closed)."""
        old = recipe["source"]
        shaped = self.__dict__.setdefault("_tip_shaped", {})
        if not retry and not clearance_only:
            target = self._shaped_tip_target(old)
            if target is not None:
                # An earlier attempt on this head shaped this filament's tip and was then interrupted (a
                # dropped link, a pause). Shaping again starts by pushing the shaped tip back into the
                # hot end (owner on hardware, 2026-11-28: "it seems to have pushed the filament forward
                # into the head"). Pick up where it stopped: only the pull runs.
                recipe["reverse_target"] = target
                # RB-33 (B2): the shape's net pull, remembered with it, so `before` (the near origin) counts it
                remembered = shaped.get(old.head) or ()
                if "tip_net_mm" not in recipe:
                    if len(remembered) > 3 and remembered[3] is not None:
                        recipe["tip_net_mm"] = float(remembered[3])
                    else:
                        # the tip WAS shaped (its memory stands): the frozen profile's net (code review L2)
                        tip = recipe.get("tip")
                        net = tip.get("net_mm") if isinstance(tip, dict) else None
                        if isinstance(net, (int, float)) and not isinstance(net, bool):
                            recipe["tip_net_mm"] = float(net)
                retry = True
        why = self._automatic_unload_steps(recipe, op, retry, clearance_only)
        if not why:
            shaped.pop(old.head, None)
        if why and not isinstance(why, UnloadFailure):
            why = (UnloadFailure(why.classes, why, why.detail) if isinstance(why, TypedFailure)
                   else UnloadFailure({C.INTERNAL_ERROR}, why))
        if why and not isinstance(why, StoppedAtTip):
            # A stop taken at the tip is not a failure (UX-07 R4): no classes, no reason.
            self.unload_status["failure_classes"] = sorted(why.classes)
        return why

    def _shaped_tip_target(self, old):
        """The frozen reverse target of a tip already shaped on `old` and still there, else None (UX-07
        R3). Trusted only when this filament's record carries the extruder position the shape left and
        the head's E now is no further forward than TIP_MEMORY_FORWARD_MM: a forward push since (a prime
        line, a console G1 E, the screen's Extrude) undid the shape. Unreadable: shaped again (a few mm
        of filament, never a skipped tip). A memory found stale is dropped."""
        shaped = self.__dict__.setdefault("_tip_shaped", {})
        remembered = shaped.get(old.head)
        if remembered is None or remembered[0] != old:
            return None
        e_after = remembered[2] if len(remembered) > 2 else None
        now = self._extruder_position(old.head)
        if e_after is None or now is None or now > e_after + TIP_MEMORY_FORWARD_MM:
            shaped.pop(old.head, None)
            logging.info("openace: the shaped tip on %s is not trusted (extruder at %s, %s after the shape); "
                         "it is shaped again", old.head, "unknown" if now is None else "%.1f" % now,
                         "unknown" if e_after is None else "%.1f" % e_after)
            return None
        return remembered[1]

    def _automatic_unload_steps(self, recipe, op, retry, clearance_only):
        self._unload_in_progress = None
        old = recipe["source"]
        earlier = getattr(self, "unload_status", None) or {}
        carried = {}
        if (retry or clearance_only) and earlier.get("op") == op:
            # UNLOAD-01: a retry of the same operation keeps the running record; the per-try fields
            # below start fresh, so no try reports an edge or flag of an earlier one.
            carried = {k: earlier[k] for k in ("attempts", "tries", "totals") if k in earlier}
        self.unload_status = {"source": "%s:%d" % (old.unit, old.slot), "attempts": [], "op": op,
                              "path_clear_mm": recipe["path_clear_mm"], "mode": recipe["mode"], "state": "tip_shape",
                              # U12 (track 1): which phase runs. The tip macro's rollback-assist hook is
                              # mode-independent; `mode` selects only the clearing phase.
                              "phase": "clearing" if retry or clearance_only else "tip_shape",
                              "tip_rollback_assist_armed": False, "inlet_clear_edge_phase": None}
        self.unload_status.update(carried)
        why = self._auto_guard(recipe, op)
        if why:
            return why
        caps = self.printer.capabilities().heads[old.head]
        if clearance_only:
            # Retry of a stalled hub-clearance retract: the inlet is already clear; nothing else moves.
            present = self._presence(old.head, caps)
            if present is not False:
                return UnloadFailure({C.SENSOR_UNREADABLE if present is None else C.INSPECT},
                                     "inlet reads present again after the clearance stalled; assess the path manually "
                                     "(head sensor on %s %s; possible causes: filament retained at the head, or "
                                     "the head sensor)" % (old.head, "unreadable" if present is None else "reads present"))
            return self._clearance_retract(recipe, op)
        present = self._presence(old.head, caps)
        if present is not True:
            return UnloadFailure({C.SENSOR_UNREADABLE if present is None else C.INSPECT},
                                 "automatic unload requires inlet present before tip shaping; assess unknown path manually")
        # Operator (2026-09-20): the ACE's auto-advance must be OFF before the tip-shape macro and
        # before any reverse. Assist still pushing while the extruder pulls back loads the head's
        # intake fitting (it popped off the printer). Confirmed stop, whether or not an owner exists.
        if old.head in self.buffer_owners:
            if not self._stop_buffer(old.head):
                return UnloadFailure({C.STOP_UNCONFIRMED},
                                     "feed assist could not be confirmed off before unload; %s" % retry_words(self))
        elif not self._confirmed_stop(self.units[old.unit], old.slot, op + ":assist_off_before_unload", assist=True):
            return UnloadFailure({C.STOP_UNCONFIRMED},
                                 "feed assist could not be confirmed off before unload; %s" % retry_words(self))
        self.unload_status["assist_off_before_unload"] = True
        self._unload_in_progress = (old, op)   # the unload the tip shape's rollback assist belongs to
        ps = self.printer.snapshot()
        # Arm before the vendor macro; the edge may arrive during its own retraction.
        edge_stop = {"issued": False, "error": ""}
        def clear_edge(e):
            matches = (e.source == "printer" and e.session == ps.session and e.seq > ps.seq
                       and e.kind == EventKind.SENSOR_CHANGED and e.data.get("head") == old.head
                       and e.data.get("present") is False)
            owner = self.buffer_owners.get(old.head)
            if matches and self.unload_status.get("inlet_clear_edge_phase") is None:
                self.unload_status["inlet_clear_edge_phase"] = self.unload_status.get("phase")
            if matches and not recipe.get("clear_since"):
                # RB-33 rev 2c: from here on, ACE-counted reverse is credited to the far origin (x f)
                recipe["clear_since"] = True
                recipe["post_clear_lo"] = 0.0
            if matches and recipe["mode"] == "rollback_assist" and owner is not None and not edge_stop["issued"]:
                # Immediate safety STOP, no wait from the sensor callback. The action's barrier
                # and a separately correlated confirmed assist-off follow in the normal flow.
                edge_stop["issued"] = True
                owner.edge_stop_issued = True
                unit = self.units[old.unit]
                stop_op = op + ":rollback:edge-stop"
                # Watch for THIS stop's confirmation before sending it, so the assist-off that follows
                # waits for it rather than sending a second stop over an unacknowledged one (Codex).
                sess = unit.snapshot().session
                # Kept OFF the owner record: owners are published in printer status, which Klipper
                # JSON-encodes, and a Waiter there shut Klipper down mid-print (live 2026-09-27).
                self._edge_stops = getattr(self, "_edge_stops", {})
                ticket = self.motion_executor.begin_stop(
                    unit, old.slot, stop_op, timeout_s=(
                        self.config.stop_confirm_s + self.config.action_timeout_s))
                self._edge_stops[owner.owner_id] = ticket
                self._log_edge_stop(old, stop_op, ticket)
                if not ticket.accepted:
                    edge_stop["error"] = ("inlet-edge rollback stop raised"
                                          if ticket.failure_kind == "raised"
                                          else "inlet-edge rollback stop rejected")
                if edge_stop["error"]:
                    self._mark_stop_pending(old.unit, op, old.slot)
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
                # I8 (U10): the retried reverse keeps the first attempt's frozen temperature guard.
                target = recipe.get("reverse_target")
                if target is None:
                    return UnloadFailure({C.TARGET_ACTION_FAILED},
                                         "no frozen reverse temperature for the unload retry")
            else:
                # TIP-01: openACE's own tip shaping. `_unload_in_progress` and the operation's
                # printer:motion lease are held across the whole run (heating through restore).
                self._progress("step", ("tip_shape", None))
                try:
                    why = self.run_tip_shape(recipe, op)
                finally:
                    self._unload_in_progress = None
                    self.unload_status["phase"] = "clearing"
                if isinstance(why, StoppedAtTip):
                    # UX-07 R1: a held stop taken during the tip heat; nothing was shaped.
                    self.unload_status.update(state="stopped_before_tip", phase="tip_shape")
                    return why
                if why:
                    return why
                target = recipe["reverse_target"]
                remainder = recipe["recipe"]["remainders"].get(recipe["tip"]["profile"].name)
                if (not isinstance(remainder, (int, float)) or not math.isfinite(remainder)
                        or not 0 < remainder <= 200):
                    return UnloadFailure({C.TARGET_ACTION_FAILED},
                                         "tip shaping returned invalid/unqualified reverse recipe")
                # Floor conservatively: never command more than the frozen maximum recipe.
                bound = int(remainder)
                # Remembered until this filament is out of the head, so a later attempt does not
                # shape it a second time. In memory only: after a restart the tip is shaped again. The
                # extruder position the shape left is kept with it (UX-07 R3): a later forward push
                # invalidates it.
                self.__dict__.setdefault("_tip_shaped", {})[old.head] = (
                    old, target, self._extruder_position(old.head), self._tip_net(recipe))
                if getattr(self, "_tip_window", None) == op:
                    # UX-07: the checkpoint between the tip window and the pull-back window. One step,
                    # no yield: a stop requested before it is taken here, one after it is a pull-back stop.
                    holding = self._tip_hold(op)
                    self._tip_window = None
                    if holding:
                        if edge_stop["error"]:
                            # R2: the tip cleared the inlet and its edge stop was not accepted. That is a
                            # fault (an unresolved stop), reported as such before the stop is taken.
                            return UnloadFailure({C.STOP_UNCONFIRMED}, edge_stop["error"])
                        held = self._take_tip_stop(op)
                        self.unload_status["state"] = "tip_shaped"
                        return StoppedAtTip(held, True)
            self.unload_status.update(state="reverse", reverse_limit_mm=bound, target=target)
            self._progress("step", ("pull_back", "%s:%d" % (old.unit, old.slot)))
            if edge.result == "event" and self._presence(old.head, caps) is not False:
                return UnloadFailure({C.INSPECT}, "inlet changed back after its clear edge; assess the path manually "
                                     "(head sensor reading unstable on %s: clear edge, then %s; possible causes: "
                                     "the filament tip at the switch point, or the head sensor)"
                                     % (old.head, "unreadable" if self._presence(old.head, caps) is None
                                        else "present again"))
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
                        return UnloadFailure(
                            {C.RETAINED}, "%s inlet sensor still reads present after %d mm of observed paired "
                            "reverse (limit %d mm = 2x inlet-to-nip); sensor stuck or the filament tip sits deeper "
                            "than a normal load; inspect the head before any further motion (%s; possible causes: "
                            "filament retained at the head, or the head sensor)"
                            % (old.head, reversed_mm, clear_limit, self._unload_travel()))
                    why = self._auto_guard(recipe, op)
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
                return UnloadFailure({C.STOP_UNCONFIRMED}, edge_stop["error"])
            present = self._presence(old.head, caps)
            if present is not False:
                # Still present after the whole qualified envelope: the reverse made no progress at the
                # inlet (the operator's re-seat-and-retry case), or the sensor cannot be read. A sensor
                # that reads CLEAR is trusted whether or not this code saw the edge itself (operator,
                # 2026-10-04: trust the head sensor; live 2026-11-27: the tip-shaping macro alone took
                # the filament past the sensor and the unload then failed for want of a "fresh edge").
                # Present after the whole envelope: the re-seat-and-retry case first (NO_PROGRESS); once
                # the retries are spent it is filament the slot does not pull back (RB-28 P2).
                cls = (C.NO_PROGRESS if present is True else
                       C.SENSOR_UNREADABLE if present is None else C.INSPECT)
                return UnloadFailure({cls}, "inlet did not provide a fresh clear edge within reverse envelope "
                                     "(%d mm; head sensor on %s %s after %s); possible causes: %s"
                                     % (bound, old.head, "reads present" if present is True else
                                        "unreadable" if present is None else "reads clear with no clear edge seen",
                                        self._unload_travel(),
                                        "filament retained at the head, or the head sensor" if present is not False
                                        else "a missed sensor edge, or the head sensor"),
                                     {"retained": present is True, "verdict": self._last_try_verdict()})
            # A rollback assist armed for the tip-shape pulls must not outlive the reverse.
            if old.head in self.buffer_owners and not self._stop_buffer(old.head):
                return UnloadFailure({C.STOP_UNCONFIRMED},
                                     "rollback assist stop unconfirmed after the reverse; recovery required")
            if recipe.get("defer_clearance"):
                # RB-25 S2: the incoming filament is staged at the hub before this one is withdrawn.
                self.unload_status["state"] = "inlet_clear"
                return ""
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
        if slot.present is False:
            return ("unload source %s:%d reports no filament: the filament has left the ACE; reload the "
                    "spool, then try again" % (old.unit, old.slot))
        return ""

    def _unload_source_admission(self, recipe, op, unit, snap):
        """The unload source's live admission: same connected session and device identity as the
        recipe froze, no unresolved stop recorded for the unit, and no driver obligation on ANY slot of
        the unit except a stop this operation itself has in flight (I2, R2). The driver's raw set also
        lists this operation's own unconfirmed stops, such as the inlet-edge rollback stop whose
        confirmation the normal flow collects later; only those, correlated by the executor's ticket
        and the driver's own `confirming` verdict, are excused. A new, unowned or other-operation
        obligation is promoted to recovery work and refused before any ACE or printer motion."""
        if (not snap.connected or snap.session != recipe["session"]
                or self._unit_identity(unit) != recipe["unit_identity"]):
            return UnloadFailure({C.SESSION_OR_DEVICE_CHANGED},
                                 "unload source disconnected or changed session/identity")
        old = recipe["source"]
        if self.stop_pending.get(old.unit):
            return UnloadFailure({C.STOP_UNCONFIRMED}, "unload source has an unresolved stop")
        foreign = sorted(set(unit.stop_obligations()) - self.motion_executor.owned_stop_slots(unit, op))
        if foreign:
            self._mark_stop_pending(old.unit, slot=foreign[0])
            return UnloadFailure({C.STOP_UNCONFIRMED},
                                 "unit %s has a stop on slots %s that is not confirmed; nothing further "
                                 "moves; %s" % (old.unit, foreign, retry_words(self)))
        return ""

    @staticmethod
    def _source_slot_unreadable(snap, old):
        """I5: the ACE's slot flag reads None (unknown). That is not "not empty": it stops the reverse."""
        try:
            return snap.slots[old.slot].present is None
        except (IndexError, TypeError, AttributeError):
            return True

    def _reread_source_slot(self, unit, op, old):
        """I5: the slot flag is unreadable between reverse commands, where every ACE move has already
        had its confirmed stop and the extruder its barrier. Issue nothing; read once more after a
        bounded settle (<= 1 s, waiting on the reactor). Returns (failure or "", fresh snapshot)."""
        settle_s = UNREADABLE_SETTLE_S
        self._settle(self._arm(lambda _e: False, settle_s, op + ":slot_reread"))
        why = self._closed(op) or (
            UnloadFailure({C.OPERATOR_ABORT}, "aborted: " + self._aborting(op)) if self._aborting(op) else "")
        snap = unit.snapshot()
        unreadable = self._source_slot_unreadable(snap, old)
        self.unload_status["slot_reread"] = {
            "source": "%s:%d" % (old.unit, old.slot), "settle_s": settle_s,
            "result": "unreadable" if unreadable else "present" if snap.slots[old.slot].present else "empty"}
        if why:
            return why, snap
        if unreadable:
            return UnloadFailure(
                {C.SENSOR_UNREADABLE},
                "unload source %s:%d filament flag is unreadable (re-read after %.1f s); nothing further "
                "moves: check the unit, then %s (after %s; possible causes: %s)"
                % (old.unit, old.slot, settle_s, retry_words(self), self._unload_travel(),
                   SLOT_UNREADABLE_CAUSES)), snap
        return "", snap

    def _clearance_retract(self, recipe, op):
        """The hub clearance as ONE command (shortfall carry-over inside the retract). On a retry the
        command is what is still missing from the saved clearance (operator, 2026-09-20: a stall in this
        phase retries here, from where the filament is; nothing is fed back to the head)."""
        old = recipe["source"]
        self.unload_status["state"] = "clearance"
        self._progress("step", ("pull_back", "%s:%d" % (old.unit, old.slot)))
        clearance_timeout = (self.config.adaptive_timeout_s if recipe.get("adaptive")
                             else self.config.retract_timeout_s)
        deadline = self.clock.now() + clearance_timeout
        if recipe.get("adaptive") and getattr(self, "_selection_adaptive_deadline", None) is not None:
            deadline = min(deadline, self._selection_adaptive_deadline)
        done = float(recipe.get("clearance_observed_mm", 0.0) or 0.0)
        if recipe.get("to_rest") and "reverse_before_mm" not in recipe:
            # RB-25 (spec section 3): a withdrawal home counts what the tip shaping and the reverse to
            # the inlet clear already took back; it still always withdraws something.
            before = self._reverse_before_clearance(recipe)
            recipe["reverse_before_mm"] = before
            head = (recipe.get("rb25") or {}).get("head_mm")
            if head:
                # From where it actually starts (the capture fed it past the sensor) back to rest, as
                # a command (`_to_rest_mm` commands the share that ends short of rest; RB-34 §2.5).
                recipe["path_clear_mm"] = self._to_rest_mm(self._withdrawal_origin(old, head, recipe))
            else:
                recipe["path_clear_mm"] = max(1, int(math.ceil(recipe["path_clear_mm"] - before)))
        cap = self._rb25c_cap(recipe)[0] if hasattr(self, "_rb25c_cap") else None
        if cap is not None and recipe["path_clear_mm"] > cap:
            # RB-25C §3.4: never behind where the slot's current load started.
            recipe["path_clear_mm"] = max(1, int(math.floor(cap)))
        remaining = int(math.ceil(max(0.0, recipe["path_clear_mm"] - done)))
        if remaining <= 0:
            remaining = 0
        maximum = int(self.units[old.unit].capabilities().max_feed_mm or 0) or max(remaining, 1)
        step = max(50, maximum)
        if recipe.get("stepped"):
            # RB-25: a long withdrawal goes in measured steps (never one 1500 mm command), the slot flag
            # and the inlet read between them.
            step = min(step, int(getattr(self.config, "withdraw_step_mm", 300) or 300))
        # RB-34 rev 3d (§6.3, B1): the withdrawal runs by the smaller count to its target AND stops when the larger
        # count's sum reaches U; each command is sized so the larger count cannot pass U (the slot's highest
        # reverse ratio, as the pair sizes its commands). A U stop completes the withdrawal (S2): unproven, no
        # clearance retry, no pause.
        target = float(recipe["path_clear_mm"])
        bounded = cap is not None and recipe.get("adaptive") and hasattr(self, "_r_max")
        i, idle = 0, 0
        while remaining:
            prev = float(recipe.get("clearance_observed_mm", 0.0) or 0.0)
            mm = min(step, remaining)
            if bounded:
                from .pair_bounds import reverse_command_mm
                room = float(cap) - float(recipe.get("rb25c_w_max") or 0.0)
                sized = reverse_command_mm(room, self._r_max(old), main=False)
                if not sized:
                    recipe["rb25c_bound_hit"] = True
                    logging.info("openace: %s: withdrawal stopped at its bound U %.0f mm by the larger count (%.0f "
                                 "by the smaller); not proven clear of the hub", self._label(old), float(cap),
                                 float(recipe.get("clearance_observed_mm", 0.0) or 0.0))
                    break
                mm = min(mm, int(sized))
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
            i += 1
            done = float(recipe.get("clearance_observed_mm", 0.0) or 0.0)
            if recipe.get("adaptive"):
                # owner rule: a short move is progress; two steps in a row that credit nothing are no progress
                idle = idle + 1 if done <= prev else 0
                if idle >= 2:
                    return UnloadFailure({C.NO_PROGRESS}, "%s did not move back: two withdrawal steps in a row "
                                         "credited nothing (%.0f of %.0f mm by the smaller count)"
                                         % (self._label(old), done, target))
            if not recipe.get("adaptive"):
                remaining = max(0, remaining - mm)      # commanded recipe (no measured travel)
            else:
                left = target - done
                # a short move is progress: the next command asks for what is left (MotionProgress's 10 mm rule)
                remaining = int(math.ceil(left)) if left > 10.0 else 0
        if self.clock.now() > deadline:
            return UnloadFailure({C.BUDGET_EXHAUSTED}, "clearance deadline exhausted during final verification")
        self.unload_status["state"] = "recipe_complete"
        self.unload_status["evidence"] = ("fresh inlet clear plus correlated reverse telemetry; hub clearance not established"
                                           if recipe.get("adaptive") else
                                           "fresh inlet clear plus qualified commanded recipe; slot arrival not established")
        return ""

    def _extruder_position(self, head):
        """The extruder's live position (mm), when the printer target reports one; else None. For
        log lines only (TIP-02 §6 step 1)."""
        read = getattr(self.printer, "extruder_position", None)
        if read is None:
            return None
        try:
            value = read(head)
        except Exception:
            return None
        return float(value) if isinstance(value, (int, float)) and math.isfinite(value) else None

    def _log_edge_stop(self, old, stop_op, ticket):
        """TIP-02 §6 step 1: the inlet-edge stop is sent from the sensor callback; say so, with the
        unload phase and how far the extruder has moved since the tip shape began. Never raises."""
        try:
            start = getattr(self, "_tip_e_start", None)
            now = self._extruder_position(old.head)
            travel = ("%.1f mm" % (now - start) if start is not None and now is not None
                      else "unknown")
            logging.info("openace: inlet-edge stop %s on %s (%s:%d) for %s, phase %s, extruder travel "
                         "since tip shaping began %s%s", stop_op, self._slot_text(old.unit, old.slot),
                         old.unit, old.slot, old.head, self.unload_status.get("phase"), travel,
                         "" if ticket.accepted else " (not accepted: %s)" % ticket.reason)
        except Exception:
            logging.exception("openace: logging the inlet-edge stop failed")

    def rollback_assist_on(self):
        """Called by openACE's own tip shaping (TIP-01) after the barrier before its first pull: the ACE
        switches to assisted unload so it pays filament out while the extruder pulls, instead of the
        pull loading the head's intake fitting (operator, 2026-09-20). A non-empty reason means the
        pull is never sent. Outside an openACE unload it does nothing and says so."""
        pending = getattr(self, "_unload_in_progress", None)
        if not pending:
            return "no openACE unload in progress; rollback assist not armed"
        old, op = pending
        if old.is_direct:
            # RB-28 P4: hand-fed filament has no ACE behind it; the tip shape pulls it alone.
            return ""
        unit = self.units[old.unit]
        if not unit.capabilities().assist.rollback and not holds_filament_when_idle(unit):
            # A unit with no rollback assist that lets go when idle (ACE 1): the extruder pushes the
            # filament back through it unaided, which is how every other ACE 1 driver shapes a tip.
            # Refusing here failed every ACE 1 unload (review 2026-11-28; owner: make the hook inert).
            self.unload_status["tip_rollback_assist_armed"] = False
            return ""
        why = self._arm_tip_assist(old, op)
        if why:
            return why
        owner = self.buffer_owners.get(old.head)
        if owner is not None and owner.state == ASSIST_DROPPED:
            # TIP-02 review M3: the unit ended it after ASSIST_READY and before the first pull, with
            # the extruder still. Clear it now and arm again, rather than pulling the run unassisted.
            why = self._clear_dropped_assist(owner, op)
            if why:
                return why
            why = self._arm_tip_assist(old, op)
            if why:
                return why
            again = self.buffer_owners.get(old.head)
            if again is not None and again.state == ASSIST_DROPPED:
                return self._drop_failed(again, "openACE cleared it and armed it again; it stopped again at "
                                                "once.")
        self.unload_status["rollback_assist_from_macro"] = True
        self.unload_status["tip_rollback_assist_armed"] = True
        return ""

    def _arm_tip_assist(self, old, op):
        why = self._start_buffer(old, op, direction="rollback", tip_shaping=True)
        if not why:
            return ""
        owner = self.buffer_owners.get(old.head)
        if owner is not None and owner.warning:
            return owner.warning
        return "rollback assist could not be armed: %s" % why

    def rollback_assist_off(self):
        """Called by openACE's own tip shaping after its last segment, on every exit (TIP-01).

        Live 2026-09-26: the assist armed for the pulls stayed on through the macro's cooling pause and
        wipe. The ACE 2 raises `assist_error` about 1 s after the extruder stops pulling while an assist
        runs (ace2-pro-firmware-research docs/08), and on h2 -- a straight tube with no hub slack -- it
        did, and the back-pressure tripped the side module's tangle switch. So the assist spans the
        pulls only; the reverse that follows arms its own. Inert unless this unload armed it."""
        pending = getattr(self, "_unload_in_progress", None)
        if not pending or not self.unload_status.get("rollback_assist_from_macro"):
            return ""
        old, op = pending
        owner = self.buffer_owners.get(old.head)
        if owner is None:
            return ""
        if owner.state == ASSIST_DROPPED:
            return self._clear_dropped_assist(owner, op)
        if owner.state == ASSIST_UNCERTAIN and owner.warning:
            # TIP-02 §3.2: the unit ended it and it could not be cleared; a stop sent into the slot's
            # error never confirms. Recovery (Resume) clears the slot, then confirms the stop.
            return owner.warning
        if owner.edge_stop_issued:
            # The inlet cleared during the pulls and its callback has already sent a stop. A second one
            # now would replace that stop's record before it is acknowledged (Codex, 2026-09-26); the
            # normal flow confirms the first, as it did before this hook existed.
            return ""
        if not self._stop_buffer(old.head):
            if self.buffer_owners.get(old.head) is owner and owner.state == ASSIST_DROPPED:
                return self._clear_dropped_assist(owner, op)     # §3.3: the error landed while stopping
            return owner.warning or ("rollback assist did not confirm off after the tip-shape pulls; the "
                                     "unload will stop")
        self.unload_status["rollback_assist_off_from_macro"] = True
        return ""

    def _clear_dropped_assist(self, owner, op):
        """TIP-02 §3.1: the tip-shaping thread's half. Runs after the run's barrier, the extruder
        still: re-check the preconditions, one 1 mm clear (`recover_error`), then a fresh confirmed stop
        on the now-ready slot. "" when the owner is resolved; else the warning, the owner faulted.
        While it runs no other path stops or settles this owner (review M2)."""
        owner.clearing = True
        try:
            return self._clear_dropped_assist_once(owner, op)
        finally:
            owner.clearing = False

    def _clear_dropped_assist_once(self, owner, op):
        unit = self.units[owner.unit]
        word = (owner.dropped or {}).get("word", DROP_WORD)
        if self._aborting(op) or self._closed(op):
            return self._drop_failed(owner, "openACE did not try to clear it: the filament change was stopped.")
        if self.operation_manager.motion_holds(op) or getattr(self, "_tip_failure", None):
            # Review M1: the tip shape is failing, or a move ended with no barrier proof; the extruder
            # may still move, so no unwind. Recovery clears the slot on Resume.
            return self._drop_failed(owner, "openACE did not try to clear it: the tip shaping had already "
                                            "failed.")
        if owner.clear_tried:
            return self._drop_failed(owner, "openACE already tried to clear it once.")
        why = self._drop_refusal(owner, word)
        if why:
            return self._drop_failed(owner, "openACE did not try to clear it: %s." % why)
        owner.clear_tried = True
        motion = self._clear_slot(unit, owner, owner.owner_id + ":clear")
        if not motion.ok and not motion.issued:
            # Refused before anything was sent: the disarm's stop is not acknowledged yet (§3.3).
            # Once more, after the unit's request timeout.
            logging.info("openace: the clear of %s was refused (%s); trying once more",
                         self._slot_text(owner.unit, owner.slot), motion.reason)
            self._settle(self._arm(lambda _e: False, self.config.assist_clear_retry_s, op + ":clear_wait"))
            if self._aborting(op) or self._closed(op):
                return self._drop_failed(owner, "openACE did not try to clear it: the filament change "
                                                "was stopped.")
            motion = self._clear_slot(unit, owner, owner.owner_id + ":clear:retry")
        if not motion.ok:
            logging.warning("openace: the clear of %s failed: %s", self._slot_text(owner.unit, owner.slot),
                            motion.reason)
            return self._drop_failed(owner, "openACE tried to clear it; the clearing move did not finish.")
        if not self._confirmed_stop(unit, owner.slot, self._op("buffer-off"), assist=False):
            return self._drop_failed(owner, "openACE tried to clear it; its stop after the clear was not "
                                            "confirmed.")
        if owner.state != ASSIST_DROPPED or self.buffer_owners.get(owner.head) is not owner:
            # Settled elsewhere while the clear ran (a shutdown faults every owner): theirs to report.
            return owner.warning or owner.reason or "the rollback assist was settled during its clear"
        try:
            owed = owner.slot in unit.stop_obligations()
        except Exception:
            owed = True
        if owed:
            # Review L1: never report it cleared while the unit still owes a stop on the slot.
            return self._drop_failed(owner, "openACE cleared it, but the unit still owes a stop on the "
                                            "slot.")
        if self.buffer_owners.get(owner.head) is owner:
            self._drop_buffer_owner(owner.head)
        self.operation_manager.resolve(owner.owner_id)
        self._resolve_disarm_stops(unit, owner)
        self.unload_status["tip_assist_cleared"] = True
        self.unload_status["rollback_assist_off_from_macro"] = True
        logging.info("openace: %s (%s:%d) stopped helping during tip shaping; openACE cleared it and "
                     "confirmed it stopped; evidence %s", self._slot_text(owner.unit, owner.slot),
                     owner.unit, owner.slot, owner.dropped)
        # §6 step 2, lead default (2026-12-05): a §3-only build never clears silently.
        console = getattr(self.config, "console", None)
        if console is not None:
            try:
                console("openACE warning: %s:%d stopped helping during tip shaping; openACE cleared it"
                        % (owner.unit, owner.slot))
            except Exception:
                logging.exception("openace: the clear notice could not be shown")
        return ""

    def _resolve_disarm_stops(self, unit, owner):
        """§3.3: the disarm's unconfirmed stop (and its retry) stayed an obligation until a fresh stop
        confirmed after the clear. That has happened; release exactly those, and only once the driver
        no longer reports a stop owed on this slot (checked by the caller)."""
        token = owner.stop_token
        if not token:
            return
        for op_id in self.operation_manager.operations_pending_unit(owner.unit):
            if op_id == token or op_id.startswith(token + ":"):
                if self.operation_manager.resolve_unit_stop(op_id, owner.unit):
                    self.operation_manager.resolve(op_id)

    def _clear_slot(self, unit, owner, sub):
        return self._motion(unit, owner.slot, sub, lambda s: unit.recover_error(owner.slot, s),
                            self.config.stop_confirm_s + 10)

    def _drop_failed(self, owner, outcome):
        """§3.2: the existing fault path, with the rollback warning (never the CRITICAL alert)."""
        owner.warning = self._drop_warning(owner, outcome)
        logging.warning("openace: %s (%s:%d): %s", self._slot_text(owner.unit, owner.slot), owner.unit,
                        owner.slot, owner.warning)
        self._buffer_fault(owner, owner.warning)
        return owner.warning

    def _auto_assisted_reverse(self, recipe, op, target, bound, caps):
        """Assist only spans monotonic reverse moves, never mixed vendor tip shaping.

        UNLOAD-01: every try is measured. The order is fixed: assist on, the rollback counter window
        opened and its baseline accepted, the extruder reverse, the assist stopped (confirmed), and
        only then the window finished, so its reading includes the end of the stop."""
        old = recipe["source"]
        if self._presence(old.head, caps) is False:
            return ""  # tip macro supplied the fresh edge; do not arm a free strand
        why = self._auto_guard(recipe, op)
        if why:
            return why
        why = self._start_buffer(old, op, direction="rollback")
        if why:
            return UnloadFailure({C.DEVICE_ERROR}, why)
        error = ""
        window = {"window": None}
        sensor_before = edge_before = slot_before = None
        commanded = completed = 0
        clean_exit = False
        # With the ACE pulling in step, the extruder simply reverses until the inlet clears; the
        # inlet-edge callback stops the assist the moment it does, so a move is at most
        # assisted_reverse_step_mm (one inlet-to-nip) beyond the edge -- not 5 mm pairs.
        step = max(recipe["step"], min(int(self.config.assisted_reverse_step_mm), bound))
        try:
            sensor_before = self._presence(old.head, caps)
            edge_before = self.unload_status.get("inlet_clear_edge_phase")
            slot_before = self._slot_words(old)
            self._open_rollback_window(old, op, window)
            for i, mm in enumerate(self.capture_steps(bound, step)):
                why = self._auto_guard(recipe, op)
                if why:
                    error = why
                    break
                if self._presence(old.head, caps) is False:
                    break
                why = self._auto_guard(recipe, op)
                if why:
                    error = why
                    break
                # The barrier in the second guard yields: the inlet may clear during it and
                # the callback may already have stopped assist. Do not retract against idle ACE.
                if self._presence(old.head, caps) is False:
                    break
                commanded += mm
                why = self._auto_extruder_retract(old, op, op + ":rollback:%d:ext" % i, mm)
                if why:
                    error = why
                    break
                completed += mm
            clean_exit = not error
        finally:
            # Every retract action has completed its barrier (or retains printer:motion).
            # An uncertain assist stop always prevents subsequent bounded mode-1 commands.
            # The evidence steps never mask what ended the reverse: each is contained and logged.
            try:
                if not self._stop_buffer(old.head):
                    error = UnloadFailure({C.STOP_UNCONFIRMED}, "rollback assist stop unconfirmed; recovery required")
                    clean_exit = False
            finally:
                result = None
                try:
                    result = self._finish_rollback_window(window, finish=clean_exit)
                except Exception:
                    logging.exception("openace: finishing the unload try's counter window failed")
                    self._cancel_rollback_window(window, "finishing raised")
                try:
                    self._record_try(old, caps, result, commanded, completed, sensor_before, edge_before,
                                     slot_before, recipe=recipe)
                except Exception:
                    logging.exception("openace: recording the unload try failed")
        return error

    def _slot_words(self, old):
        """The source slot's own words (UNLOAD-01 evidence, for the log)."""
        try:
            slot = self.units[old.unit].snapshot().slots[old.slot]
        except (IndexError, KeyError, TypeError, AttributeError):
            return None
        return {"present": slot.present, "motion": slot.motion, "motion_word": slot.motion_word,
                "filament_word": slot.filament_word}

    def _open_rollback_window(self, old, op, context):
        """Open the rollback-direction assist counter window on this try's assist and wait for its
        baseline. `context` is the caller's: the window is recorded in it the moment it is opened, so
        the caller's `finally` cancels it whatever happens next. `window` ends None when no usable
        reading can come of it, with `reason` saying why."""
        unit = self.units[old.unit]
        snap = unit.snapshot()
        context.update({"unit": unit, "unit_id": old.unit, "slot": old.slot, "window": None, "reason": "",
                        "session": snap.session, "device": self._unit_identity(unit), "assist_op_id": None})
        caps = unit.capabilities().counter_sampling
        owner = self.buffer_owners.get(old.head)
        if not caps.assist_bursts:
            context["reason"] = "the unit has no assist counter sampling"
            return context
        if owner is None or owner.direction != "rollback" or owner.state != ASSIST_ENABLED:
            context["reason"] = "the rollback assist is not running"
            return context
        tries = len(self.unload_status.get("tries") or [])
        window = "%s:unload-reverse:%d" % (op, tries + 1)
        context["assist_op_id"] = owner.owner_id + ":start"
        answered = []
        def ready(ok, reason):
            context["ready"] = bool(ok)
            context["reason"] = str(reason or "")
            answered.append(True)
        try:
            reply = unit.begin_assist_window(old.slot, context["assist_op_id"], window, "rollback",
                                             caps.min_interval_s, ready)
        except Exception as exc:
            # No halting errors: a failed measurement leaves this try unmeasured ("unknown"); the
            # reverse itself still runs.
            logging.exception("openace: opening the unload try's counter window raised")
            context["reason"] = "sampling start raised: %s" % exc
            return context
        if not reply.ok:
            context["reason"] = "sampling start refused: " + (reply.reason or "unknown reason")
            return context
        context["window"] = window
        deadline = self.clock.now() + min(5.0, self.config.action_timeout_s)
        while not answered and self.clock.now() < deadline:
            self.config.pump()
        if not answered or not context.get("ready"):
            self._cancel_rollback_window(context, context["reason"] or "baseline was not accepted")
            context["reason"] = context["reason"] or "baseline was not accepted in time"
        return context

    @staticmethod
    def _cancel_rollback_window(context, reason):
        window, context["window"] = context.get("window"), None
        if window is None:
            return
        try:
            context["unit"].cancel_assist_window(window, reason)
        except Exception:
            logging.exception("openace: cancelling the unload try's counter window failed")

    def _finish_rollback_window(self, context, finish=True):
        """Finish (after the confirmed stop) or cancel the try's window. Returns the correlated,
        clean `BurstWindowResult`, or None with `context["reason"]` saying why there is no reading."""
        window = context.get("window")
        if window is None:
            return None
        unit = context["unit"]
        if not finish:
            self._cancel_rollback_window(context, "the reverse ended early")
            context["reason"] = "the reverse ended early"
            return None
        caps = unit.capabilities().counter_sampling
        completed = []
        reply = unit.finish_assist_window(window, min(.5, caps.max_interval_s), 0.0, completed.append)
        if not reply.ok:
            self._cancel_rollback_window(context, reply.reason or "the window could not close")
            context["reason"] = reply.reason or "the window could not close"
            return None
        context["window"] = None                  # the unit closes it from here
        deadline = self.clock.now() + min(5.0, self.config.action_timeout_s)
        while not completed and self.clock.now() < deadline:
            self.config.pump()
        if not completed:
            context["window"] = window
            self._cancel_rollback_window(context, "the window did not settle")
            context["reason"] = "the window did not settle"
            return None
        result = completed[0]
        snap = unit.snapshot()
        self._log_try_samples(result)
        # Correlated as load verification correlates its window (select.py `_finish_load_verification`).
        if (result.window_id != window or result.unit != context["unit_id"] or result.slot != context["slot"]
                or result.session != context["session"] or result.device != context["device"]
                or result.assist_op_id != context["assist_op_id"] or result.direction != "rollback"
                or not snap.connected or snap.session != context["session"]):
            context["reason"] = "the reading does not belong to this try's window, unit or session"
            return None
        if result.reason:
            context["reason"] = result.reason
            return None
        context["result"] = result
        return result

    @staticmethod
    def _log_try_samples(result):
        """Raw samples to the log only (status keeps the lean set), capped at 64 as load verification
        caps them."""
        try:
            raw = result.status()
            samples = raw.get("samples", [])
            raw["samples"] = samples[:64]
            raw["samples_omitted"] = max(0, len(samples) - 64)
            logging.info("openace: unload try samples %s",
                         json.dumps(raw, sort_keys=True, separators=(",", ":"), default=str))
        except Exception:
            logging.exception("openace: logging the unload try's samples failed")

    def _record_try(self, old, caps, result, commanded, completed, sensor_before, edge_before, slot_before,
                    recipe=None):
        """One try's evidence and verdict (UNLOAD-01 §2.2), the running totals, and a log line. RB-33 rev 2c: a try
        that ran wholly after the inlet clear credits its ACE reverse (the smaller of its clean window's encoder
        and motor lower bounds) to the far origin; one that started with the sensor present restarts the sum."""
        status = self.unload_status
        sensor_after = self._presence(old.head, caps)
        if recipe is not None:
            if sensor_before is True:
                recipe["clear_since"] = False
                recipe["post_clear_lo"] = 0.0
                if sensor_after is False:
                    recipe["clear_since"] = True      # it cleared during this try: credit from the next one
            elif sensor_before is False and recipe.get("clear_since"):
                clean_window = result is not None and not getattr(result, "gaps", 0)
                lows = [getattr(result, "decoder_lower_bound_mm", None), getattr(result, "length_lower_bound_mm", None)] \
                    if clean_window else []
                lows = [float(v) for v in lows if isinstance(v, (int, float)) and not isinstance(v, bool)
                        and math.isfinite(v) and v >= 0]
                if clean_window and len(lows) == 2:
                    recipe["post_clear_lo"] = float(recipe.get("post_clear_lo") or 0.0) + min(lows)
        edge = edge_before is None and status.get("inlet_clear_edge_phase") is not None
        # A change counts only between two readings that say something: present -> unreadable is not one.
        readable = sensor_before in (True, False) and sensor_after in (True, False)
        changed = (edge and sensor_after is not None) or (readable and sensor_after != sensor_before)
        clean = result is not None and not result.gaps     # its baseline was accepted at open
        encoder = float(result.decoder_lower_bound_mm) if clean else None
        if changed or (encoder is not None and encoder >= UNLOAD_PROGRESS_MM):
            verdict = "moved"
        elif clean and sensor_before is True and sensor_after is True:
            verdict = "none"
        else:
            verdict = "unknown"
        tries = status.setdefault("tries", [])
        row = {"try": len(tries) + 1, "verdict": verdict, "ext_mm": completed,
               "ace_encoder_mm": encoder,
               "sensor": {True: "present", False: "clear", None: "unreadable"}[sensor_after]}
        tries.append(row)
        del tries[:-20]
        totals = status.setdefault("totals", {"tries": 0, "ext_commanded_mm": 0, "ext_completed_mm": 0,
                                              "ace_encoder_mm": 0.0, "unmeasured_tries": 0})
        totals["tries"] += 1
        totals["ext_commanded_mm"] += commanded
        totals["ext_completed_mm"] += completed
        if encoder is None:
            totals["unmeasured_tries"] += 1
        else:
            totals["ace_encoder_mm"] = round(totals["ace_encoder_mm"] + encoder, 1)
            totals["ace_encoder_max_mm"] = round(max(float(totals.get("ace_encoder_max_mm") or 0.0), encoder), 1)
        logging.info("openace: unload try %d of %s on %s: %s; extruder %g mm commanded, %g mm completed; "
                     "encoder %s, motor %s, sampler %s; head sensor %r -> %r%s; slot %s -> %s",
                     row["try"], self._slot_text(old.unit, old.slot), old.head, verdict, commanded, completed,
                     "%.1f mm" % encoder if encoder is not None else "no reading",
                     "%.1f mm" % result.length_lower_bound_mm if result is not None else "-",
                     "%s, %d gaps, %d samples%s" % (result.verdict, result.gaps, len(result.samples),
                                                    ", " + result.reason if result.reason else "")
                     if result is not None else "none",
                     sensor_before, sensor_after, ", clear edge seen" if edge else "",
                     slot_before, self._slot_words(old))
        return row

    def _last_try_verdict(self):
        tries = (getattr(self, "unload_status", None) or {}).get("tries") or []
        return tries[-1]["verdict"] if tries else None

    def _unload_stalled(self):
        """Owner OD2: the last UNLOAD_STALL_TRIES tries of this operation all moved nothing."""
        tries = (getattr(self, "unload_status", None) or {}).get("tries") or []
        tail = tries[-UNLOAD_STALL_TRIES:]
        return len(tail) == UNLOAD_STALL_TRIES and all(t["verdict"] == "none" for t in tail)

    def _adaptive_retract_source(self, recipe, op, sub, mm, deadline=None):
        """One bounded, observed source withdrawal. Observation is not evidence of an empty hub."""
        if not recipe.get("adaptive"):
            return UnloadFailure({C.INTERNAL_ERROR}, "adaptive retract requires an adaptive unload recipe")
        maximum = int(self.units[recipe["source"].unit].capabilities().max_feed_mm or 0) or 50
        if not self._whole(mm) or not 1 <= mm <= max(50, maximum):
            return UnloadFailure({C.INTERNAL_ERROR},
                                 "adaptive source retract must be whole millimetres in 1..%d" % max(50, maximum))
        why = self._auto_guard(recipe, op, require_clear=True)
        if why:
            return why
        old = recipe["source"]
        unit = self.units[old.unit]
        if not measures_travel(unit):
            return UnloadFailure({C.INTERNAL_ERROR}, "adaptive source reverse requires attributable per-move telemetry")
        why = self._auto_ace_retract(recipe, op, sub, mm, deadline)
        record = recipe.get("last_reverse_observation")
        if record and record["id"] == sub and record.get("actual_mm") is not None:
            # Credit what was observed even when the step then failed: a retry must continue from
            # where the filament IS, never repeat the whole clearance (live 2026-09-20).
            # RB-34: hub clearance by the smaller count (lo); the larger (hi) separately, for near ends and U
            recipe["clearance_observed_mm"] = recipe.get("clearance_observed_mm", 0.0) + record["actual_mm"]
            high = record.get("high_mm")
            high = max(float(record["actual_mm"]), float(high)) if high is not None else float(record["actual_mm"])
            recipe["clearance_high_mm"] = float(recipe.get("clearance_high_mm") or 0.0) + high
            # RB-25C rev 10 (§3.4.3): the withdrawal by the larger reverse count, which only the bound U reads
            # (RB-34 H1: the aggregate's own larger-count sum, never the decoder sum)
            recipe["rb25c_w_max"] = float(recipe.get("rb25c_w_max") or 0.0) + high
            self.unload_status["clearance_observed_mm"] = recipe["clearance_observed_mm"]
            self.unload_status.setdefault("clearance_observations", []).append(record)
        if why:
            return why
        why = self._auto_guard(recipe, op, require_clear=True)
        if why:
            return why
        if not record or record["id"] != sub:
            return UnloadFailure({C.INTERNAL_ERROR}, "adaptive reverse observation is missing for this submission")
        return ""
