"""Synthetic OPENACE_DRY_CAPTURE files for `scripts/h1_report.py` (DRY-02 §3). Physics, not hardware:
a box at room temperature, a heat-up at `rate` C/min toward `target`, a cool-down, a scripted absolute
humidity, and fields that report it however a test says."""
import math
import struct
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
from h1_report import ah, rh_at  # noqa: E402


class Box:
    def __init__(self, unheated_min=60, heat_min=30, cool_min=20, room_c=22.0, room_rh=50.0, target=45.0,
                 rate=2.0, ah_rise=0.0, drift=None):
        self.unheated_s, self.heat_s, self.cool_s = unheated_min * 60.0, heat_min * 60.0, cool_min * 60.0
        self.room_c, self.target, self.rate = room_c, target, rate
        self.ah0, self.ah_rise, self.drift = ah(room_c, room_rh), ah_rise, drift

    @property
    def end_s(self):
        return self.unheated_s + self.heat_s + self.cool_s

    def temp(self, t):
        if t < self.unheated_s:
            return self.room_c
        th = min(t, self.unheated_s + self.heat_s) - self.unheated_s
        temp = min(self.target, self.room_c + self.rate * th / 60.0)
        if t <= self.unheated_s + self.heat_s:
            return temp
        dt = t - self.unheated_s - self.heat_s
        return self.room_c + (temp - self.room_c) * math.exp(-dt / 600.0)

    def ah(self, t):
        base = self.ah0 + (self.drift(t) if self.drift else 0.0)
        if t < self.unheated_s:
            return base
        return base + self.ah_rise * min(1.0, (t - self.unheated_s) / self.heat_s)

    def rh(self, t):
        return rh_at(self.temp(t), self.ah(t))

    def state(self, t):
        if t < self.unheated_s:
            return "stop"
        if t < self.unheated_s + self.heat_s:
            return "starting" if self.temp(t) < self.target - 1 else "keeping"
        return "stop"


def entry(wire, value):
    if wire == "varint":
        return [0, int(round(value))]
    if wire == "fixed32":
        raw = struct.pack("<f", float(value))
        return [5, struct.unpack("<f", raw)[0], raw.hex()]
    if wire == "fixed32_int":
        raw = struct.pack("<I", int(round(value)))
        val = struct.unpack("<f", raw)[0]
        return [5, val if math.isfinite(val) else ("nan" if val != val else "inf"), raw.hex()]
    if wire == "fixed64_int":
        raw = struct.pack("<Q", int(round(value)))
        val = struct.unpack("<d", raw)[0]
        return [1, val if math.isfinite(val) else ("nan" if val != val else "inf"), raw.hex()]
    raise ValueError(wire)


def whole_status(age=1.0):
    """Status 3/4 as the AHT20 in whole numbers, `age` seconds old."""
    return {("status", 3): ("varint", lambda b, t: b.temp(t - age)),
            ("status", 4): ("varint", lambda b, t: b.rh(t - age))}


def capture(box=None, fields=None, interval=20, end="time up", age=1.0, states=None, firmware="V1.1.31"):
    """Records as `SensorLog` writes them. `fields`: {(message, number): (wire, fn(box, t))}; `states`
    overrides the dryer state per sample index."""
    box = box or Box()
    fields = fields if fields is not None else whole_status(age)
    records = [{"kind": "start", "unit": "ACE B", "firmware": firmware, "interval_s": interval,
                "minutes": int(box.end_s / 60), "wall": "2026-12-04T10:00:00"}]
    n, t = 0, float(interval)
    while t < box.end_s - 1e-9:
        n += 1
        status_fields, temp_fields = {}, {}
        for (message, number), (wire, fn) in sorted(fields.items()):
            value = fn(box, t)
            if value is None:
                continue
            (status_fields if message == "status" else temp_fields)[str(number)] = [entry(wire, value)]
        state = states(n - 1, t) if states else box.state(t)
        records.append({"kind": "sample", "n": n, "wall": "2026-12-04T10:00:00", "elapsed_s": t,
                        "status": {"age_s": age, "fields": status_fields, "dryer_fields": {},
                                   "dryer": {"state": state, "target_c": None, "remaining_minutes": None},
                                   "hex": ""},
                        "temp": {"fields": temp_fields, "hex": ""}})
        t += interval
    if end:
        records.append({"kind": "end", "reason": end, "samples": n})
    return records
