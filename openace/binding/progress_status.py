"""`openace_progress`: the running operation's phases and its result, for a screen.

Contract: docs/contracts/openace-status-v1/README.md. Changes only while an operation runs and once
when it ends; the finished row stays until the next operation starts, so a late subscriber still sees
the outcome. Match a result by `session` + `operation.id`.
"""
import copy
import re

SCHEMA = 1
PHASES = ("position", "heat", "unload", "feed", "capture", "purge")
RESULTS = ("complete", "failed", "paused", "stopped")
ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{1,96}$")


# Optional `operation.detail` values.
DETAILS = ("pull_back", "repush", "reposition", "return", "hub_check")

# UX-11: what the running operation is doing now (`operation.step`, with `message` its sentence).
STEPS = ("homing", "pick_up", "park", "heat", "unload", "tip_shape", "pull_back", "feed", "repush",
         "reposition", "return", "hub_check", "capture", "push", "purge", "free_tail")
# The step a phase starts with, when the phase name alone says it (`position` is said by its steps).
# PURGE-02: the purge phase opens with the push to the nozzle; "Purging" is said only for the purge.
PHASE_STEPS = {"heat": "heat", "unload": "unload", "feed": "feed", "capture": "capture", "purge": "push"}

# (with slot and head, with head only, with neither). Internal ids: the binding relabels them
# ("ace1:0" -> "B1", "ace1" -> "ACE B", "h3" -> "Head 4").
_WORDS = {
    "homing": ("Homing", "Homing", "Homing"),
    "pick_up": ("Picking up {head}", "Picking up {head}", "Picking up the head"),
    "park": ("Moving {head} to the purge position", "Moving {head} to the purge position",
             "Moving the head to the purge position"),
    "heat": ("Heating {head}", "Heating {head}", "Heating the head"),
    "unload": ("Unloading {slot} from {head}", "Unloading {head}", "Unloading the head"),
    "tip_shape": ("Shaping the tip", "Shaping the tip", "Shaping the tip"),
    "pull_back": ("Pulling {slot} back to {unit}", "Pulling the filament back", "Pulling the filament back"),
    "feed": ("Feeding {slot} to {head}", "Feeding {head}", "Feeding the filament"),
    "repush": ("Pushing {slot} again", "Pushing the filament again", "Pushing the filament again"),
    "reposition": ("Moving {head} to another feed position", "Moving {head} to another feed position",
                   "Moving the head to another feed position"),
    "return": ("Moving {head} back to the purge position", "Moving {head} back to the purge position",
               "Moving the head back to the purge position"),
    "hub_check": ("Checking {slot}", "Checking the slots of {head}", "Checking the other slots"),
    "capture": ("Loading {slot} into {head}", "Loading {head}", "Loading the filament"),
    "push": ("Pushing {slot} to the nozzle of {head}", "Pushing the filament to the nozzle of {head}",
             "Pushing the filament to the nozzle"),
    "purge": ("Purging", "Purging", "Purging"),
    # RB-31: a spent spool's end that the unit still grips is pushed clear before the head extrudes.
    "free_tail": ("Freeing the end of the {slot} spool", "Freeing the end of the spool",
                  "Freeing the end of the spool"),
}


def step_words(key, head=None, source=None) -> str:
    """The sentence for step `key`, in internal ids (the binding relabels it); '' for an unknown key.
    `source` is a source key (`ace1:0`); a hand-fed `external:h3` or None names no slot."""
    forms = _WORDS.get(key)
    if forms is None:
        return ""
    slot = unit = None
    if source and ":" in str(source) and not str(source).startswith("external:"):
        slot = str(source)
        unit = slot.rpartition(":")[0]
    if slot and head:
        form = forms[0]
    elif slot and "{head}" not in forms[0]:
        form = forms[0]
    elif head:
        form = forms[1]
    else:
        form = forms[2]
    return form.format(head=head, slot=slot, unit=unit)


class Progress:
    #: Optional `observer(event, operation)`, told "begin" and "finish" (REL-04 F6 cost line). It
    #: receives the live row and must not change it; a raising observer changes nothing here.
    observer = None

    def __init__(self):
        self.session = "0"
        self.operation = None
        self._serial = 0

    def _tell(self, event):
        observer = self.observer
        if observer is None:
            return
        try:
            observer(event, self.operation)
        except Exception:
            pass

    def begin(self, kind, head=None, source=None, tool=None, op_id=None, origin=None):
        self._serial += 1
        self.operation = {"id": op_id or "oa-%s-%d" % (self.session, self._serial), "kind": kind,
                          "head": head, "source": source, "tool": tool, "phases": [],
                          "attempt": 1, "of": 1, "result": None, "message": ""}
        if origin:
            # Present only on an operation started automatically, not by a person's or the print's
            # request (contract v1, optional): "runout_auto_load" is the reload after a runout with a
            # replacement already in the slot; "preload" (PRELOAD-01) is the screen's load of a hand-fed
            # head it gripped after an insertion.
            self.operation["origin"] = str(origin)
        self._tell("begin")
        return self.operation["id"]

    def running(self):
        return self.operation is not None and self.operation["result"] is None

    def plan(self, keys):
        if self.running():
            self.operation["phases"] = [{"key": k, "state": "pending"} for k in keys if k in PHASES]

    def phase(self, key):
        """`key` becomes the active phase; whatever was active before it is done."""
        if not self.running() or key not in PHASES:
            return
        phases = self.operation["phases"]
        if not any(p["key"] == key for p in phases):
            phases.append({"key": key, "state": "pending"})
        self.operation.pop("detail", None)
        self._clear_step()
        for row in phases:
            if row["key"] == key:
                row["state"] = "active"
            elif row["state"] == "active":
                row["state"] = "done"

    def step(self, key, text):
        """What the operation is doing now (contract v1, optional `step`): its key and `message` its
        sentence, in labels. Cleared by the next phase and by `finish`: text is never left stale."""
        if not self.running() or key not in STEPS:
            return
        self.operation["step"] = key
        self.operation["message"] = str(text or "")[:400]

    def _clear_step(self):
        self.operation.pop("step", None)
        self.operation["message"] = ""

    def phase_done(self, key):
        """`key` finished although the operation then stops (a stop that waited for the pull-back):
        `finish` would otherwise mark the active phase failed."""
        if not self.running():
            return
        for row in self.operation["phases"]:
            if row["key"] == key and row["state"] == "active":
                row["state"] = "done"

    def detail(self, key):
        """What the active phase is doing right now, when that is more than its name says (contract v1,
        optional): a retry's pull-back, a short re-push, a move to another feed position or back."""
        if self.running() and key in DETAILS:
            self.operation["detail"] = key

    def stopping(self, held):
        """A requested stop is waiting for the pull-back to finish (contract v1, optional): the key
        is present, and true, only while that is so."""
        if not self.running():
            return
        if held:
            self.operation["stopping"] = True
        else:
            self.operation.pop("stopping", None)

    def attempt(self, number, of):
        """A load attempt starts: its phases go back to pending for a retry."""
        if not self.running():
            return
        self.operation["attempt"], self.operation["of"] = int(number), int(of)
        if number > 1:
            for row in self.operation["phases"]:
                if row["key"] in ("feed", "capture", "purge"):
                    row["state"] = "pending"

    def finish(self, result, message=""):
        if not self.running() or result not in RESULTS:
            return
        for row in self.operation["phases"]:
            if result == "complete":
                row["state"] = "done"
            elif row["state"] == "active":
                row["state"] = "failed"
        self.operation.pop("detail", None)
        self.operation.pop("stopping", None)
        self.operation.pop("step", None)
        self.operation["result"] = result
        self.operation["message"] = "" if result == "complete" else str(message or "")[:400]
        self._tell("finish")

    def content(self):
        return {"schema": SCHEMA, "session": self.session, "operation": copy.deepcopy(self.operation)}
