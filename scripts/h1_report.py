#!/usr/bin/env python3
"""Analyse an `OPENACE_DRY_CAPTURE` file for hardware run H1 (DRY-02 §1.5).

    python3 scripts/h1_report.py <openace-dry-capture-*.jsonl> [--room T RH]

Standard library only; runs on the PC. It reads the capture's field numbers and wire types, not field
names (the GET_TEMP names are unverified), and says which temperature goes with the AHT20's RH, how
fine and how noisy the reading is, and the `HumidityReading` line H1 proposes. It never edits code:
the outcome is written into `openace/drivers/profiles.py` by hand, with the file and firmware named.

The plan constants below mirror `openace/model/drying_plan.py`; a test keeps them equal.
"""
import argparse
import json
import math
import sys

# Mirrors of openace/model/drying_plan.py (tests/scripts/test_h1_report.py keeps them equal).
TICK_S = 20
AH_SLOPE_MAX = 0.2
TREND_WINDOW_S = 3600
HEAT_RISE_C = 5.0
STUCK_RH = 2.0

HEATING = ("starting", "keeping")
RANGES = {"temp": (-20.0, 90.0), "rh": (0.0, 100.0)}
FLOORS = {"temp": 1.0, "rh": 1.0}          # grouping floor: 1 C, 1 RH point
SCALES = (1, 10, 100)
WINDOW_S = 300.0                            # heat and cool-down windows: the first 5 minutes
STEADY_TAIL_S = 720.0                       # noise (b): the last 12 heated minutes
MARGIN = 3.0                                # the winner beats every competitor by this factor
RH_FALL_MIN = 10.0
FLOOR_MAX = 150                             # min_samples above this cannot resolve in the trend window
PROFILES_C = (45, 55, 65)
LEVEL_RH = 20.0                             # the default level, for the level-test information


# ---------------------------------------------------------------- humidity physics (humidity.py)
def vapour_pressure(t_c):
    return 6.112 * math.exp(17.62 * t_c / (243.12 + t_c))


def ah(t_c, rh):
    return 216.7 * (rh / 100.0) * vapour_pressure(t_c) / (t_c + 273.15)


def rh_at(t_c, ah_g):
    return 100.0 * ah_g * (t_c + 273.15) / (216.7 * vapour_pressure(t_c))


# ---------------------------------------------------------------- small statistics
def linfit(points):
    """(slope, intercept, residuals) of a least-squares line through (x, y), or None."""
    n = len(points)
    if n < 2:
        return None
    mx = sum(x for x, _ in points) / n
    my = sum(y for _, y in points) / n
    sxx = sum((x - mx) ** 2 for x, _ in points)
    if sxx <= 0:
        return None
    slope = sum((x - mx) * (y - my) for x, y in points) / sxx
    icpt = my - slope * mx
    return slope, icpt, [y - (icpt + slope * x) for x, y in points]


def fitted_change(points):
    """The fitted value at the window's end minus the one at its start (not endpoint deltas)."""
    fit = linfit(points)
    if fit is None:
        return 0.0
    return fit[0] * (points[-1][0] - points[0][0])


def resid_sd(points):
    fit = linfit(points)
    if fit is None or len(points) < 3:
        return None
    return math.sqrt(sum(r * r for r in fit[2]) / (len(points) - 2))


def lag1(values):
    n = len(values)
    if n < 3:
        return None
    m = sum(values) / n
    den = sum((v - m) ** 2 for v in values)
    if den <= 0:
        return None
    return sum((values[i] - m) * (values[i + 1] - m) for i in range(n - 1)) / den


# ---------------------------------------------------------------- reading the file
def load(path):
    records = []
    with open(path) as handle:
        for number, line in enumerate(handle, 1):
            line = line.strip()
            if not line:
                continue
            try:
                records.append(json.loads(line))
            except ValueError:
                # A line cut short by a restart: the file is read as truncated.
                records.append({"kind": "garbled", "line": number})
    return records


def _number(entry):
    """(value, raw hex or None, wire type) of a wire_fields entry, or None for a non-numeric one."""
    wire, value = entry[0], entry[1]
    raw = entry[2] if len(entry) > 2 else None
    if wire == 0:
        return float(value), None, wire
    if wire in (1, 5):
        if isinstance(value, str):
            value = float(value)                  # "nan", "inf", "-inf"
        return float(value), raw, wire
    return None


class Field:
    def __init__(self, message, number, count):
        self.message, self.number = message, number
        self.key = "%s %s" % ("status" if message == "status" else "GET_TEMP", number)
        self.raw = [None] * count
        self.hexes = [None] * count
        self.wires = set()
        self.integer = True
        self.reread = None
        self.scale = {}                            # role -> scale
        self.cross = {}                            # role -> note
        self.values = {}                           # role -> scaled list
        self.step = {}                             # role -> resolution
        self.fine_float = False


def read_fields(samples):
    fields = {}
    for i, sample in enumerate(samples):
        blocks = (("status", (sample.get("status") or {}).get("fields") or {}),
                  ("temp", (sample.get("temp") or {}).get("fields") or {}))
        for message, block in blocks:
            for number, entries in block.items():
                if message == "status" and number not in ("3", "4"):
                    continue
                if not entries:
                    continue
                parsed = _number(entries[0])
                if parsed is None:
                    continue
                key = (message, int(number))
                field = fields.get(key)
                if field is None:
                    field = fields[key] = Field(message, int(number), len(samples))
                value, raw, wire = parsed
                field.raw[i], field.hexes[i] = value, raw
                field.wires.add(wire)
    for field in fields.values():
        floats = [v for v, w in zip(field.raw, field.hexes) if v is not None and w is not None]
        if not floats:
            continue
        implausible = any(math.isnan(v) or math.isinf(v) or (v != 0 and abs(v) < 1e-6) or abs(v) > 1e6
                          for v in floats)
        if implausible:
            for i, raw in enumerate(field.hexes):
                if raw is not None:
                    field.raw[i] = float(int.from_bytes(bytes.fromhex(raw), "little"))
            field.reread = "%s carrying an integer" % ("fixed64" if 1 in field.wires else "fixed32")
        else:
            field.integer = False
    return fields


# ---------------------------------------------------------------- phases
def phases(samples):
    states = [((s.get("status") or {}).get("dryer") or {}).get("state") or "stop" for s in samples]
    n = len(states)
    heat0 = next((i for i, st in enumerate(states) if st == "starting"), None)
    out = {"labels": ["unheated"] * n, "heat_start": heat0, "cool_start": None, "glitches": []}
    if heat0 is None:
        return out
    runs, i = [], heat0
    while i < n:
        if states[i] in HEATING:
            i += 1
            continue
        j = i
        while j < n and states[j] not in HEATING:
            j += 1
        runs.append((i, j))
        i = j
    qualifying = [r for r in runs if r[1] - r[0] >= 2 or r[1] == n]
    cool0 = qualifying[-1][0] if qualifying else None
    out["cool_start"] = cool0
    end_heat = cool0 if cool0 is not None else n
    for a, b in runs:
        if b <= end_heat:
            out["glitches"].append((a, b - a))           # (start, length)
    for k in range(heat0, n):
        out["labels"][k] = "heated" if k < end_heat else "cool-down"
    return out


# ---------------------------------------------------------------- the analysis
class Report:
    def __init__(self, records, room=None):
        self.records = records
        self.room_ref = room
        self.notes = []
        self.start = next((r for r in records if r.get("kind") == "start"), {})
        ends = [r for r in records if r.get("kind") == "end"]
        self.end = ends[-1] if ends else None
        self.samples = [r for r in records if r.get("kind") == "sample"]
        self.t = [float(s.get("elapsed_s", 0.0)) for s in self.samples]
        self.age = [float((s.get("status") or {}).get("age_s") or 0.0) for s in self.samples]
        self.result = {"firmware": self.start.get("firmware", ""), "unit": self.start.get("unit", ""),
                       "samples": len(self.samples),
                       "end_reason": self.end.get("reason") if self.end else None,
                       "truncated": self.end is None, "notes": self.notes}

    # -- helpers
    def idx(self, label):
        return [i for i, l in enumerate(self.ph["labels"]) if l == label]

    def window(self, start):
        if start is None:
            return []
        t0 = self.t[start]
        label = self.ph["labels"][start]
        return [i for i in range(start, len(self.t)) if self.t[i] - t0 < WINDOW_S
                and self.ph["labels"][i] == label]

    def ages(self, field):
        return [a if field.message == "status" else 0.0 for a in self.age]

    # -- run
    def run(self):
        r = self.result
        self.ph = phases(self.samples)
        self.fields = read_fields(self.samples)
        self.unheated = self.idx("unheated")
        self.heated = self.idx("heated")
        self.cool = self.idx("cool-down")
        self.heat_win = self.window(self.ph["heat_start"])
        self.cool_win = self.window(self.ph["cool_start"])
        cool_minutes = (self.t[self.cool[-1]] - self.t[self.cool[0]]) / 60.0 if self.cool else 0.0
        self.use_cool = bool(self.cool) and cool_minutes >= WINDOW_S / 60.0 - 1e-9
        if not self.use_cool:
            self.notes.append("fewer than 5 cool-down minutes in the file: scored on the heat window alone")
        r["phases"] = {"unheated": len(self.unheated), "heated": len(self.heated), "cool_down": len(self.cool),
                       "heat_start_minute": None if self.ph["heat_start"] is None
                       else round(self.t[self.ph["heat_start"]] / 60.0, 1),
                       "glitches": [{"n": self.samples[i].get("n"), "minute": round(self.t[i] / 60.0, 1),
                                     "length": length} for i, length in self.ph["glitches"]],
                       "heat_window_only": not self.use_cool}
        self.types()
        r["pairing"] = self.pairing()
        if r["pairing"]["chosen"] is not None:
            self.chosen_analysis()
        r["h1_passed"] = bool(r["pairing"]["passed"] and r["end_reason"] == "time up")
        if r.get("proposed") and (self.chosen[0].fine_float or self.chosen[1].fine_float):
            self.notes.append("a float field's resolution is the smallest step seen, so the proposed line "
                              "states it as at least this fine (never below %g)" % FLOAT_STEP_FLOOR)
        if r["end_reason"] != "time up":
            self.notes.append("the file does not end with `time up` (%s): H1 needs a complete run"
                              % (r["end_reason"] or "no end record: truncated"))
        return r

    # -- item 1: types, scale, plausibility
    def _infer(self, field, role):
        lo, hi = RANGES[role]
        vals = [field.raw[i] for i in self.unheated if field.raw[i] is not None] or \
            [v for v in field.raw if v is not None]
        if not vals:
            return None
        for scale in (SCALES if field.integer else (1,)):
            if all(lo <= v / scale <= hi for v in vals):
                return scale
        return None

    def _set_scale(self, field, role, scale):
        field.scale[role] = scale
        field.values[role] = [None if v is None else v / scale for v in field.raw]
        distinct = sorted(set(v for v in field.values[role] if v is not None))
        steps = [b - a for a, b in zip(distinct, distinct[1:]) if b - a > 1e-9]
        if field.integer:
            field.step[role] = round(min(steps), 6) if steps else 1.0 / scale
        else:
            # float32 readings up to 100 carry ~1e-5 of representation noise: steps to 0.0001.
            field.step[role] = (round(min(steps), 4) or float("%.3g" % min(steps))) if steps else None
            field.fine_float = True

    @staticmethod
    def _agree(a_vals, b_vals, qa, qb, floor):
        diffs = sorted(abs(a - b) for a, b in zip(a_vals, b_vals) if a is not None and b is not None)
        if not diffs:
            return None
        return diffs[len(diffs) // 2] <= max(floor, (qa or 0) + (qb or 0)) + 1e-9

    def types(self):
        self.candidates = {"temp": [], "rh": []}
        for key in sorted(self.fields):
            field = self.fields[key]
            for role in ("temp", "rh"):
                forced = (field.message == "status" and
                          ((role == "temp" and field.number == 3) or (role == "rh" and field.number == 4)))
                if field.message == "status" and not forced:
                    continue
                scale = self._infer(field, role)
                if scale is None and not forced:
                    continue
                self._set_scale(field, role, scale or 1)
                self.candidates[role].append(field)
        # Cross-check: GET_TEMP fields against status 3/4 first, then status against the result.
        for role in ("temp", "rh"):
            fields = self.candidates[role]
            for message in ("temp", "status"):
                for field in [f for f in fields if f.message == message]:
                    others = [f for f in fields if f.message != message]
                    self._cross(field, role, others)
        self.result["fields"] = self._field_table()

    def _cross(self, field, role, others):
        if not others:
            field.cross[role] = "scale unconfirmed (no counterpart in the other message)"
            return
        floor = FLOORS[role]

        def agrees(values, step):
            return any(self._agree(values, o.values[role], step, o.step[role], floor) for o in others)
        if agrees(field.values[role], field.step[role]):
            field.cross[role] = "scale confirmed"
            return
        if field.integer:
            lo, hi = RANGES[role]
            for scale in SCALES:
                if scale == field.scale[role]:
                    continue
                values = [None if v is None else v / scale for v in field.raw]
                if not all(lo <= v <= hi for v in values if v is not None):
                    continue
                if agrees(values, 1.0 / scale):
                    chosen = field.scale[role]
                    self._set_scale(field, role, scale)
                    field.cross[role] = ("scale mismatch: read at scale %d it disagrees with %s; at scale %d "
                                         "it agrees, so scale %d is used"
                                         % (chosen, ", ".join(o.key for o in others), scale, scale))
                    return
        field.cross[role] = "scale unconfirmed (no counterpart agrees; use --room to check)"

    def _field_table(self):
        rows = []
        names = {0: "varint", 1: "fixed64", 5: "fixed32", 2: "bytes"}
        for key in sorted(self.fields):
            field = self.fields[key]
            row = {"field": field.key, "wire_types": sorted(names.get(w, str(w)) for w in field.wires),
                   "reread": field.reread, "integer": field.integer, "roles": {}}
            for role in field.scale:
                lo, hi = RANGES[role]
                out_of_range = {}
                for i, v in enumerate(field.values[role]):
                    if v is not None and not lo <= v <= hi:
                        label = self.ph["labels"][i]
                        out_of_range[label] = out_of_range.get(label, 0) + 1
                row["roles"][role] = {"scale": field.scale[role], "resolution": field.step[role],
                                      "at_least_this_fine": not field.integer,
                                      "cross_check": field.cross.get(role, ""),
                                      "out_of_range": out_of_range,
                                      "change_rate": self._change_rate(field)}
            rows.append(row)
        return rows

    def _change_rate(self, field):
        rates = {}
        for label in ("unheated", "heated", "cool-down"):
            idx = self.idx(label)
            pairs = [(field.raw[a], field.raw[b]) for a, b in zip(idx, idx[1:])
                     if field.raw[a] is not None and field.raw[b] is not None]
            rates[label] = round(sum(1 for a, b in pairs if a != b) / len(pairs), 3) if pairs else None
        return rates

    # -- item 2: sensor groups, then pairs
    def _windows(self):
        return [w for w in (self.heat_win, self.cool_win if self.use_cool else []) if w]

    def _same_sensor(self, a, b, role):
        floor = FLOORS[role]
        seen = False
        for win in self._windows():
            pts_a = [(self.t[i], a.values[role][i]) for i in win if a.values[role][i] is not None]
            pts_b = [(self.t[i], b.values[role][i]) for i in win if b.values[role][i] is not None]
            fa, fb = linfit(pts_a), linfit(pts_b)
            slope = max(abs(fa[0]) if fa else 0.0, abs(fb[0]) if fb else 0.0)
            ages_a, ages_b = self.ages(a), self.ages(b)
            tol0 = max(floor, (a.step[role] or 0) + (b.step[role] or 0))
            for i in win:
                va, vb = a.values[role][i], b.values[role][i]
                if va is None or vb is None:
                    continue
                seen = True
                if abs(va - vb) > tol0 + slope * abs(ages_a[i] - ages_b[i]) + 1e-9:
                    return False
        return seen

    def groups(self, role):
        fields = self.candidates[role]
        parent = list(range(len(fields)))

        def find(x):
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x
        for i in range(len(fields)):
            for j in range(i + 1, len(fields)):
                if self._same_sensor(fields[i], fields[j], role):
                    parent[find(i)] = find(j)
        out = {}
        for i, field in enumerate(fields):
            out.setdefault(find(i), []).append(field)
        return list(out.values())

    def _score(self, t_field, h_field, const_t=None):
        num = den = 0.0
        wins = self._windows()
        if not wins:
            return None
        for win in wins:
            ah_pts, rh_pts = [], []
            for i in win:
                rh = h_field.values["rh"][i]
                temp = const_t if const_t is not None else t_field.values["temp"][i]
                if rh is None or temp is None:
                    continue
                ah_pts.append((self.t[i], ah(temp, rh)))
                rh_pts.append((self.t[i], rh))
            num += abs(fitted_change(ah_pts))
            den += abs(fitted_change(rh_pts))
        return num / den if den > 0 else float("inf")

    @staticmethod
    def _finest(pairs):
        return sorted(pairs, key=lambda p: (p[1].step["rh"] if p[1].step["rh"] is not None else 0.0,
                                            p[0].step["temp"] if p[0].step["temp"] is not None else 0.0,
                                            p[0].message != p[1].message, p[0].key, p[1].key))

    def _unheated_mean(self, field, role):
        vals = [field.values[role][i] for i in self.unheated if field.values[role][i] is not None] or \
            [v for v in field.values[role] if v is not None]
        return sum(vals) / len(vals) if vals else None

    def pairing(self):
        out = {"passed": False, "verdict": "", "groups": {}, "ranking": [], "null": None, "chosen": None,
               "cross_message": False}
        if self.ph["heat_start"] is None or not self.heat_win:
            out["verdict"] = "no heated phase in the file: the pairing cannot be judged"
            return out
        tgroups, hgroups = self.groups("temp"), self.groups("rh")
        out["groups"] = {"temp": [[f.key for f in g] for g in tgroups], "rh": [[f.key for f in g] for g in hgroups]}
        if not tgroups or not hgroups:
            out["verdict"] = "no temperature or no RH candidate"
            return out
        scored = []
        for ti, tg in enumerate(tgroups):
            for hi, hg in enumerate(hgroups):
                members = [(t, h) for t in tg for h in hg if t is not h]
                if not members:
                    continue                    # one field read in both roles is not a pair
                t_f, h_f = self._finest(members)[0]
                scored.append({"t": ti, "h": hi, "pair": (t_f, h_f), "score": self._score(t_f, h_f)})
        if not scored:
            out["verdict"] = "no temperature and RH fields to pair"
            return out
        scored.sort(key=lambda s: s["score"])
        out["ranking"] = [{"temperature": [f.key for f in tgroups[s["t"]]], "rh": [f.key for f in hgroups[s["h"]]],
                           "scored_on": [s["pair"][0].key, s["pair"][1].key],
                           "score": round(s["score"], 5) if math.isfinite(s["score"]) else None}
                          for s in scored]
        best = scored[0]
        t_f, h_f = best["pair"]
        const = self._unheated_mean(t_f, "temp")
        null = self._score(t_f, h_f, const_t=const)
        out["null"] = {"temperature_c": round(const, 2), "score": round(null, 5) if math.isfinite(null) else None}
        others = [s["score"] for s in scored[1:]]
        beats = (math.isfinite(best["score"]) and all(best["score"] * MARGIN <= o for o in others)
                 and best["score"] * MARGIN <= null)
        heated_rh = [h_f.values["rh"][i] for i in self.heated if h_f.values["rh"][i] is not None]
        fall = (heated_rh[0] - min(heated_rh)) if heated_rh else 0.0
        out["rh_fall"] = round(fall, 2)
        win_t, win_h = tgroups[best["t"]], hgroups[best["h"]]
        same = self._finest([(t, h) for t in win_t for h in win_h
                             if t.message == h.message and t is not h])
        if not beats:
            out["verdict"] = "no clear winner: the best group pair does not beat every competitor by 3x"
        elif fall < RH_FALL_MIN:
            out["verdict"] = "the winning RH fell %.1f points over the heated phase (needs %d)" % (fall, RH_FALL_MIN)
        elif not same:
            out["cross_message"] = True
            out["verdict"] = ("cross-message: the winning groups hold no same-message pair (%s with %s); the plan "
                              "never mixes sources (DRY-01 T26), so this does not pass" % (t_f.key, h_f.key))
        else:
            out["passed"] = True
            out["verdict"] = "passed"
        if same:
            t_c, h_c = same[0]
            out["chosen"] = {"temperature": t_c.key, "rh": h_c.key,
                             "source": "status" if t_c.message == "status" else "env",
                             "resolution_rh": h_c.step["rh"], "resolution_c": t_c.step["temp"]}
            self.chosen = (t_c, h_c, win_t, win_h)
        return out

    # -- items 3-7, on the chosen pair
    def chosen_analysis(self):
        r = self.result
        t_f, h_f, win_t, win_h = self.chosen

        def pts(idx, kind):
            out = []
            for i in idx:
                temp, rh = t_f.values["temp"][i], h_f.values["rh"][i]
                if temp is None or rh is None:
                    continue
                out.append((self.t[i], ah(temp, rh) if kind == "ah" else rh))
            return out
        tail = [i for i in self.heated if self.heated and self.t[self.heated[-1]] - self.t[i] < STEADY_TAIL_S]
        noise = {"unheated": {"ah": resid_sd(pts(self.unheated, "ah")), "rh": resid_sd(pts(self.unheated, "rh"))},
                 "last_12_heated_minutes": {"ah": resid_sd(pts(tail, "ah")), "rh": resid_sd(pts(tail, "rh"))}}
        sigma = max([v for v in (noise["unheated"]["ah"], noise["last_12_heated_minutes"]["ah"]) if v is not None]
                    or [0.0])
        noise["sigma"] = sigma
        r["noise"] = noise
        # Item 4: room AH.
        room_t = self._unheated_mean(t_f, "temp")
        room_rh = self._unheated_mean(h_f, "rh")
        room = {"temp_c": room_t, "rh": room_rh,
                "ah": ah(room_t, room_rh) if room_t is not None and room_rh is not None else None}
        if self.room_ref is not None:
            ref = ah(self.room_ref[0], self.room_ref[1])
            room["reference_ah"] = ref
            room["difference"] = None if room["ah"] is None else room["ah"] - ref
        r["room"] = room
        # Item 5: stuck check.
        r["stuck"] = self._stuck(t_f, h_f)
        # Item 6: min_samples.
        fine = sorted(win_h, key=lambda f: f.step["rh"] if f.step["rh"] is not None else 0.0)[0]
        hold = self._hold(fine)
        floor = propose_min_samples(hold)
        resid = linfit(pts(self.unheated, "ah"))
        r["min_samples"] = dict(floor, field=fine.key,
                                rho=lag1(resid[2]) if resid else None,
                                r1d=self._diffs(fine))
        q_rh = _step_for_line(h_f, "rh")
        q_c = _step_for_line(t_f, "temp")
        r["level_test"] = [level_samples(temp, room_t if room_t is not None else 25.0, sigma, q_rh, q_c)
                           for temp in PROFILES_C]
        # Item 7: the proposed line.
        chosen = r["pairing"]["chosen"]
        if not r["pairing"]["passed"]:
            r["proposed"] = None
        elif floor["min_samples"] is None:
            r["proposed"] = None
            self.notes.append("the RH reading did not change in the first 5 heated minutes: refresh cannot be "
                              "measured; leave humidity_reading None")
        elif not floor["reachable"]:
            r["proposed"] = None
            self.notes.append("min_samples %d: the falling test cannot resolve within the 1-hour trend window; "
                              "the ceiling rule cannot run. Time-only drying: leave humidity_reading None "
                              "(the gate closed)." % floor["min_samples"])
        else:
            r["proposed"] = ('humidity_reading=HumidityReading("%s", %s, %d, resolution_c=%s)'
                             % (chosen["source"], _num(q_rh), floor["min_samples"], _num(q_c)))

    def _diffs(self, field):
        vals = [field.raw[i] for i in self.unheated if field.raw[i] is not None]
        return lag1([b - a for a, b in zip(vals, vals[1:])])

    def _hold(self, field):
        idx = self.heat_win
        pairs = [(field.raw[a], field.raw[b]) for a, b in zip(idx, idx[1:])
                 if field.raw[a] is not None and field.raw[b] is not None]
        changes = sum(1 for a, b in pairs if a != b)
        if not changes:
            return float("inf")
        return len(pairs) / changes

    def _stuck(self, t_f, h_f):
        idx = [i for i in self.heated if t_f.values["temp"][i] is not None and h_f.values["rh"][i] is not None]
        if not idx:
            return {"result": "not reached", "detail": "no heated readings"}
        t0, rh0 = t_f.values["temp"][idx[0]], h_f.values["rh"][idx[0]]
        for i in idx:
            if t_f.values["temp"][i] >= t0 + HEAT_RISE_C - 1e-9:
                moved = abs(h_f.values["rh"][i] - rh0)
                return {"result": "pass" if moved >= STUCK_RH else "fail", "rh_moved": round(moved, 2),
                        "at_minute": round(self.t[i] / 60.0, 1)}
        return {"result": "not reached", "detail": "the temperature never rose %.0f C" % HEAT_RISE_C}


FLOAT_STEP_FLOOR = 0.001                    # a float field's step is "at least this fine": never print 0


def _num(value):
    text = "%g" % value
    return text if any(c in text for c in ".e") else text + ".0"


def _step_for_line(field, role):
    step = field.step.get(role)
    if step is None:
        return 1.0                              # one distinct value: the conservative whole step
    if not field.integer:
        return max(step, FLOAT_STEP_FLOOR)      # at least this fine
    return step


def _g(value):
    return "n/a" if value is None else "%.3g" % value


def propose_min_samples(hold):
    """`min_samples = max(10, ceil(10 * hold))`; above FLOOR_MAX the falling test cannot resolve."""
    if hold is None or not math.isfinite(hold):
        return {"hold": None, "min_samples": None, "reachable": False}
    value = max(10, int(math.ceil(10 * hold - 1e-9)))
    return {"hold": round(hold, 3), "min_samples": value, "reachable": value <= FLOOR_MAX}


def level_samples(temp_c, room_c, sigma, q_rh, q_c):
    """Information only: samples the levelling rule needs to call "level" at the measured noise."""
    rh_t = rh_at(temp_c, ah(room_c, LEVEL_RH))
    d = 1e-3
    a_rh = (ah(temp_c, rh_t + d) - ah(temp_c, rh_t)) / d
    a_t = (ah(temp_c + d, rh_t) - ah(temp_c, rh_t)) / d
    sigma_q = math.sqrt((a_rh * q_rh) ** 2 + (a_t * q_c) ** 2) / math.sqrt(12.0)
    sigma_eff = max(sigma or 0.0, sigma_q)
    dt = TICK_S / 3600.0
    n = 3
    while n < 100000 and 2 * sigma_eff / (dt * math.sqrt(n * (n * n - 1) / 12.0)) > AH_SLOPE_MAX / 2:
        n += 1
    cap = int(TREND_WINDOW_S / TICK_S)
    return {"temp_c": temp_c, "samples": n, "sigma_eff": sigma_eff, "decides": n <= cap,
            "text": ("level needs about %d samples at %d C" % (n, temp_c)
                     + ("" if n <= cap else "; above %d (the 1-hour trend window) the levelling rule cannot "
                        "decide, so the time fallback ends the plan" % cap))}


def analyse(records, room=None):
    return Report(records, room).run()


# ---------------------------------------------------------------- the text report
def render(result):
    out = []
    say = out.append
    say("H1 report: %s, firmware %s, %d samples, end: %s" % (result["unit"] or "unit", result["firmware"] or "?",
                                                             result["samples"], result["end_reason"] or "TRUNCATED"))
    ph = result["phases"]
    say("Phases: %d unheated, %d heated (from minute %s), %d cool-down samples"
        % (ph["unheated"], ph["heated"], ph["heat_start_minute"], ph["cool_down"]))
    for g in ph["glitches"]:
        if g["length"] == 1:
            say("  glitch: a lone non-heating sample at minute %s (n=%s) inside the heated phase"
                % (g["minute"], g["n"]))
        else:
            say("  glitch: %d non-heating samples from minute %s (n=%s) inside the heated phase"
                % (g["length"], g["minute"], g["n"]))
    say("")
    say("1. Fields")
    for row in result["fields"]:
        say("  %s: %s%s" % (row["field"], "/".join(row["wire_types"]),
                            " (%s)" % row["reread"] if row["reread"] else ""))
        for role, info in sorted(row["roles"].items()):
            res = info["resolution"]
            say("    as %s: scale 1/%d, resolution %s%s; %s" % (
                "temperature" if role == "temp" else "RH", info["scale"],
                "unknown" if res is None else _num(res), " (at least this fine)" if info["at_least_this_fine"] else "",
                info["cross_check"]))
            if info["out_of_range"]:
                say("      out of range: %s" % ", ".join("%d in %s" % (n, p) for p, n in sorted(info["out_of_range"].items())))
            say("      changes per sample: %s" % ", ".join("%s %s" % (p, v) for p, v in info["change_rate"].items()))
    pairing = result["pairing"]
    say("")
    say("2. Pairing: %s" % pairing["verdict"])
    for role, groups in sorted(pairing.get("groups", {}).items()):
        say("  %s groups: %s" % ("temperature" if role == "temp" else "RH", "; ".join(", ".join(g) for g in groups)))
    for row in pairing.get("ranking", []):
        say("  score %s  %s x %s (scored on %s)" % (row["score"], "+".join(row["temperature"]), "+".join(row["rh"]),
                                                    " / ".join(row["scored_on"])))
    if pairing.get("null"):
        say("  null competitor (constant %.1f C): score %s" % (pairing["null"]["temperature_c"], pairing["null"]["score"]))
    if pairing.get("chosen"):
        c = pairing["chosen"]
        say("  chosen: %s with %s (source %s)" % (c["temperature"], c["rh"], c["source"]))
    if "noise" in result:
        n = result["noise"]
        say("")
        say("3. Noise (AH g/m3): unheated %s, last 12 heated minutes %s; sigma %s" % (
            _g(n["unheated"]["ah"]), _g(n["last_12_heated_minutes"]["ah"]), _g(n["sigma"])))
        room = result["room"]
        say("4. Room: %.1f C, %.1f %%, AH %.2f g/m3" % (room["temp_c"], room["rh"], room["ah"]))
        if "reference_ah" in room:
            say("   reference hygrometer AH %.2f g/m3, difference %+.2f" % (room["reference_ah"], room["difference"]))
        st = result["stuck"]
        say("5. Stuck check: %s %s" % (st["result"], {k: v for k, v in st.items() if k != "result"}))
        ms = result["min_samples"]
        say("6. min_samples: hold %s on %s -> %s; rho %s, r1d %s (information)" % (
            "not measurable" if ms["hold"] is None else ms["hold"], ms["field"],
            "none" if ms["min_samples"] is None else ms["min_samples"], _g(ms["rho"]), _g(ms["r1d"])))
        for row in result["level_test"]:
            say("   " + row["text"])
        say("7. Proposed: %s" % (result["proposed"] or "none: leave humidity_reading None (the gate stays closed)"))
    for note in result["notes"]:
        say("Note: " + note)
    say("")
    say("H1 %s" % ("PASSED" if result["h1_passed"] else "NOT PASSED"))
    return "\n".join(out)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("file")
    parser.add_argument("--room", nargs=2, type=float, metavar=("T", "RH"),
                        help="the room's temperature and RH from another hygrometer")
    args = parser.parse_args(argv)
    result = analyse(load(args.file), tuple(args.room) if args.room else None)
    print(render(result))
    return 0 if result["h1_passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
