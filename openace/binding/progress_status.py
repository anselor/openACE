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
DETAILS = ("pull_back", "repush", "reposition", "return")


class Progress:
    def __init__(self):
        self.session = "0"
        self.operation = None
        self._serial = 0

    def begin(self, kind, head=None, source=None, tool=None, op_id=None, origin=None):
        self._serial += 1
        self.operation = {"id": op_id or "oa-%s-%d" % (self.session, self._serial), "kind": kind,
                          "head": head, "source": source, "tool": tool, "phases": [],
                          "attempt": 1, "of": 1, "result": None, "message": ""}
        if origin:
            # Present only when openACE started this operation itself (contract v1, optional):
            # "runout_auto_load" is the reload after a runout with a replacement already in the slot.
            self.operation["origin"] = str(origin)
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
        for row in phases:
            if row["key"] == key:
                row["state"] = "active"
            elif row["state"] == "active":
                row["state"] = "done"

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
        self.operation["result"] = result
        self.operation["message"] = "" if result == "complete" else str(message or "")[:400]

    def content(self):
        return {"schema": SCHEMA, "session": self.session, "operation": copy.deepcopy(self.operation)}
