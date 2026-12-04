# klipper/extras/openace_cost.py
"""REL-04 F6: the cost counters' Klipper side -- one klippy.log line per operation, and
`OPENACE_COUNTERS [RESET=1]`.

The counting itself lives in core (`openace/binding/cost_counters.py` and each unit transport's
`ReplyStats`); this collaborator only takes snapshots and reports them. It owns its own state, so the
host's private-reach baseline does not grow: it reads `host.units`, `host.reactor` and `host.store`.

Nothing here changes what openACE does. The per-operation line goes to the log only, never to the
console (no success dialogs); the console sees the counters only when someone asks for them.
"""
import logging

from openace.binding.cost_counters import CostCounters, delta, format_counts, unit_delta
from openace.model.labels import assign_unit_letters


class CostReport:
    def __init__(self, host):
        self.host = host
        self.counters = CostCounters()
        self._operation = None          # (operation id, kind, started at, counters, unit counters)
        self._base = ({}, {})           # what OPENACE_COUNTERS RESET=1 subtracts

    # ------------------------------------------------------------------ snapshots
    def unit_counts(self):
        """{unit id: reply counters since boot} for every unit runtime that keeps them."""
        rows = {}
        for unit_id, runtime in sorted(dict(getattr(self.host, "units", {}) or {}).items()):
            reader = getattr(runtime, "cost_counters", None)
            if reader is None:
                continue
            try:
                rows[unit_id] = dict(reader())
            except Exception:
                logging.exception("openace: cost counters for unit %s could not be read", unit_id)
        return rows

    def _now(self):
        return self.host.reactor.monotonic()

    # ------------------------------------------------------------------ one line per operation
    def on_progress(self, event, operation):
        """`Progress` calls this when an operation row begins and when it closes."""
        try:
            if event == "begin":
                self._operation = (operation.get("id"), operation.get("kind"), self._now(),
                                   self.counters.snapshot(), self.unit_counts())
            elif event == "finish":
                started, self._operation = self._operation, None
                if started is None or started[0] != operation.get("id"):
                    return
                op_id, kind, at, counts, units = started
                line = format_counts(delta(counts, self.counters.snapshot()),
                                     unit_delta(units, self.unit_counts()))
                logging.info("openace: cost (all activity during) %s %s %.1f s: %s",
                             kind, op_id, self._now() - at, line)
        except Exception:
            logging.exception("openace: the operation cost line could not be written")

    # ------------------------------------------------------------------ OPENACE_COUNTERS
    def _labels(self, unit_ids):
        letters = dict(getattr(self.host.store, "unit_letters", {}) or {})
        missing = set(unit_ids) - set(letters)
        if missing:
            letters = assign_unit_letters(letters, set(self.host.store.topology.units) | missing)
        return {unit_id: "ACE %s" % letters[unit_id] for unit_id in unit_ids if unit_id in letters}

    def totals(self):
        counts = delta(self._base[0], self.counters.snapshot())
        base = self._base[1]
        units = {unit_id: delta(base.get(unit_id, {}), row) for unit_id, row in self.unit_counts().items()}
        return counts, units

    def cmd_COUNTERS(self, gcmd):
        """`OPENACE_COUNTERS [RESET=1]`: the counters since boot, or since the last reset."""
        if gcmd.get_int("RESET", 0):
            self._base = (self.counters.snapshot(), self.unit_counts())
            gcmd.respond_info("openace: counters reset")
            return
        counts, units = self.totals()
        gcmd.respond_info("openace: counters: " + format_counts(counts, units, self._labels(list(units)).items()))
