"""A unit's dryer sensors, sampled for hardware run H1 (DRY-02 §1.2).

One `SensorLog` per unit at most, owned by the unit's runtime like `DryerControl`. Status replies cost
nothing extra: the runtime hands each successful one to `on_status`, which keeps a reference to its
payload. One ordinary `get_temp` goes out per interval, through the session like every other request
(never priority), and only while the unit has no operation in flight.

Core builds JSON-safe records and hands them to `sink(record)`; the binding writes them. Core does no
file I/O and knows no printer. The log ends exactly once, the first reason winning, and reports that
end once through `on_end(reason, samples)`.
"""
import logging
import time
from typing import Any, Callable, Dict, Optional

from .dryer import DRYER_FRESH_S

INTERVAL_S = (10, 600)          # INTERVAL= range, seconds
MINUTES = (1, 1440)             # MINUTES= range

TIME_UP = "time up"
STOPPED = "stopped"
DISCONNECTED = "unit disconnected"
SESSION_CHANGED = "session changed"
KLIPPER_STOPPED = "Klipper stopped"
WRITE_FAILED = "write failed"

STATUS_SKIP = (9,)              # the slot rows: not sensor data
DRYER_FIELD = 2                 # the dryer block inside GET_STATUS


def _wall_text(epoch):
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(epoch))


class SensorLog:
    def __init__(self, runtime, label: str, interval_s: float, minutes: float,
                 sink: Callable[[Dict[str, Any]], None], on_end: Callable[[str, int], None],
                 wall: Callable[[], float]) -> None:
        self.runtime = runtime
        self.label = label
        self.interval_s = float(interval_s)
        self.minutes = minutes
        self._sink = sink
        self._on_end = on_end
        self._wall = wall
        self.session_id = runtime.session.session
        self.started = runtime._now()
        self.deadline = self.started + float(minutes) * 60.0
        self.next_due = self.started + self.interval_s
        self.samples = 0                # sample records written
        self._n = 0                     # sample records numbered
        self.ended = False
        self.end_reason = None          # type: Optional[str]
        self._status = None             # (payload bytes, observed at)
        self._pending = None            # the sample waiting on its get_temp reply

    # ------------------------------------------------------------------ inputs from the runtime
    def begin(self) -> None:
        identity = getattr(self.runtime, "identity", None)
        self._emit({"kind": "start", "unit": self.label,
                    "firmware": identity.firmware if identity is not None else "",
                    "interval_s": self.interval_s, "minutes": self.minutes,
                    "wall": _wall_text(self._wall())})

    def on_status(self, response, now: float) -> None:
        """A successful status reply: keep a reference to its payload. Nothing is decoded here."""
        if self.ended:
            return
        payload = getattr(response, "payload", None)
        if payload is not None:
            self._status = (payload, now)

    def tick(self, now: float) -> None:
        if self.ended:
            return
        if now >= self.deadline:
            self.end(TIME_UP)
            return
        r = self.runtime
        if not (r._connected and r.session.connected):
            return                      # the disconnect notice ends the log, with its own reason
        if r.session.session != self.session_id:
            self.end(SESSION_CHANGED)
            return
        if now < self.next_due:
            return
        while self.next_due <= now:
            self.next_due += self.interval_s
        self._sample(now)

    def on_connection(self, event) -> None:
        if self.ended:
            return
        if event.connected:
            if event.session != self.session_id:
                self.end(SESSION_CHANGED)
            return
        if event.session == self.session_id:
            # The transport closes a session itself before it reconnects or renews: that is a new
            # session, not a lost unit.
            self.end(SESSION_CHANGED if event.reason == "reconnect" else DISCONNECTED)

    # ------------------------------------------------------------------ sampling
    def _sample(self, now: float) -> None:
        r = self.runtime
        self._n += 1
        record = {"kind": "sample", "n": self._n, "wall": _wall_text(self._wall()),
                  "elapsed_s": round(now - self.started, 3), "status": self._status_block(now)}
        fresh = self._status is not None and now - self._status[1] <= DRYER_FRESH_S
        if not fresh:
            record["temp"] = {"skipped": "no fresh status reading"}
            self._emit(record)
            return
        if r.has_active_operation():
            # Stops and motion keep the wire: a busy unit's samples hold the status reading only.
            record["temp"] = {"skipped": "unit busy"}
            self._emit(record)
            return
        if self._pending is not None:
            record["temp"] = {"skipped": "the previous GET_TEMP has not answered"}
            self._emit(record)
            return
        self._pending = record
        accepted = r.session.send("get_temp", {}, r.config.request_timeout_s,
                                  lambda result: self._on_temp(record, result))
        if not accepted.ok:
            self._pending = None
            record["temp"] = {"error": accepted.error or "not sent"}
            self._emit(record)

    def _on_temp(self, record, result) -> None:
        if self._pending is not record:
            return
        self._pending = None
        if self.ended:
            return
        if result is not None and result.ok and result.session == self.session_id:
            payload = getattr(result.response, "payload", None) or b""
            record["temp"] = {"fields": self._fields(payload), "hex": payload.hex()}
        else:
            error = getattr(result, "error", "") or (
                result.response.msg if getattr(result, "response", None) is not None else "no reply")
            record["temp"] = {"error": error}
        self._emit(record)

    def _fields(self, payload, skip=()):
        decoded = self.runtime.session.framing.wire_fields(payload, skip)
        return decoded if decoded is not None else {}

    def _status_block(self, now: float) -> Dict[str, Any]:
        if self._status is None:
            return {"error": "no status reading yet"}
        payload, at = self._status
        fields = self._fields(payload)
        dryer_fields = {}
        for entry in fields.get(str(DRYER_FIELD), []):
            if entry[0] == 2:
                dryer_fields = self._fields(bytes.fromhex(entry[2]))
                break
        for skipped in STATUS_SKIP:
            fields.pop(str(skipped), None)
        dryer = {}
        try:
            row = self.runtime.dryer_status() or {}
            dryer = {"state": row.get("state"), "target_c": row.get("target_c"),
                     "remaining_minutes": row.get("remaining_minutes")}
        except Exception:
            logging.exception("openace: %s: dryer status for the sensor log failed", self.label)
        return {"age_s": round(max(0.0, now - at), 3), "fields": fields, "dryer_fields": dryer_fields,
                "dryer": dryer, "hex": payload.hex()}

    # ------------------------------------------------------------------ output and the end
    def _emit(self, record) -> bool:
        if self.ended:
            return False
        try:
            self._sink(record)
            if record.get("kind") == "sample":
                self.samples += 1
            return True
        except Exception:
            logging.exception("openace: %s: writing a sensor-log record failed", self.label)
            self.end(WRITE_FAILED)
            return False

    def end(self, reason: str) -> None:
        """Idempotent; the first reason wins. Writes the end record (unless the sink is what failed),
        then reports the end once."""
        if self.ended:
            return
        if reason != WRITE_FAILED:
            try:
                self._sink({"kind": "end", "reason": reason, "samples": self.samples})
            except Exception:
                logging.exception("openace: %s: writing the sensor-log end record failed", self.label)
        self.ended = True
        self.end_reason = reason
        self._pending = None
        self._status = None
        try:
            self._on_end(reason, self.samples)
        except Exception:
            logging.exception("openace: %s: reporting the end of the sensor log failed", self.label)
