"""Read-only, per-move ACE2 observations; never motion or hub-clearance evidence."""
import copy
import logging
import math

from ..transport.session import ERR_TIMEOUT
from ..interfaces.types import AssistUse, EventKind, Observation, OBS_MEASURED, OBS_REJECTED, OBS_UNMEASURED
from .counts import combine_counts, torn_limit

QUANTUM_MM = 1.2342
STEPS_PER_MM = 12.34855
CAPTURE_S = .5


class TelemetryMixin:
    def _init_telemetry(self):
        self._telemetry = {}
        self._captures = {}
        self._telemetry_last = {}
        self._telemetry_generation = 0

    def telemetry_report(self, slot):
        record = self._telemetry.get(slot)
        if record is None:
            return {"classification": "indeterminate", "valid": False,
                    "reason": "no captured move" if self.profile.measures_travel else "unsupported"}
        out = copy.deepcopy(record)
        out["last_completed"] = copy.deepcopy(self._telemetry_last.get(slot))
        return out

    def _telemetry_start(self, slot, move, length, handle):
        if not self.profile.measures_travel:
            return
        previous = self._telemetry.get(slot)
        if previous is not None and previous["completion"] is not None:
            self._telemetry_last[slot] = copy.deepcopy(previous)
        self._telemetry_generation += 1
        self._telemetry[slot] = {
            "unit": self.unit_id, "session": self.session.session,
            "firmware": self.identity.firmware if self.identity else None,
            "identity": list(self.identity.uid) if self.identity else None,
            "generation": self._telemetry_generation, "op_id": move.op_id, "submitted_at": self._now(),
            "kind": move.kind, "direction": move.direction, "assist_use": move.assist_use,
            "requested_mm": length, "start_handle": handle,
            "start_written_at": None, "read_requested_at": None,
            "received_at": None, "completion": None, "stale": False,
            "valid": False, "classification": "indeterminate", "reason": "move in progress",
            "motor_steps": None, "motor_length_mm": None, "decoder_mm": None}
        move.telemetry_record = self._telemetry[slot]

    def _telemetry_submitted(self, slot, move, handle):
        if not self.profile.measures_travel:
            return True
        record = self._telemetry.get(slot)
        if record is not getattr(move, "telemetry_record", None):
            return False  # synchronous callback may already have started a newer generation
        record["start_handle"] = handle
        guard = self._guards.get(slot)
        if move.superseded and guard is not None:
            guard.start_handle = handle  # stop requested from synchronous ASSIST_READY subscriber
        return True

    def _telemetry_refused(self, slot, reason):
        record = self._telemetry.get(slot)
        if record is not None:
            record.update(completion="not_submitted", reason="motion not submitted: " + reason,
                          valid=False, classification="indeterminate")

    def _telemetry_invalidate(self, slot, reason):
        # Removing the capture first makes even synchronous cancellation callbacks harmless.
        self._captures.pop(slot, None)
        record = self._telemetry.get(slot)
        if record is not None:
            record.update(valid=False, classification="indeterminate", reason=reason)

    def _telemetry_session_lost(self):
        for slot in list(self._telemetry):
            self._telemetry_invalidate(slot, "session changed; historical observation")
            self._telemetry[slot]["stale"] = True
        for record in self._telemetry_last.values():
            record.update(stale=True, valid=False, classification="indeterminate",
                          reason="session changed; historical observation")

    def _complete_motion(self, kind, op_id, data, deadline, origin=None):
        """Emit a completion once its telemetry is read. `origin` is the motion operation this ends:
        `op_id` itself for MOTION_DONE, the stopped move for MOTION_STOPPED (None: nothing was moving)."""
        slot = data["slot"]
        record = self._telemetry.get(slot)
        emit = lambda: self._emit_completion(kind, op_id, data, record, origin)
        if (not self.profile.measures_travel or record is None or record["stale"]
                or record["completion"] is not None):
            emit()
            return
        record.update(completion=kind, read_requested_at=self._now(),
                      start_written_at=getattr(self.session, "delivery_time", lambda h: None)(
                          record["start_handle"]))
        remaining = min(CAPTURE_S, deadline - self._now())
        if remaining <= 0:
            record["reason"] = "no diagnostic time remains"
            emit()
            return
        capture = (record, kind, op_id, data)
        self._captures[slot] = capture
        attempts = [0]

        def request_read(timeout):
            attempts[0] += 1
            record["read_requested_at"] = self._now()
            accepted = self.session.send("get_feed_info", {}, timeout, finish,
                                         op_id=op_id, parent_op=self.parent_of(op_id))
            if not accepted.ok:
                finish(refusal=accepted.error)

        def finish(result=None, refusal=None):
            if self._captures.get(slot) is not capture:
                return
            if (self.session.session != record["session"] or not self.session.connected
                    ):
                self._telemetry_session_lost()
                return
            if result is not None and result.session != record["session"]:
                return  # obsolete delivery cannot consume the live read
            if (not refusal and result is not None and not result.ok
                    and result.error == ERR_TIMEOUT and attempts[0] == 1):
                left = min(CAPTURE_S, deadline - self._now())
                if left > 0:
                    request_read(left)     # one retry of the counter read; the slot stays reserved
                    return
            self._captures.pop(slot, None)
            record["received_at"] = self._now()
            if refusal or result is None or not result.ok:
                record["reason"] = "telemetry unavailable: %s" % (refusal or getattr(result, "error", "read failed"))
            else:
                self._telemetry_values(record, result.response.result, slot)
            emit()
        request_read(remaining)

    @staticmethod
    def _telemetry_values(record, payload, slot):
        rows = payload.get("feed_info") if isinstance(payload, dict) else None
        row = rows[slot] if isinstance(rows, list) and len(rows) > slot else None
        if not isinstance(row, dict):
            record["reason"] = "lane unavailable"
            return
        fields = (("steps", "motor_steps"), ("length", "motor_length_mm"), ("decoder", "decoder_mm"))
        record["fields_valid"] = copy.deepcopy(row.get("fields_valid", {}))
        record["defaulted"] = list(row.get("defaulted", []))
        record["padded"] = row.get("padded", False)
        good = row.get("valid", True)
        for source, target in fields:
            value = row.get(source)
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
                good = False
            else:
                record[target] = value
        if not good:
            record["reason"] = row.get("reason", "invalid telemetry fields")
            return
        record["valid"] = True
        if record.get("attribution_failed"):
            record["reason"] = "prior motion fault; attribution unverified"
            return
        requested = record["requested_mm"]
        if requested is None:
            record["reason"] = "assist-session observation; counter restarts not qualified"
            return
        if record["start_written_at"] is None:
            record["reason"] = "start write time unavailable; attribution unverified"
            return
        # Generous diagnostic envelope, NOT a mechanical travel allowance and never a validity gate (RB-34:
        # live 2026-12-08 A4's encoder read 389 mm for a 300 mm pull-back its motor counted 298, and this band
        # rejected the move). The counts outside it are reported as evidence (plain str, for status JSON).
        envelope = requested + max(4 * QUANTUM_MM, requested * .25)
        record["envelope_exceeded"] = [name for name, value, bound in (
            ("decoder", record["decoder_mm"], envelope), ("motor_length", record["motor_length_mm"], envelope),
            ("motor_steps", record["motor_steps"], envelope * STEPS_PER_MM + 6)) if abs(value) > bound]
        torn = torn_limit(requested)
        if (abs(record["decoder_mm"]) > torn or abs(record["motor_length_mm"]) > torn
                or abs(record["motor_steps"]) > torn * STEPS_PER_MM + 6):
            # A torn count is not classified (never promoted to a disagreement pattern); the observation
            # credits only the usable counts (`combine_counts`).
            record["reason"] = "a count past the torn-read limit; not classified"
            return
        # Diagnostic disagreement only: local encoders do not locate an obstruction.
        # Keep ±1mm ambiguous because int32 wire units round a physical encoder quantum.
        if abs(record["motor_length_mm"]) >= 10 * QUANTUM_MM and abs(record["decoder_mm"]) <= 1:
            record["motor_encoder_pattern"] = "motor_advance_with_little_encoder_advance"
        if abs(record["decoder_mm"]) >= QUANTUM_MM:
            record.update(classification="motion_observed", reason="movement at ACE encoder only")
        elif record["decoder_mm"] == 0 and requested >= 2 * QUANTUM_MM:
            record.update(classification="insufficient_movement", reason="less than one encoder quantum observed")
        else:
            record["reason"] = "integer-mm rounding or command too small for observational threshold"

    # ------------------------------------------------------------------ the unit contract's Observation
    def _emit_completion(self, kind, op_id, data, record, origin):
        if origin is not None:
            data = dict(data, observation=self._observation(data["slot"], origin, record))
            if origin != op_id:
                data["stop_op_id"] = op_id
        self._emit(kind, op_id, data)

    def _observation(self, slot, origin, record):
        """This driver's integrity verdict on the travel of motion `origin` (the unit contract).

        `measured` means every check the coordinator's two telemetry validators made passed, except
        the workflow's own bounds (such as a measurement's PROBE_LIMIT), which stay in the core.
        """
        session = self.session.session
        if not self.profile.measures_travel:
            return Observation(self.unit_id, session, slot, origin, OBS_UNMEASURED,
                               reason="this unit does not measure travel")
        if not isinstance(record, dict) or record.get("op_id") != origin:
            return Observation(self.unit_id, session, slot, origin, OBS_REJECTED,
                               reason="no telemetry was captured for this move")
        detail = _json_detail(record)
        if record.get("kind") == "assisting":
            if record.get("assist_use") == AssistUse.REGULATED_PULL:
                return Observation(self.unit_id, session, slot, origin, OBS_REJECTED,
                    reason="regulated assist uses burst-local counters; stop-time travel is not a session measurement",
                    detail=detail)
            if not self._probe_counters_qualified():
                return Observation(self.unit_id, session, slot, origin, OBS_UNMEASURED,
                                   reason=self._probe_counter_status()["reason"], detail=detail)
        why = self._observation_refusal(record, session)
        if why:
            return Observation(self.unit_id, session, slot, origin, OBS_REJECTED, reason=why, detail=detail)
        counts = self._record_counts(record)
        if not counts["usable"]:
            return Observation(self.unit_id, session, slot, origin, OBS_REJECTED,
                               reason="telemetry outside plausible motion envelope", detail=detail)
        return Observation(self.unit_id, session, slot, origin, OBS_MEASURED,
                           travel_mm=float(counts["travel_mm"]), detail=detail,
                           high_mm=counts["high_mm"], decoder_mm=counts["decoder_mm"],
                           motor_mm=counts["motor_mm"], unusable_counts=tuple(counts["unusable_counts"]),
                           commanded_mm=_commanded(record))

    @staticmethod
    def _record_counts(record):
        """RB-34: the move's two counts combined (`counts.combine_counts`). Assist slices are decoder-only."""
        assist = record.get("kind") == "assisting"
        return combine_counts(record["decoder_mm"], record["motor_length_mm"], record["motor_steps"],
                              requested=None if assist else record.get("requested_mm"),
                              done=record.get("completion") == EventKind.MOTION_DONE, decoder_only=assist)

    def _observation_refusal(self, record, session):
        uid = getattr(self.identity, "uid", None)
        if (record.get("unit") != self.unit_id or record.get("session") != session
                or uid is None or record.get("identity") != list(uid)):
            return "telemetry unit/session/identity attribution mismatch"
        assist = record.get("kind") == "assisting"
        if assist and record.get("assist_use") != AssistUse.UNLOADED_PROBE:
            return "assist purpose is not an unloaded probe"
        rollback = record.get("direction") == "rollback"
        requested = record.get("requested_mm")
        if (record.get("valid") is not True or record.get("stale") is not False
                or record.get("attribution_failed") or record.get("padded")
                or record.get("completion") not in (EventKind.MOTION_DONE, EventKind.MOTION_STOPPED)
                or record.get("kind") not in ("feeding", "rollback", "assisting")
                or record.get("direction") not in ("feed", "rollback")
                or (record.get("kind") == "feeding" and rollback)
                or (record.get("kind") == "rollback" and not rollback)
                or isinstance(requested, bool)
                or (requested is None) != assist):
            # RB-34: say why (the driver's own reason when it marked the record invalid)
            reason = record.get("reason") if record.get("valid") is not True else ""
            return ("invalid completed directional telemetry: %s" % reason) if reason \
                else "invalid completed directional telemetry"
        keys = ("decoder_mm", "motor_length_mm", "motor_steps", "start_written_at",
                "read_requested_at", "received_at", "submitted_at")
        if any(isinstance(record.get(k), bool) or not isinstance(record.get(k), (int, float))
               or not math.isfinite(record[k]) for k in keys):
            return "invalid telemetry siblings/timestamps"
        if (record.get("start_handle") is None
                or not (record["submitted_at"] <= record["start_written_at"] <= record["read_requested_at"]
                        <= record["received_at"] <= self._now())):
            return "telemetry write/read attribution unavailable"
        fields = record.get("fields_valid")
        if not isinstance(fields, dict) or any(fields.get(k) is not True for k in ("steps", "length", "decoder")):
            return "invalid wire telemetry fields"
        dec, motor, steps = record["decoder_mm"], record["motor_length_mm"], record["motor_steps"]
        # Only rejects garbage (torn) reads, never a real shortfall or overshoot (operator rule: any
        # movement counts). RB-34: a finite move's limit is applied per count (`combine_counts`): a torn
        # count is reported and not credited, and the move is rejected only when nothing can be credited.
        # The torn test runs before the direction test, so a torn decoder of the wrong sign is torn (N9).
        if not assist:
            counts = self._record_counts(record)
            if not counts["usable"]:
                logging.info("openace: telemetry outside the plausible envelope: decoder %s motor %s steps %s "
                             "requested=%s rollback=%s", dec, motor, steps, requested, rollback)
                return "telemetry outside plausible motion envelope"
            # RB-34 L7: like the encoder (N9), a torn motor count is torn, not a wrong direction
            torn = counts["unusable_counts"]
            if (motor < 0 and "motor_length" not in torn) or (steps < 0 and "motor_steps" not in torn):
                return "wrong telemetry direction"
            usable_dec = counts["decoder_mm"]
            if usable_dec is not None and ((rollback and usable_dec > 0) or (not rollback and usable_dec < 0)):
                return "wrong telemetry direction"
            return ""
        limit = (record["read_requested_at"] - record["start_written_at"]) * 100 + 50
        if abs(dec) > limit or abs(motor) > limit or abs(steps) > limit * STEPS_PER_MM + 6:
            # Say what was read: live 2026-11-28 this ended a load attempt after a stall and the log
            # held nothing to judge it by.
            logging.info("openace: telemetry outside the plausible envelope: decoder %s motor %s steps %s "
                         "limit %.0f assist=%s rollback=%s requested=%s", dec, motor, steps, limit, assist,
                         rollback, requested)
            return "telemetry outside plausible motion envelope"
        # ACE 2 (V1.1.31) reports motor length and steps as magnitudes in both directions and signs
        # only the decoder (requested 5: motor 4, steps 51, decoder -3).
        if motor < 0 or steps < 0 or (rollback and dec > 0) or (not rollback and dec < 0):
            return "wrong telemetry direction"
        return ""


def _commanded(record):
    value = record.get("requested_mm")
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    return abs(float(value))


def _json_detail(record):
    """Plain evidence for diagnostics and the supervised worksheet; never read by core logic."""
    keys = ("generation", "kind", "direction", "assist_use", "requested_mm", "decoder_mm", "motor_length_mm",
            "motor_steps", "classification", "reason", "motor_encoder_pattern", "firmware")
    detail = dict((k, record.get(k)) for k in keys
                  if isinstance(record.get(k), (str, int, float, type(None))))
    if isinstance(record.get("envelope_exceeded"), list):
        detail["envelope_exceeded"] = [str(name) for name in record["envelope_exceeded"]]   # RB-34: list, never a set
    return detail
