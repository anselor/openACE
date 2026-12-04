"""Humidity-controlled drying plans (DRY-01, docs/design/2026-12-01-humidity-drying.md).

Pure: the controller reads observations and returns actions; it sends nothing and does no I/O. The
Klipper host (klipper/extras/openace.py) feeds it the unit's dryer reading every tick and carries out
what it returns.
"""
import math
from typing import Any, Dict, List, Optional

from . import humidity as hum

MODES = ("until_dry", "keep_dry")
KINDS = ("full", "maintenance")
PHASES = ("drying", "settling", "keeping", "done", "stopped")


def _int(value, low=None, high=None):
    if isinstance(value, bool) or not isinstance(value, int):
        return False
    return (low is None or value >= low) and (high is None or value <= high)


def _num(value):
    return not isinstance(value, bool) and isinstance(value, (int, float)) and math.isfinite(value)


def plan_record_from(entry) -> Optional[Dict[str, Any]]:
    """A saved plan, checked; None when it is malformed (the plan is dropped, the document is not)."""
    if not isinstance(entry, dict):
        return None
    try:
        rec = {
            "mode": entry["mode"], "kind": entry.get("kind"), "temp_c": entry["temp_c"],
            "level_rh": entry["level_rh"], "room_temp_c": entry.get("room_temp_c"),
            "min_min": entry["min_min"], "max_min": entry["max_min"], "phase": entry["phase"],
            "reason": entry.get("reason", ""), "peak_seen": bool(entry.get("peak_seen", False)),
            "unit_identity": entry.get("unit_identity"), "slot_families": entry.get("slot_families", []),
            "boot_id": entry.get("boot_id", ""), "elapsed_s": entry["elapsed_s"],
            "saved_boottime": entry.get("saved_boottime", 0.0),
            "heat_episodes": entry.get("heat_episodes", []),
            "episode_start_s": entry.get("episode_start_s", 0),
            "reference_rh": entry.get("reference_rh"),
            "cap_days": entry.get("cap_days", []), "cap_alerted": bool(entry.get("cap_alerted", False)),
            "orphan_run": entry.get("orphan_run"),
        }
    except (KeyError, TypeError):
        return None
    ok = (rec["mode"] in MODES and rec["kind"] in KINDS + (None,) and rec["phase"] in PHASES
          and _int(rec["temp_c"], 15, 65) and _int(rec["level_rh"], 5, 60)
          and (rec["room_temp_c"] is None or _num(rec["room_temp_c"]))
          and _int(rec["min_min"], 1) and _int(rec["max_min"], rec["min_min"] if _int(rec["min_min"]) else 1)
          and isinstance(rec["reason"], str)
          and (rec["unit_identity"] is None or isinstance(rec["unit_identity"], str))
          and isinstance(rec["slot_families"], list) and all(isinstance(f, str) for f in rec["slot_families"])
          and isinstance(rec["boot_id"], str) and _int(rec["elapsed_s"], 0) and _num(rec["saved_boottime"])
          and isinstance(rec["heat_episodes"], list)
          and all(isinstance(p, list) and len(p) == 2 and _int(p[0], 0) and _int(p[1], 0) and p[1] >= p[0]
                  for p in rec["heat_episodes"])
          and _int(rec["episode_start_s"], 0)
          and (rec["reference_rh"] is None or _int(rec["reference_rh"], 0, 100))
          and isinstance(rec["cap_days"], list) and all(_int(d, 0) for d in rec["cap_days"])
          and (rec["orphan_run"] is None or (isinstance(rec["orphan_run"], list) and len(rec["orphan_run"]) == 2
                                              and _int(rec["orphan_run"][0], 15, 65)
                                              and _int(rec["orphan_run"][1], 0))))
    if not ok:
        return None
    rec["slot_families"] = list(rec["slot_families"])
    rec["heat_episodes"] = [list(p) for p in rec["heat_episodes"]]
    rec["cap_days"] = list(rec["cap_days"])
    if rec["orphan_run"] is not None:
        rec["orphan_run"] = list(rec["orphan_run"])
    return rec


def drying_state_from(records) -> Dict[str, Any]:
    """The saved `drying` section: {"profiles": user profiles, "plans": unit -> plan}. Malformed parts
    are dropped; an absent or malformed section is empty."""
    from .drying import user_profiles_from
    if not isinstance(records, dict):
        return {}
    plans = {}
    raw = records.get("plans")
    if isinstance(raw, dict):
        for unit_id, entry in sorted(raw.items(), key=lambda item: str(item[0])):
            rec = plan_record_from(entry)
            if isinstance(unit_id, str) and rec is not None:
                plans[unit_id] = rec
    return {"profiles": user_profiles_from(records.get("profiles")), "plans": plans}


# ---------------------------------------------------------------------------------------------------
# Constants. (H*) marks a placeholder until that hardware run (§6) has been done; none is a printer.cfg
# option (zero-config ACE management).
TICK_S = 20                 # the host ticks every plan this often
RUN_MIN = 120               # one unit timer of a full dry (H5/H9)
MAINT_MIN = 60              # a maintenance dry: one 1-hour heat
OFF_MIN = 60                # heater off this long before a box counts as settled (H3)
SETTLE_MIN = 30             # the box must stay below the ceiling this long (H2)
AH_SLOPE_MAX = 0.2          # g/m3 per hour: "levelled off" (H2/H4)
VENT_STEPS = 3              # a vent: an AH drop of this many reading steps within 5 min (H9)
TREND_WINDOW_S = 3600       # the trend is fitted over at most this much of the latest readings (H2)
STEADY_C = 2.0              # temperature steady: within this over the last 10 min (H2)
STEADY_S = 600
SETTLED_FALL_C = 1.0        # settled: falling by less than this in 10 min
BAND_RH = 5                 # maintenance when within this many points of the level
MIN_SAMPLES = 20            # used only when no H1 outcome gives one
MISSING_S = 300             # a reading missing this long is "missing"
START_ACK_S = 60            # a start must show starting/keeping at its target within this
HEAT_CHECK_S = 900          # ... and the box must have warmed HEAT_RISE_C within this
HEAT_RISE_C = 5.0
NEAR_TARGET_C = 5.0
SAG_C = 8.0                 # holding but this far below target ...
SAG_S = 600                 # ... for this long is a mismatch
STUCK_OFF_S = 600           # a start after the heater was off this long is a forced temperature step
STUCK_RH = 2.0
RETRIGGER_S = 600           # Keep dry: at or above the reference this long re-dries
KEEP_CAP_S = 8 * 3600       # Keep dry heats at most this much per rolling 24 h (owner)
DAY_S = 24 * 3600
CAP_ALERT_DAYS = 3
SAVE_EVERY_S = 600          # elapsed time is saved at least this often while heating
CUT_STOP_S = 60             # a cut-short stop not confirmed in this long is sent once more
END_STOP_S = 600            # an end-of-plan stop must be confirmed within this (each of two tries)
NEAR_ROOM_C = 3.0
ADOPT_SLACK_MIN = 5
RUNOUT_SLACK_S = 120        # a stop this close to the run's end is its run-out, not an early stop
WHOLE_STEP_ROOM_MAX = 3.0   # whole-% data: the ceiling rule needs one step <= this many room points
REACH_S = 45 * 60          # a heater that has not come within SAG_C of its target this long after a
                            # start is too weak to dry: the plan stops (owner rule, §1.10) (H*)
FAULT_READS = 2             # a non-latched fault signal counts when read on this many ticks ...
FAULT_WINDOW = 3            # ... of the last this many (so an alternating signal still counts)
RESYNC_WAIT_S = 600         # a resume waits this long for the unit's identity and slot presence, then stops
MAX_REFUSALS = 3            # "dryer is active" refusals adopted before a start is verified; one more is a fault
EARLY_STOP_READS = 2        # consecutive `stop` reads before a run's end that count as "stopped early"
# A unit that disconnects ends its plan (owner decision 9, 2026-12-01: "Once USB disconnects you can't
# communicate with the [ACE] any more"). False would pause the plan instead (reason "unit disconnected")
# and resync it on reconnect (§5); kept as one switch.
DISCONNECT_STOPS_PLAN = True
NEW_UNIT = "a different unit is connected"
COOLER = "a cooler spool was added"
ACTIVE_REFUSAL = "dryer is active"


class Observation:
    """One tick's view of a unit, built by the host. `now` is plan-clock seconds."""
    __slots__ = ("now", "connected", "state", "target_c", "remaining_min", "duration_min", "temp_c", "rh",
                 "allowed_c", "feeding", "identity", "families", "settled", "room_c", "settled_rh",
                 "dryer_abnormal", "unit_fault")

    def __init__(self, **kw):
        for name in self.__slots__:
            setattr(self, name, kw.get(name))


class SettleTracker:
    """Per unit, in memory only: is the box settled at room temperature (§1, R1)? The heater must have
    read `stop` for OFF_MIN and the box must be falling by less than 1 C in 10 min. `room` is the lowest
    settled temperature seen since the heater last ran; `rh` the latest settled raw reading. A Klipper
    start has no history, so it counts as not settled for OFF_MIN."""

    def __init__(self):
        self.off_since = None
        self.temps = []
        self.settled = False
        self.room = None
        self.rh = None

    def observe(self, clock, state, temp, rh):
        if state in ("starting", "keeping", "stopping"):
            self.off_since, self.temps, self.settled, self.rh = None, [], False, None
            if state != "stopping":
                self.room = None
            return
        if state != "stop" or temp is None:
            self.settled = False
            return
        if self.off_since is None:
            self.off_since = clock
        self.temps.append((clock, float(temp)))
        self.temps = [s for s in self.temps if clock - s[0] <= STEADY_S + TICK_S]
        old = [s for s in self.temps if clock - s[0] >= STEADY_S - 1]
        self.settled = bool(clock - self.off_since >= OFF_MIN * 60 and old
                            and old[-1][1] - float(temp) < SETTLED_FALL_C)
        if self.settled:
            self.room = float(temp) if self.room is None else min(self.room, float(temp))
            self.rh = rh if rh is not None and rh > 0 else None


def _ceil_min(seconds):
    return max(1, int(math.ceil(seconds / 60.0 - 1e-9)))


class Plan:
    """One unit's humidity-drying plan (§1). Saved fields are the record (`record()`); the rest is
    in-memory working state rebuilt after a restart by the resync on the first connected tick."""

    def __init__(self, record, boot_id, boottime, resumed):
        self.__dict__.update(record)
        self.label = "the unit"
        self.reading = None                 # H1 outcome (drivers.profiles.HumidityReading) or None
        # Plan clock (§4): elapsed = anchor_elapsed + (boot clock - anchor_bt); a new boot rebases.
        if record.get("boot_id") == boot_id:
            self._anchor = (record["elapsed_s"], record.get("saved_boottime", boottime))
            self._rebooted = False
        else:
            self._anchor = (record["elapsed_s"], boottime)
            self._rebooted = bool(record.get("boot_id"))
        self.boot_id = boot_id
        self._resync = self.phase not in ("done", "stopped")
        self._resumed = resumed
        self._fresh = not resumed
        self._reset_episode_work()
        self._open = None                   # the heating episode in progress, [start, last]
        self._last_saved = None
        self._last_save_s = None
        self._saved_episodes = []
        self._alerts = []
        self._status = None
        self._mismatches = 0
        self._pending = None                # None | "cut" | "end"
        self._stop = None
        self._finish_after = None
        self._result = None
        self._missing_since = None
        self._seen_connected = False        # this plan has seen its unit connected (a later loss is a disconnect)
        self.__dict__.setdefault("orphan_run", None)   # [temp_c, end_s]: a run the unit may still be running
        self._orphan_stop = None            # the stop sent for it: {"at", "tries", "reads"}
        self._refusals = 0                  # "dryer is active" refusals since the last verified start
        self._early_reads = 0               # consecutive early `stop` reads in the current run
        self._abnormal_reads = []           # the last FAULT_WINDOW ticks: an unrecognised dryer status read?
        self._fault_reads = []              # the last FAULT_WINDOW ticks: the unit's own fault read?
        self._wait_since = None             # a resume waiting for identity / presence since (plan clock)
        self._retrigger_since = None
        self._prev_reason = None
        self._heater_off_at = None
        self._commanded = None
        self._ever_started = False
        self._stage = "keeping" if self.phase == "keeping" else "drying"

    # -- creation ------------------------------------------------------------------------------------
    @classmethod
    def new(cls, mode, temp_c, level_rh, min_min, max_min, identity, families, boot_id, boottime):
        record = {"mode": mode, "kind": None, "temp_c": int(temp_c), "level_rh": int(level_rh),
                  "room_temp_c": None, "min_min": int(min_min), "max_min": int(max_min), "phase": "drying",
                  "reason": "", "peak_seen": False, "unit_identity": identity,
                  "slot_families": sorted(set(families)), "boot_id": boot_id, "elapsed_s": 0,
                  "saved_boottime": boottime, "heat_episodes": [], "episode_start_s": 0,
                  "reference_rh": None, "cap_days": [], "cap_alerted": False, "orphan_run": None}
        return cls(record, boot_id, boottime, resumed=False)

    @classmethod
    def from_record(cls, record, boot_id, boottime):
        return cls(dict(record), boot_id, boottime, resumed=True)

    def now(self, boottime):
        return max(0, int(self._anchor[0] + (boottime - self._anchor[1])))

    def record(self, boottime):
        now = self.now(boottime)
        episodes = [list(p) for p in self.heat_episodes]
        if self._open is not None:
            episodes.append([self._open[0], max(self._open[0], now)])
        return {"mode": self.mode, "kind": self.kind, "temp_c": self.temp_c, "level_rh": self.level_rh,
                "room_temp_c": None if self.room_temp_c is None else round(float(self.room_temp_c), 1),
                "min_min": self.min_min, "max_min": self.max_min, "phase": self.phase, "reason": self.reason,
                "peak_seen": bool(self.peak_seen), "unit_identity": self.unit_identity,
                "slot_families": list(self.slot_families), "boot_id": self.boot_id, "elapsed_s": now,
                "saved_boottime": round(float(boottime), 3), "heat_episodes": episodes,
                "episode_start_s": int(self.episode_start_s), "reference_rh": self.reference_rh,
                "cap_days": list(self.cap_days), "cap_alerted": bool(self.cap_alerted),
                "orphan_run": None if self.orphan_run is None else list(self.orphan_run)}

    def save_due(self, boottime):
        """A save is skipped when nothing in the plan has changed; elapsed time alone is saved at
        least every SAVE_EVERY_S while heating (§4)."""
        rec = self.record(boottime)
        steady = {k: v for k, v in rec.items() if k not in ("elapsed_s", "saved_boottime", "heat_episodes")}
        if self._last_saved is None or steady != self._last_saved:
            return True
        if self.heating and rec["elapsed_s"] - (self._last_save_s or 0) >= SAVE_EVERY_S:
            return True
        return [p for p in rec["heat_episodes"] if self._open is None or p[0] != self._open[0]] \
            != [p for p in self._saved_episodes if self._open is None or p[0] != self._open[0]]

    def saved(self, boottime):
        rec = self.record(boottime)
        self._last_saved = {k: v for k, v in rec.items()
                            if k not in ("elapsed_s", "saved_boottime", "heat_episodes")}
        self._saved_episodes = rec["heat_episodes"]
        self._last_save_s = rec["elapsed_s"]

    @property
    def heating(self):
        return self._run is not None or self._pending == "cut"

    @property
    def cutting(self):
        """A cut-short stop is in flight: the host holds the unit's in-flight flag meanwhile (§2)."""
        return self._pending == "cut"

    @property
    def active(self):
        return self.phase not in ("done", "stopped")

    # -- ending from outside ------------------------------------------------------------------------
    def end(self, reason, phase="stopped"):
        """Replaced, stopped by a person, a printer shutdown, an internal error: the plan ends now. The
        host decides what (if anything) to send."""
        self._close_episode(None)
        self.phase, self.reason, self.kind = phase, reason, None
        self._run, self._pending, self._resync = None, None, False
        self._status = None

    def on_result(self, kind, ok, reason="", unanswered=False):
        """What became of a command the host sent for this plan. `unanswered`: it may have gone out but
        no answer came (the driver's "unknown", a lost acknowledgement): not a refusal. Reading the unit
        decides instead (the START_ACK_S verification), and a start that is not seen running is stopped."""
        if unanswered:
            return
        self._result = (kind, bool(ok), str(reason or ""))

    # -- working state -------------------------------------------------------------------------------
    def _reset_episode_work(self):
        self._run = None
        self._samples = []          # (now, ah) since the start or the last vent
        self._temps = []            # (now, temp) of the last STEADY_S
        self._peak = None
        self._first_ah = None
        self._falling = False
        self._window = None
        self._stuck = None
        self._trend = "unknown"
        self._ah_now = None
        self._sag_since = None

    # -- the tick ------------------------------------------------------------------------------------
    def tick(self, o):
        acts = []
        if not self.active:
            return self._left_behind(o) if self.orphan_run is not None else acts
        if not o.connected:
            if DISCONNECT_STOPS_PLAN and self._seen_connected:
                # Owner rule (§1.10, §8 decision 9): a lost unit is a fault. Nothing can be sent; the run
                # it was given may go on until its own timer ends, so it is remembered and stopped once
                # the unit is back (`_left_behind`).
                if self._run is not None:
                    self.orphan_run = [int(self._run["temp"]),
                                       int(self._run["started"] + self._run["minutes"] * 60)]
                elif self._pending in ("cut", "end") and self._stop and self._stop.get("leaves"):
                    # A stop in flight and not confirmed: the run it was stopping may still be going.
                    self.orphan_run = list(self._stop["leaves"])
                return self._finish_failure("unit disconnected", "%s lost its connection, so drying has "
                                            "stopped; its dryer switches itself off within %d hours. Start "
                                            "drying again once it is back." % (self.label, RUN_MIN // 60),
                                            o, send_stop=False)
            if self.reason != "unit disconnected":
                self._prev_reason = self.reason
                self.reason = "unit disconnected"
                self._resync = True
                self._fresh = False
            self._result = None
            self._status = None
            return acts
        self._seen_connected = True
        if self.reason == "unit disconnected":
            self.reason = self._prev_reason or ""
        # Owner decision 7 (§1.10): no drying with a fault, error or warning. Each ends the plan at once;
        # a stopped plan is never resumed.
        if o.state in ("ptc_error", "ntc_error"):
            return self._finish_failure("dryer fault", "%s's dryer reports a heater fault; it needs a power cycle."
                                        % self.label, o, send_stop=False)
        # Not latched, and one undecodable frame or one refused status request is transport noise:
        # these count when read on FAULT_READS of the last FAULT_WINDOW ticks.
        self._abnormal_reads = (self._abnormal_reads + [bool(o.dryer_abnormal)])[-FAULT_WINDOW:]
        self._fault_reads = (self._fault_reads + [bool(o.unit_fault)])[-FAULT_WINDOW:]
        if sum(self._abnormal_reads) >= FAULT_READS:
            return self._finish_failure("dryer status not recognised", "%s's dryer reports a status openACE "
                                        "does not recognise, so drying has stopped. Check the unit, then start "
                                        "drying again." % self.label, o, send_stop=True)
        if sum(self._fault_reads) >= FAULT_READS:
            return self._finish_failure("unit error", "%s reports an error (%s), so drying has stopped. Start "
                                        "drying again once it is cleared." % (self.label, o.unit_fault),
                                        o, send_stop=True)
        if o.dryer_abnormal or o.unit_fault:
            return acts                     # one read of a fault signal: decide nothing, start nothing
        if o.state == "unknown" or o.state is None:
            return acts                     # no fresh reading: decide nothing
        if self._resync:
            if o.identity is None or o.families is None:
                # Which unit this is, or what its slots hold, is not read yet: wait, but not for ever.
                if self._wait_since is None:
                    self._wait_since = o.now
                if o.now - self._wait_since < RESYNC_WAIT_S:
                    return acts
                return self._finish_failure("unit could not be read", "%s could not be read (which unit it "
                                            "is, or what its slots hold) for %d minutes, so drying has "
                                            "stopped. Check it, then start drying again."
                                            % (self.label, RESYNC_WAIT_S // 60), o,
                                            send_stop=o.state in ("starting", "keeping"))
            self._wait_since = None
            return self._do_resync(o)
        lost = self._read(o)
        if lost is not None:
            return self._finish_failure(lost[0], lost[1], o, send_stop=o.state in ("starting", "keeping"))
        if self._open is not None:
            self._open[1] = max(self._open[1], o.now)
        if self._pending == "end":
            acts += self._end_step(o)
        elif self._pending == "cut":
            acts += self._cut_step(o)
        elif self._stage == "keeping":
            acts += self._keeping(o)
        else:
            acts += self._drying(o)
        self._result = None
        self._status = None
        if self._alerts:
            acts = [("alert", text) for text in self._alerts] + acts
            self._alerts = []
        return acts

    # -- readings ------------------------------------------------------------------------------------
    def _resolutions(self):
        """(RH step %, temperature step C); whole numbers when H1 has not said otherwise."""
        if self.reading is None:
            return 1.0, 1.0
        return self.reading.resolution_rh, getattr(self.reading, "resolution_c", 1.0)

    def _step_ah(self, temp, rh):
        """One reading step in AH at (temp, rh): one RH step plus one temperature step (DRY-02 §2)."""
        q_rh, q_c = self._resolutions()
        base = hum.ah(temp, rh)
        return (hum.ah(temp, rh + q_rh) - base) + (hum.ah(temp + q_c, rh) - base)

    def _read(self, o):
        rh = o.rh if (o.rh is not None and o.rh > 0) else None
        temp = o.temp_c
        if temp is not None:
            self._temps.append((o.now, float(temp)))
            self._temps = [s for s in self._temps if o.now - s[0] <= STEADY_S + TICK_S]
        if rh is None or temp is None:
            if self._missing_since is None:
                self._missing_since = o.now
            self._ah_now = None
            if o.now - self._missing_since > MISSING_S:
                # Owner rule (§1.7, §1.10): no heating by time only; the plan stops.
                return ("no humidity reading", "%s's humidity reading is missing, so drying has stopped. "
                        "Check the unit, then start drying again." % self.label)
            return None
        self._missing_since = None
        ah = hum.ah(float(temp), float(rh))
        self._ah_now = ah
        if self._stage != "drying" or self._run is None:
            return None
        if self._stuck is not None:
            rh0, t0 = self._stuck
            if temp >= t0 + HEAT_RISE_C:
                self._stuck = None
                if abs(rh - rh0) < STUCK_RH:
                    return ("humidity reading not changing", "%s's humidity reading is not changing, so drying "
                            "has stopped. Check the unit, then start drying again." % self.label)
        self._samples.append((o.now, ah))
        self._samples = [s for s in self._samples if o.now - s[0] <= TREND_WINDOW_S]
        if self._first_ah is None:
            self._first_ah = ah
        self._peak = ah if self._peak is None else max(self._peak, ah)
        step = self._step_ah(float(temp), float(rh))
        if hum.vent(self._samples, step, VENT_STEPS):
            self._samples = self._samples[-1:]
            self._window = o.now if self._window is not None else None
        n = self.reading.min_samples if self.reading is not None else MIN_SAMPLES
        self._trend = hum.trend(self._samples, n, AH_SLOPE_MAX, step) if self.reading is not None else "unknown"
        if not self._falling and self._steady() and len(self._samples) >= n:
            fitted = hum.fit(self._samples)
            if fitted is not None:
                slope, se = fitted
                never_rose = self._peak - self._first_ah <= step
                if slope + 2 * se < 0 or (never_rose and slope + 2 * se < AH_SLOPE_MAX):
                    self._falling = True
                    self.peak_seen = True
        return None

    def _steady(self):
        if not self._temps or self._temps[-1][0] - self._temps[0][0] < STEADY_S - TICK_S:
            return False
        values = [t for _, t in self._temps]
        return max(values) - min(values) <= STEADY_C

    def _gated(self):
        """True when the H1 gate keeps this plan on its time fallback (§1.4): H1 not passed, or the
        readings too coarse at the plan's ceiling point (DRY-02 §2).

        Evaluated once per plan, never from a reading: at the set temperature `T`, the RH the ceiling
        air reads there, `rh_T = rh_at(T, ah(room, level))`; the combined step (one RH step plus one
        temperature step) there, in room points, gates above WHOLE_STEP_ROOM_MAX. It changes only with
        the plan's own settings, H1's outcome and `room_temp_c`, so the box's AH never moves it (no
        settle-window reset); a print cap only lowers the temperature, which makes the step finer, so
        the answer at the set temperature stays conservative."""
        key = (self.reading, self.temp_c, self.level_rh, self.room_temp_c)
        cached = self.__dict__.get("_gate_cache")
        if cached is not None and cached[0] == key:
            return cached[1]
        gated = self._gate_at_ceiling()
        self._gate_cache = (key, gated)
        return gated

    def _gate_at_ceiling(self):
        if self.reading is None:
            return True
        q_rh, q_c = self._resolutions()
        if q_rh < 1.0 and q_c < 1.0:
            return False
        temp = float(self.temp_c)
        room = float(self.room_temp_c) if self.room_temp_c is not None else 25.0
        rh_t = hum.rh_at(temp, hum.ah(room, self.level_rh))
        return hum.rh_at(room, self._step_ah(temp, rh_t)) > WHOLE_STEP_ROOM_MAX

    def _ceiling(self):
        """The AH ceiling, or None when the rule is off: room temperature unknown (warm start) or the
        H1 gate (§1.4)."""
        if self.room_temp_c is None or self._gated():
            return None
        return hum.ah(self.room_temp_c, self.level_rh)

    def _below_level(self):
        ceiling = self._ceiling()
        return ceiling is not None and self._ah_now is not None and self._ah_now <= ceiling

    # -- drying --------------------------------------------------------------------------------------
    def _elapsed_episode(self, o):
        return o.now - self.episode_start_s

    def _time_only(self):
        return self._gated()

    def _drying(self, o):
        acts = []
        self._commanded = min(self.temp_c, int(o.allowed_c)) if o.allowed_c is not None else self.temp_c
        if self._commanded < self.temp_c:
            if self.reason in ("", "resumed after the printer restarted"):
                self.reason = "capped while printing"
        elif self.reason == "capped while printing":
            self.reason = ""
        if self._run is not None:
            acts += self._watch_run(o)
            if self._pending is not None or not self.active:
                return acts
        # The end conditions, in order (§1.4-1.7, §1.6 cap). A time limit that falls within the last
        # moments of a run waits for that run to run out by itself: no stop is needed then.
        elapsed = self._elapsed_episode(o)
        run_end = (self._run["started"] + self._run["minutes"] * 60) if self._run is not None else None

        def due(limit_s):
            if self._run is None:
                return elapsed >= limit_s - RUNOUT_SLACK_S
            return elapsed >= limit_s and run_end - o.now > RUNOUT_SLACK_S
        finish = None
        if self.mode == "keep_dry" and self._heat_used(o.now) >= KEEP_CAP_S:
            finish = ("keep_cap", "daily heating limit reached")
        elif due(self.max_min * 60):
            finish = ("other", "maximum time reached")
        elif self._window is not None and o.now - self._window >= SETTLE_MIN * 60 and self._below_level():
            finish = ("ceiling", "")
        elif self.kind == "full" and due(self.min_min * 60):
            if self._gated() or self._trend == "unknown":
                finish = ("other", "humidity too coarse to judge; dried for the set time")
            elif self._trend == "level" and self._steady():
                finish = ("other", "levelled off above the selected level")
        if finish is None and self._run is None and self.kind == "maintenance":
            # The maintenance hour ran out: below the level ends it, otherwise it becomes a full dry
            # without a pause.
            if self._below_level():
                finish = ("ceiling", "")
            else:
                self.kind = "full"
        if finish is not None:
            return acts + self._finish(finish[0], finish[1], o)
        # The settle window (§1.4): only once the trend has turned and the temperature is steady.
        ceiling = self._ceiling()
        if ceiling is not None and self._falling and self._steady() and self._ah_now is not None:
            if self._ah_now <= ceiling:
                if self._window is None:
                    self._window = o.now
            else:
                self._window = None
        if self._run is None:
            acts += self._start_run(o)
        elif self._run["temp"] > self._commanded and self._run.get("verified"):
            acts += self._send_cut(o)
        self.phase = "settling" if self._window is not None else "drying"
        return acts

    def _run_minutes(self, o):
        if self.kind == "maintenance":
            return MAINT_MIN
        bound = self.min_min if (self._time_only() and self.mode == "until_dry") else self.max_min
        left = bound * 60 - self._elapsed_episode(o)
        return max(1, min(RUN_MIN, _ceil_min(left)))

    def _start_run(self, o):
        if o.state != "stop":
            if o.state in ("starting", "keeping"):
                return self._adopt_or_cut(o)
            return []                           # stopping: wait for stop
        forced = not self._ever_started or (self._heater_off_at is not None
                                            and o.now - self._heater_off_at > STUCK_OFF_S)
        if forced and o.rh is not None and o.rh > 0 and o.temp_c is not None:
            self._stuck = (o.rh, o.temp_c)
        minutes = self._run_minutes(o)
        self._run = {"started": o.now, "temp": self._commanded, "minutes": minutes, "verified": False,
                     "pre_temp": o.temp_c, "heat_ok": False, "sent": True}
        self._ever_started = True
        self._heater_off_at = None
        self._early_reads = 0
        self._result = None             # the heating episode opens when this start is verified
        return [("save",), ("start", self._commanded, minutes)]

    def _watch_run(self, o):
        """Start verification, run-out, early stop, sag, a heater too weak to reach its target, refusals
        (§1.2, §1.3). Every failed check ends the plan `stopped` (owner rule, §1.10): no restart."""
        run = self._run
        res = self._result
        if res is not None and res[0] == "start" and not res[1]:
            if ACTIVE_REFUSAL in res[2] and o.state in ("starting", "keeping") \
                    and self._refusals < MAX_REFUSALS - 1:
                # The unit is running already (a race with another start): adopt it as in §4, or cut
                # it back. Bounded: a unit that keeps refusing is a fault.
                self._refusals += 1
                self._run = None
                return self._adopt_or_cut(o)
            # Refused for any other reason, or "active" while the unit does not read running (the
            # driver also says so for an incomplete status): the dryer did not start.
            return self._finish_failure("dryer did not start", "%s's dryer did not start (%s); it may need a "
                                        "power cycle." % (self.label, res[2] or "refused"), o, send_stop=False)
        age = o.now - run["started"]
        running = o.state in ("starting", "keeping")
        if not run["verified"]:
            if running and o.target_c is not None and abs(o.target_c - run["temp"]) < 1:
                run["verified"] = True
                run["verified_at"] = o.now
                self._refusals = 0
                if self._open is None:
                    self._open = [run["started"], o.now]   # heating is counted from a verified start only
            elif age >= START_ACK_S:
                return self._finish_failure("dryer did not start", "%s's dryer did not start (it reads %s); it "
                                            "may need a power cycle." % (self.label, o.state), o,
                                            send_stop=running)
            else:
                return []
        if not run["heat_ok"]:
            pre = run["pre_temp"]
            if pre is None or pre >= run["temp"] - NEAR_TARGET_C or (o.temp_c is not None
                                                                     and o.temp_c >= pre + HEAT_RISE_C):
                run["heat_ok"] = True
            elif age >= HEAT_CHECK_S:
                return self._finish_failure("dryer did not heat", "%s's dryer did not heat (%s after %d minutes); "
                                            "it may need a power cycle." % (self.label, self._deg(o.temp_c),
                                                                             age // 60), o, send_stop=running)
        if o.state == "stop":
            if age >= run["minutes"] * 60 - RUNOUT_SLACK_S:
                self._run = None                # its own timer ran out: the next run starts now
                self._heater_off_at = o.now
                self._early_reads = 0
                return []
            # A dropped dryer block reads as one `stop`: only consecutive reads are an early stop.
            self._early_reads += 1
            if self._early_reads < EARLY_STOP_READS:
                return []
            return self._finish_failure("dryer stopped early", "%s's dryer stopped before its time, so drying "
                                        "has stopped; it may need a power cycle." % self.label, o,
                                        send_stop=False)
        self._early_reads = 0
        if o.temp_c is not None and o.target_c is not None and o.temp_c >= o.target_c - SAG_C:
            run["reached"] = True               # sag is judged only once the box has reached its target
        if not run.get("reached") and o.now - run.get("verified_at", run["started"]) >= REACH_S:
            return self._finish_failure("dryer not reaching its temperature", "%s's dryer is not reaching its "
                                        "temperature (%s for %s after %d minutes); it may need a power cycle."
                                        % (self.label, self._deg(o.temp_c), self._deg(o.target_c),
                                           REACH_S // 60), o, send_stop=running)
        if o.state == "keeping" and run.get("reached") and o.temp_c is not None and o.target_c is not None \
                and o.temp_c < o.target_c - SAG_C:
            if self._sag_since is None:
                self._sag_since = o.now
            elif o.now - self._sag_since >= SAG_S:
                self._sag_since = None
                return self._finish_failure("dryer not holding its temperature", "%s's dryer is not holding its "
                                            "temperature (%s for %s); it may need a power cycle."
                                            % (self.label, self._deg(o.temp_c), self._deg(o.target_c)), o,
                                            send_stop=True)
        else:
            self._sag_since = None
        return []

    @staticmethod
    def _deg(value):
        return "%d °C" % int(round(value)) if value is not None else "no reading"

    def _adopt_or_cut(self, o):
        """The unit is running: adopt it when it is at the plan's temperature with no more than one run
        left, otherwise cut it back (one stop; the next run starts on stop) (§4)."""
        left = o.remaining_min
        if o.target_c is not None and abs(o.target_c - self._commanded) < 1 and left is not None \
                and left <= RUN_MIN + ADOPT_SLACK_MIN:
            duration = o.duration_min if o.duration_min is not None else left
            ran = max(0.0, duration - left)
            self._run = {"started": o.now - int(ran * 60), "temp": int(round(o.target_c)),
                         "minutes": int(math.ceil(duration)), "verified": True, "pre_temp": None,
                         "heat_ok": True, "sent": False, "verified_at": o.now}
            self._ever_started = True
            if self._open is None:
                # The unit's own count of what it ran (a host-only reboot or a Klipper restart: it kept
                # heating), never overlapping heating already saved (§4, T41).
                floor = max([0] + [e for _, e in self.heat_episodes])
                self._open = [min(o.now, max(floor, o.now - int(ran * 60))), o.now]
            self._rebooted = False
            return []
        return self._send_cut(o)

    def _running(self, o):
        """[temp_c, end_s] of the run the unit is on now: the plan's own run, else what the unit reads;
        None when it is not running. Kept by a stop in flight until that stop is confirmed (§5)."""
        if self._run is not None:
            return [int(self._run["temp"]), int(self._run["started"] + self._run["minutes"] * 60)]
        if o.state in ("starting", "keeping") and _num(o.target_c) and 15 <= round(o.target_c) <= 65:
            left = o.remaining_min if _num(o.remaining_min) and o.remaining_min >= 0 else RUN_MIN
            return [int(round(o.target_c)), int(o.now + math.ceil(left) * 60)]
        return None                     # (a target outside 15-65 C would not load from the saved record)

    def _send_cut(self, o):
        self._pending = "cut"
        self._stop = {"at": o.now, "tries": 1, "reads": 0, "rounds": 0, "leaves": self._running(o)}
        self._run = None
        return [("stop",)]

    def _cut_step(self, o):
        """Waiting for a cut-short stop: two consecutive `stop` reads, then the next run (§2)."""
        st = self._stop
        st["reads"] = st["reads"] + 1 if o.state == "stop" else 0
        if st["reads"] >= 2:
            self._pending, self._stop = None, None
            if self._stage == "keeping" or not self.active:
                return []
            self._commanded = min(self.temp_c, int(o.allowed_c)) if o.allowed_c is not None else self.temp_c
            return self._start_run(o)
        if o.now - st["at"] >= CUT_STOP_S:
            if st["tries"] < 2:
                st["tries"] += 1
                st["at"] = o.now
                return [("stop",)]
            self._mismatches += 1
            if self._mismatches >= 2:
                return self._finish_failure("dryer did not stop", "%s's dryer did not stop to change its "
                                            "temperature; it switches itself off within %d minutes."
                                            % (self.label, self._minutes_left(o)), o, send_stop=False)
            st["tries"], st["at"], st["reads"] = 1, o.now, 0
            return [("stop",)]
        return []

    # -- finishing -----------------------------------------------------------------------------------
    def _finish(self, how, reason, o):
        """End a drying episode: one end-of-plan stop (confirmed, R3) unless the unit already stopped,
        then done (Until dry) or keeping (Keep dry)."""
        self._finish_after = (how, reason)
        if self._run is None and o.state == "stop":
            return self._complete(o)
        self._pending = "end"
        self._stop = {"at": o.now, "tries": 1, "reads": 0, "temp": o.temp_c, "leaves": self._running(o),
                      "run_end": (self._run["started"] + self._run["minutes"] * 60) if self._run else o.now}
        self._run = None
        return [("stop",)]

    def _end_step(self, o):
        st = self._stop
        st["reads"] = st["reads"] + 1 if o.state in ("stop", "stopping") else 0
        cooled = (st["temp"] is None or o.temp_c is None or st["temp"] - o.temp_c >= 1.0
                  or (self.room_temp_c is not None and o.temp_c - self.room_temp_c <= NEAR_ROOM_C))
        if st["reads"] >= 2 and cooled:
            return self._complete(o)
        if o.now - st["at"] >= END_STOP_S:
            if st["tries"] < 2:
                st.update(tries=2, at=o.now, reads=0, temp=o.temp_c)
                return [("stop",)]
            left = max(1, _ceil_min(st["run_end"] - o.now)) if st["run_end"] > o.now else self._minutes_left(o)
            acts = [("alert", "%s's dryer did not confirm it stopped; it switches itself off within %d minutes."
                     % (self.label, left))]
            return acts + self._complete(o)
        return []

    def _minutes_left(self, o):
        if o.remaining_min is not None:
            return max(1, int(math.ceil(o.remaining_min)))
        return RUN_MIN

    def _complete(self, o):
        how, reason = self._finish_after or ("other", "")
        self._finish_after = None
        self._pending, self._stop = None, None
        self._close_episode(o.now)
        self._heater_off_at = o.now
        acts = []
        if self.mode == "keep_dry":
            self._stage = "keeping"
            self.phase, self.kind = "keeping", None
            if how == "keep_cap":
                self.reason = "daily heating limit reached"
                acts += self._note_cap_day(o)
            else:
                self.reason = reason
            if how == "ceiling":
                self.reference_rh = self.level_rh
            elif how != "keep_cap":
                self.reference_rh = None        # set from the first settled reading after this dry (R2)
                self._reference_pending = True
            self._retrigger_since = None
        else:
            self.phase, self.reason, self.kind = "done", reason, None
        self._reset_episode_work()
        return acts + [("save",)]

    _reference_pending = False

    def _finish_failure(self, reason, text, o, send_stop):
        """End the plan `stopped` (§1.10). Any failure after a start was sent also sends a stop: the
        start may have landed though no answer said so, and a stop to a stopped dryer is harmless. Not
        to a latched heater fault (it ignores commands) and not while disconnected (nothing can reach it)."""
        if not send_stop and self._run is not None and self._run.get("sent") and o.connected \
                and o.state not in ("ptc_error", "ntc_error"):
            send_stop = True
        acts = [("alert", text)]
        if send_stop:
            acts.append(("stop",))
        self._close_episode(o.now)
        self.phase, self.reason, self.kind = "stopped", reason, None
        self._run, self._pending, self._stop = None, None, None
        self._status = None
        return acts + [("save",)]

    def _close_episode(self, now):
        if self._open is not None:
            end = self._open[1] if now is None else max(self._open[1], now)
            self.heat_episodes.append([int(self._open[0]), int(end)])
            self._open = None

    def _heat_used(self, now):
        since = now - DAY_S
        self.heat_episodes = [p for p in self.heat_episodes if p[1] > since]
        spans = list(self.heat_episodes) + ([self._open] if self._open is not None else [])
        return sum(max(0, min(e, now) - max(s, since)) for s, e in spans)

    def _note_cap_day(self, o):
        day = int(o.now // DAY_S)
        if day not in self.cap_days:
            self.cap_days = sorted(set(self.cap_days + [day]))[-CAP_ALERT_DAYS:]
        days = self.cap_days
        if not self.cap_alerted and len(days) >= CAP_ALERT_DAYS and days[-1] - days[-CAP_ALERT_DAYS] == CAP_ALERT_DAYS - 1:
            self.cap_alerted = True
            return [("alert", "%s can't get below %d %% in this room; a desiccant in the box helps. Keep dry is "
                     "heating 8 hours a day." % (self.label, self.level_rh))]
        return []

    # -- a run left behind by a disconnect -------------------------------------------------------------
    @property
    def watching(self):
        """The host ticks this plan: it is active, or it ended with a run the unit may still be running."""
        return self.active or self.orphan_run is not None

    def forget_left_behind(self):
        """A person commanded this unit's dryer: whatever it runs now is theirs."""
        self.orphan_run, self._orphan_stop = None, None

    def _left_behind(self, o):
        """The plan was stopped by a disconnect; the unit may still run what it was given (up to one run).
        Once it is back: one stop, confirmed by two consecutive `stop`/`stopping` reads, never a start.
        Only that run is stopped: running at another target, or with more time left than that run had, is
        a dryer a person started; a unit that reads stopped, or a different unit, ends the watch."""
        if not o.connected or o.state in (None, "unknown"):
            return []
        temp, end_s = self.orphan_run
        st = self._orphan_stop
        if st is None:
            if o.identity is not None and self.unit_identity is not None and o.identity != self.unit_identity:
                self.forget_left_behind()
                return [("save",)]
            if o.state == "stopping":
                return []
            ours = (o.state in ("starting", "keeping") and o.target_c is not None and abs(o.target_c - temp) < 1
                    and o.now < end_s + RUNOUT_SLACK_S
                    and (o.remaining_min is None or o.remaining_min * 60 <= end_s - o.now + ADOPT_SLACK_MIN * 60))
            if not ours:
                self.forget_left_behind()
                return [("save",)]
            self._orphan_stop = {"at": o.now, "tries": 1, "reads": 0}
            return [("stop",)]
        st["reads"] = st["reads"] + 1 if o.state in ("stop", "stopping") else 0
        if st["reads"] >= 2:
            self.forget_left_behind()
            return [("alert", "%s dryer stopped after it reconnected (drying was stopped when it "
                              "disconnected)" % self.label), ("save",)]
        if o.now - st["at"] >= END_STOP_S:
            if st["tries"] < 2:
                st.update(tries=2, at=o.now, reads=0)
                return [("stop",)]
            left = self._minutes_left(o)
            self.forget_left_behind()
            return [("alert", "%s's dryer did not confirm it stopped; it switches itself off within %d minutes."
                     % (self.label, left)), ("save",)]
        return []

    # -- Keep dry ------------------------------------------------------------------------------------
    def _keeping(self, o):
        self.phase = "keeping"
        if o.state in ("starting", "keeping") and self._run is None and o.now - (self._heater_off_at or 0) > 120:
            return []                           # someone else runs the dryer; nothing to do here
        if o.settled and o.room_c is not None:
            self.room_temp_c = o.room_c          # refreshed at every settled point (§1)
        if not o.settled or o.settled_rh is None:
            self._retrigger_since = None
            return []
        if self.reference_rh is None:
            self.reference_rh = int(round(o.settled_rh)) + BAND_RH      # R2
            self._reference_pending = False
            return [("save",)]
        if self._heat_used(o.now) >= KEEP_CAP_S:
            self._retrigger_since = None
            if self.reason != "daily heating limit reached":
                self.reason = "daily heating limit reached"
                return self._note_cap_day(o)
            return []
        if self.reason == "daily heating limit reached":
            self.reason = ""
        if o.settled_rh >= self.reference_rh:
            if self._retrigger_since is None:
                self._retrigger_since = o.now
            if o.now - self._retrigger_since >= RETRIGGER_S:
                self._retrigger_since = None
                return self._begin_episode(o)
        else:
            self._retrigger_since = None
        return []

    def _begin_episode(self, o, warn=False):
        """Classify (§1 step 1) and start: maintenance within BAND_RH points of the level, else full."""
        self._reset_episode_work()
        self._stage = "drying"
        self.phase = "drying"
        self.episode_start_s = o.now
        self.peak_seen = False
        self._mismatches = 0
        self._refusals = 0
        acts = []
        if o.settled and o.room_c is not None and o.settled_rh is not None:
            self.room_temp_c = o.room_c
            self.kind = "maintenance" if o.settled_rh <= self.level_rh + BAND_RH else "full"
            if warn and o.settled_rh > self.level_rh:
                acts.append(("alert", "The room is at %d %%; without a desiccant %s may not get below %d %%. It will stop when "
                             "the humidity stops falling." % (int(round(o.settled_rh)), self.label,
                                                               self.level_rh)))
        else:
            self.room_temp_c = None
            self.kind = "full"
        self._commanded = min(self.temp_c, int(o.allowed_c)) if o.allowed_c is not None else self.temp_c
        return acts + self._start_run(o)

    # -- resume / reconnect / first tick -------------------------------------------------------------
    def _do_resync(self, o):
        if self.unit_identity is None:
            self.unit_identity = o.identity     # first read of the unit (the tick waits until it is known)
        if not self._fresh:
            if o.identity and self.unit_identity and o.identity != self.unit_identity:
                return self._end_now(NEW_UNIT, o)
            from .drying import TABLE, CAUTIOUS
            added = [f for f in (o.families or []) if f not in self.slot_families
                     and TABLE.get(f, CAUTIOUS)[0] < self.temp_c]
            if added:
                return self._end_now(COOLER, o)
        if o.state == "stopping":
            return []
        self._resync = False
        self._commanded = min(self.temp_c, int(o.allowed_c)) if o.allowed_c is not None else self.temp_c
        if self._fresh:
            self._fresh = False
            return self._begin_episode(o, warn=True)
        if self._resumed:
            self._resumed = False
            if self.phase != "keeping":
                self.reason = "resumed after the printer restarted"
        if self._stage == "keeping":
            return []
        if self.kind is None:
            self.kind = "full"
        if self._elapsed_episode(o) >= self.max_min * 60:
            self._finish_after = ("other", "maximum time reached")
            if o.state == "stop":
                return self._complete(o)
            return self._finish("other", "maximum time reached", o)
        if o.state in ("starting", "keeping"):
            return self._adopt_or_cut(o)
        self._ever_started = False              # a start after a restart is a forced temperature step
        return self._start_run(o)

    def _end_now(self, reason, o):
        acts = []
        if o.state in ("starting", "keeping") and (self._run is not None or self._stage == "drying"):
            acts.append(("stop",))
        self._close_episode(o.now)
        self.phase, self.reason, self.kind = "stopped", reason, None
        self._run, self._pending, self._resync = None, None, False
        return acts + [("save",)]

    # -- status --------------------------------------------------------------------------------------
    def status(self, rh_now=None, temp_now=None):
        """`openace_dryer.units[u].plan`: strings, whole numbers and null (§4). Cached between ticks."""
        if self._status is not None:
            return self._status
        room = self.room_temp_c
        humidity_room = None
        if room is not None and self._ah_now is not None and self.active:
            humidity_room = int(round(hum.rh_at(room, self._ah_now)))
        elapsed = 0
        if self._open is not None or self.phase in ("drying", "settling"):
            last = self._open[1] if self._open is not None else self.episode_start_s
            elapsed = max(0, int(last - self.episode_start_s) // 60)
        commanded = self._commanded if self._commanded is not None else self.temp_c
        self._status = {
            "mode": self.mode, "kind": self.kind if self.phase in ("drying", "settling") else None,
            "phase": self.phase, "level": int(self.level_rh), "humidity_room": humidity_room,
            "room_temp": None if room is None else int(round(room)),
            "target_temp": int(self.temp_c), "commanded_temp": int(commanded),
            "humidity_trend": self._trend if self.phase in ("drying", "settling") else "unknown",
            "elapsed_min": elapsed, "min_min": int(self.min_min), "max_min": int(self.max_min),
            "run_min": MAINT_MIN if self.kind == "maintenance" else RUN_MIN, "reason": self.reason}
        return self._status

