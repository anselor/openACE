"""Read-only, per-move ACE2 observations; never motion or hub-clearance evidence."""
import copy
import math

QUANTUM_MM = 1.2342
CAPTURE_S = .5


class TelemetryMixin:
    supports_motion_telemetry = True

    def _init_telemetry(self):
        self._telemetry = {}
        self._captures = {}
        self._telemetry_last = {}
        self._telemetry_generation = 0

    def telemetry_report(self, slot):
        record = self._telemetry.get(slot)
        if record is None:
            return {"classification": "indeterminate", "valid": False,
                    "reason": "no captured move" if self.supports_motion_telemetry else "unsupported"}
        out = copy.deepcopy(record)
        out["last_completed"] = copy.deepcopy(self._telemetry_last.get(slot))
        return out

    def _telemetry_start(self, slot, move, length, handle):
        if not self.supports_motion_telemetry:
            return
        previous = self._telemetry.get(slot)
        if previous is not None and previous["completion"] is not None:
            self._telemetry_last[slot] = copy.deepcopy(previous)
        self._telemetry_generation += 1
        self._telemetry[slot] = {
            "unit": self.unit_id, "session": self.session.session,
            "firmware": self.identity.firmware if self.identity else None,
            "identity": list(self.identity.uid) if self.identity else None,
            "generation": self._telemetry_generation, "op_id": move.op_id,
            "kind": move.kind, "direction": move.direction,
            "requested_mm": length, "start_handle": handle,
            "start_written_at": None, "read_requested_at": None,
            "received_at": None, "completion": None, "stale": False,
            "valid": False, "classification": "indeterminate", "reason": "move in progress",
            "motor_steps": None, "motor_length_mm": None, "decoder_mm": None}
        move.telemetry_record = self._telemetry[slot]

    def _telemetry_submitted(self, slot, move, handle):
        if not self.supports_motion_telemetry:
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

    def _complete_motion(self, kind, op_id, data, deadline):
        slot = data["slot"]
        record = self._telemetry.get(slot)
        if (not self.supports_motion_telemetry or record is None or record["stale"]
                or record["completion"] is not None):
            self._emit(kind, op_id, data)
            return
        record.update(completion=kind, read_requested_at=self._now(),
                      start_written_at=getattr(self.session, "delivery_time", lambda h: None)(
                          record["start_handle"]))
        remaining = min(CAPTURE_S, deadline - self._now())
        if remaining <= 0:
            record["reason"] = "no diagnostic time remains"
            self._emit(kind, op_id, data)
            return
        capture = (record, kind, op_id, data)
        self._captures[slot] = capture
        def finish(result=None, refusal=None):
            if self._captures.get(slot) is not capture:
                return
            if (self.session.session != record["session"] or not self.session.connected
                    ):
                self._telemetry_session_lost()
                return
            if result is not None and result.session != record["session"]:
                return  # obsolete delivery cannot consume the live read
            self._captures.pop(slot, None)
            record["received_at"] = self._now()
            if refusal or result is None or not result.ok:
                record["reason"] = "telemetry unavailable: %s" % (refusal or getattr(result, "error", "read failed"))
            else:
                self._telemetry_values(record, result.response.result, slot)
            self._emit(kind, op_id, data)
        accepted = self.session.send("get_feed_info", {}, remaining, finish,
                                     op_id=op_id, parent_op=self.parent_of(op_id))
        if not accepted.ok:
            finish(refusal=accepted.error)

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
        # Generous diagnostic envelope, NOT a mechanical travel allowance. Keep raw outliers.
        envelope = requested + max(4 * QUANTUM_MM, requested * .25)
        if (abs(record["decoder_mm"]) > envelope or abs(record["motor_length_mm"]) > envelope
                or abs(record["motor_steps"]) > envelope * 12.34855 + 6):
            record["valid"] = False
            record["reason"] = "outside commanded envelope; attribution or counter value uncertain"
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
