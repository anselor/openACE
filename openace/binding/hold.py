"""RB-14: the start-up hold. A filament failure inside a target-declared start macro (START_PRINT)
holds in place instead of unwinding the macro: the print shows paused, the printer stays homed, and
Resume retries the failed step so the macro carries on from where it was.

docs/design/2026-12-02-startup-swap-hold.md. This module is the printer-agnostic part: the state
machine, release rules, the lend allowlist and the nozzle timer. No Klipper import, no clock of its
own (every time is passed in), no I/O.

States: holding -> resuming -> retrying -> (ended | holding again); any of the first three ->
stopping -> ended. The first stop-type release wins; a later one only passes its own G-code through.
"""
import math
import re

HOLDING = "holding"
RESUMING = "resuming"
RETRYING = "retrying"
STOPPING = "stopping"
ENDED = "ended"

RESUME = "resume"
CANCEL = "cancel"        # path A: through CANCEL_PRINT, with the vendor park
STOP = "stop"            # path B: the stock screen's quick stop, native pause only

#: Commands a person may run while the start-up is held (owner question 3, 2026-12-02): none of them
#: selects a tool, homes, releases motors or runs a vendor macro.
LEND_ALLOWED = ("OPENACE_JOG", "SET_HEATER_TEMPERATURE", "OPENACE_RECOVER", "OPENACE_SET_FILAMENT",
                "OPENACE_RENAME_UNIT", "OPENACE_STATUS", "OPENACE_FEED_INFO")
_PARAM_NAME = re.compile(r"^[A-Z][A-Z0-9_]{0,31}$")
_PARAM_VALUE = re.compile(r"^[A-Za-z0-9_.:+\-]{1,64}$")
_RESUME_LINE = re.compile(r"^(RESUME|M24)(\s+VELOCITY=[0-9.]+)?$")


def finite_or_none(value):
    """A status time: a finite float, or None. Never NEVER/inf (contract: status must be JSON)."""
    try:
        value = float(value)
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) else None


def script_release(script, resume_commands=()):
    """What a `gcode/script` text means to a hold: "resume", "cancel" or None (pass through).
    Only an exact single line is recognised; anything else is ordinary G-code. `resume_commands`:
    a target's own resume commands (a screen's retry macro), recognised by name with any parameters,
    so that macro never runs inside the held start macro."""
    text = (script or "").strip()
    if "\n" in text or ";" in text:
        return None
    upper = re.sub(r"\s+", " ", text.upper())
    if _RESUME_LINE.match(upper):
        return RESUME
    if upper.split(" ", 1)[0] in set(str(c).upper() for c in resume_commands):
        return RESUME
    if upper == "CANCEL_PRINT":
        return CANCEL
    return None


def lend_line(command, params):
    """Build the one G-code line a lent request may run, or raise ValueError with the reason."""
    name = str(command or "").strip().upper()
    if name not in LEND_ALLOWED:
        raise ValueError("held at start-up: press Resume or Stop (%s is not available while held)"
                         % (name or "nothing"))
    words = [name]
    for key, value in sorted((str(k).upper(), str(v)) for k, v in (params or {}).items()):
        if not _PARAM_NAME.match(key) or not _PARAM_VALUE.match(value):
            raise ValueError("held at start-up: parameter %s=%s is not accepted" % (key, value))
        words.append("%s=%s" % (key, value))
    return " ".join(words)


class StartHold:
    """One hold, from the failure until the macro continues or the print is stopped."""

    def __init__(self, op_id, since, macro, tool, head, source, reason, nozzle_timeout):
        self.op_id = str(op_id)
        self.since = float(since)
        self.macro = str(macro)
        self.tool = tool
        self.head = head
        self.source = source
        self.reason = str(reason or "")
        self.nozzle_timeout = float(nozzle_timeout)
        self.state = HOLDING
        self.release = None            # None | RESUME | CANCEL | STOP
        self.stand_down = False        # told to leave without G-code (a capped quick stop)
        self.lending = False
        self.nozzles_off_at = None     # when the timer turned the nozzles off
        self.lowered = {}              # extruder -> target it had when the timer turned it off
        self.holds = 1
        self.retry_faults = []         # suspension requests that arrived while the retry ran

    # ------------------------------------------------------------------ releases
    def request(self, action, op_id=None):
        """A release request. Returns (accepted, reason). `op_id`, when given, must be this hold's."""
        if op_id is not None and str(op_id) != self.op_id:
            return False, "hold %s is not the one held" % op_id
        if self.state == ENDED:
            return False, "the hold has ended"
        if action == RESUME:
            if self.release in (CANCEL, STOP):
                return False, "the print is being stopped"
            if self.state in (RESUMING, RETRYING) or self.release == RESUME:
                return True, "already resuming"
            self.release = RESUME
            return True, ""
        if action in (CANCEL, STOP):
            if self.release in (CANCEL, STOP):
                return True, "already stopping"          # first stop wins (R2-2)
            self.release = action
            return True, ""
        return False, "unknown action %s" % action

    def stopping(self):
        return self.release in (CANCEL, STOP)

    def begin_resume(self):
        self.state = RESUMING

    def begin_retry(self):
        self.state = RETRYING
        self.retry_faults = []

    def rehold(self, reason, now):
        """The retry failed: hold again with the new reason."""
        self.state = HOLDING
        self.release = None
        self.reason = str(reason or "")
        self.since = float(now)
        self.holds += 1
        self.retry_faults = []         # the failure that re-held already stands for them

    def begin_stop(self):
        self.state = STOPPING

    def end(self):
        self.state = ENDED

    # ------------------------------------------------------------------ heat
    def nozzle_due(self, now):
        """The nozzle timer fires once per hold period, only while simply holding."""
        return (self.state == HOLDING and self.nozzles_off_at is None
                and float(now) - self.since >= self.nozzle_timeout)

    def note_nozzles_off(self, now, lowered):
        self.nozzles_off_at = float(now)
        self.lowered = dict((k, float(v)) for k, v in lowered.items() if v and float(v) > 0)

    def restore_plan(self, current_targets):
        """Extruders to heat back: those the timer turned off whose target is still 0. A target a
        person set during the hold stands (N3). Never the bed: the hold never lowers it."""
        return dict((name, target) for name, target in sorted(self.lowered.items())
                    if not current_targets.get(name))

    def heat_restored(self):
        self.nozzles_off_at = None
        self.lowered = {}

    # ------------------------------------------------------------------ status
    def status(self, now):
        off_at = None
        if self.state == HOLDING and self.nozzles_off_at is None:
            off_at = finite_or_none(self.since + self.nozzle_timeout)
        return {"id": self.op_id, "state": self.state, "since": finite_or_none(self.since),
                "macro": self.macro, "tool": self.tool, "head": self.head, "source": self.source,
                "reason": self.reason, "nozzle_off_at": off_at,
                "nozzles_off": self.nozzles_off_at is not None,
                "actions": ["resume", "cancel", "run"]}
