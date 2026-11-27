"""Bounded submission delivery history; caller holds the session lock.

Written is OS delivery, never motor acceptance. Long-lived starts and retained stop
verdicts explicitly claim their handles. Pending requests, callbacks and writers pin
them independently; unclaimed terminal history is only a bounded diagnostic cache.
"""
from collections import OrderedDict


class DeliveryJournal:
    def __init__(self, recent_limit=1024):
        self.recent_limit = recent_limit
        self.records = OrderedDict()
        self._claims = {}
        self._pins = {}

    def pin(self, handle):
        self._pins[handle] = self._pins.get(handle, 0) + 1

    def unpin(self, handle):
        count = self._pins.get(handle, 0)
        if count > 1:
            self._pins[handle] = count - 1
        else:
            self._pins.pop(handle, None)
        self._trim()

    def retain(self, owner, handles):
        self._claims[owner] = frozenset(handles)
        self._trim()

    def release(self, owner):
        self._claims.pop(owner, None)
        self._trim()

    def _trim(self):
        protected = set(self._pins)
        for handles in self._claims.values():
            protected.update(handles)
        recent = [h for h in self.records if h not in protected]
        for handle in recent[:max(0, len(recent) - self.recent_limit)]:
            self.records.pop(handle, None)

    def _record(self, handle, state, written_at=None, cancelled=False):
        previous = self.records.get(handle)
        if previous is not None and previous[0] == "written" and state != "written":
            return  # disconnect/timeout cannot undo an actual write
        self.records[handle] = (state, written_at, cancelled)
        self.records.move_to_end(handle)
        self._trim()

    def written(self, handle, at):
        self._record(handle, "written", at)

    def failed(self, handle):
        self._record(handle, "failed")

    def cancelled(self, handle):
        previous = self.records.get(handle, ("unknown", None, False))
        self._record(handle, previous[0], previous[1], cancelled=True)

    def state(self, handle):
        return self.records.get(handle, ("unknown", None, False))[0]

    def time(self, handle):
        return self.records.get(handle, ("unknown", None, False))[1]

    def cancelled_before_write(self, handle):
        return self.records.get(handle, ("unknown", None, False))[2]
