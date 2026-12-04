"""A scripted ACE 2 dryer and a tick harness for the drying-plan controller tests (DRY-01 §6 rig)."""
from collections import namedtuple

from openace.drivers.profiles import HumidityReading
from openace.model import humidity as hum
from openace.model.drying_plan import Observation, Plan, SettleTracker, TICK_S

FINE = HumidityReading("status", 0.1, 10, resolution_c=0.1)   # an H1 outcome with fractional readings
WHOLE = HumidityReading("status", 1.0, 10)       # whole-% readings only


class Dryer:
    """State, target, timers, a first-order box temperature and a scripted absolute humidity."""

    def __init__(self, room_c=22.0, room_rh=50.0, ah=None, temp=None):
        self.room_c = room_c
        self.state, self.target, self.duration, self.remaining = "stop", None, None, None
        self.temp = room_c if temp is None else temp
        self.ah = ah or (lambda t: hum.ah(room_c, room_rh))
        self.calls = []
        self.connected = True
        self.refuse_start = None       # None, or a reason string for the next start(s)
        self.ignore_start = False      # acknowledged but nothing happens (latched fault)
        self.ignore_stop = 0           # this many stops are lost
        self.heat_rate = 1.0           # C per minute toward the target
        self.whole = False
        self.humidity_missing = False
        self.rh_override = None
        self.fault = None
        self.drop_block_reads = 0      # this many reads show "stop" while running
        self.abnormal = False          # a dryer status present but not a known state
        self.unit_fault = None         # the unit's own fault text

    def start(self, temp, minutes):
        self.calls.append(("start", temp, minutes))
        if self.refuse_start:
            return False, self.refuse_start
        if self.state != "stop":
            return False, "dryer is active, faulted, or a start is pending; stop and inspect status first"
        if self.ignore_start:
            return True, ""
        self.state, self.target, self.duration, self.remaining = "starting", temp, minutes, float(minutes)
        return True, ""

    def stop(self):
        self.calls.append(("stop",))
        if self.ignore_stop:
            self.ignore_stop -= 1
            return True, ""
        self.state, self.target, self.duration, self.remaining = "stop", None, None, None
        return True, ""

    def advance(self, seconds):
        minutes = seconds / 60.0
        if self.state in ("starting", "keeping"):
            self.remaining -= minutes
            if self.remaining <= 0:
                self.state, self.target, self.duration, self.remaining = "stop", None, None, None
            else:
                self.state = "keeping"
        goal = self.target if self.state in ("starting", "keeping") else self.room_c
        rate = self.heat_rate if goal > self.temp else 0.5
        step = rate * minutes
        self.temp = min(goal, self.temp + step) if goal > self.temp else max(goal, self.temp - step)

    def rh(self, t):
        if self.humidity_missing:
            return None
        if self.rh_override is not None:
            return self.rh_override
        value = hum.rh_at(self.temp, self.ah(t))
        return float(round(value)) if self.whole else round(value, 1)


Result = namedtuple("Result", "kind ok reason")


class Rig:
    def __init__(self, plan, dryer, allowed=None, identity="uid:1", families=("PLA",), boot="boot1", bt=1000.0,
                 tracker=None):
        self.plan, self.dryer = plan, dryer
        self.allowed = allowed if allowed is not None else plan.temp_c
        self.identity, self.families = identity, None if families is None else list(families)
        self.boot, self.bt = boot, bt
        self.tracker = tracker or SettleTracker()
        self.alerts, self.saves, self.feeding = [], 0, False
        self.t = 0.0                    # seconds of simulated time (the ah script's clock)

    def observe(self):
        d = self.dryer
        state = d.state
        if d.drop_block_reads and state in ("starting", "keeping"):
            d.drop_block_reads -= 1
            state = "stop"
        if d.fault:
            state = d.fault
        rh = d.rh(self.t)
        self.tracker.observe(self.bt, state, d.temp, rh)
        return Observation(now=self.plan.now(self.bt), connected=d.connected,
                           state=state if d.connected else "unknown",
                           target_c=d.target if state in ("starting", "keeping") else None,
                           remaining_min=d.remaining, duration_min=d.duration, temp_c=d.temp, rh=rh,
                           allowed_c=self.allowed, feeding=self.feeding, identity=self.identity,
                           families=None if self.families is None else list(self.families), settled=self.tracker.settled,
                           room_c=self.tracker.room, settled_rh=self.tracker.rh,
                           dryer_abnormal=d.abnormal, unit_fault=d.unit_fault)

    def tick(self):
        o = self.observe()
        for act in self.plan.tick(o):
            self.do(act)
        return o

    def do(self, act):
        kind = act[0]
        if kind == "start":
            # A third element is the driver's outcome when it is not a plain yes/no ("unknown": the
            # command went out but its acknowledgement was lost).
            got = self.dryer.start(act[1], act[2])
            ok, why = got[0], got[1]
            self.plan.on_result("start", ok, why, unanswered=len(got) > 2 and got[2] == "unknown")
        elif kind == "stop":
            ok, why = self.dryer.stop()
            self.plan.on_result("stop", ok, why)
        elif kind == "alert":
            self.alerts.append(act[1])
        elif kind == "save":
            self.saves += 1

    def run(self, minutes, until=None):
        steps = int(minutes * 60 / TICK_S)
        for _ in range(steps):
            self.tick()
            if until is not None and until(self):
                return True
            self.dryer.advance(TICK_S)
            self.bt += TICK_S
            self.t += TICK_S
        return False

    def starts(self):
        return [c for c in self.dryer.calls if c[0] == "start"]

    def stops(self):
        return [c for c in self.dryer.calls if c[0] == "stop"]


def settled_tracker(room_c=22.0, rh=50.0):
    """A tracker that has watched a cold box sit with its heater off long enough."""
    tracker = SettleTracker()
    for i in range(0, 4 * 3600, TICK_S):
        tracker.observe(float(i) - 4 * 3600 + 1000.0, "stop", room_c, rh)
    return tracker


def new_plan(mode="until_dry", temp=45, level=20, min_min=360, max_min=720, reading=FINE, bt=1000.0,
             families=("PLA",)):
    p = Plan.new(mode, temp, level, min_min, max_min, "uid:1", list(families), "boot1", bt)
    p.reading = reading
    p.label = "ACE B"
    return p
