"""REL-04 F6: what openACE costs the printer, counted by openACE itself.

Moonraker's log does not record database requests, and a py-spy profile says where time goes but not
how often each thing happened. These counters say how often: status reads and builds per object, the
hot-plug scan, lane_data requests, and (from each unit's transport) reply times and failures.

Threading: `CountingTransport` runs on the lane_data publisher's worker thread, everything else on the
reactor thread, so every change takes the lock. The counters are plain integers; reading them never
changes them.

Nothing here knows about Klipper or a printer: the host owns one `CostCounters` and reports it.
"""
import threading
from collections import Counter
from typing import Dict, Iterable, Mapping, Optional


# The names this module documents (any other name may be counted too; these are the ones reported).
STATUS_OBJECTS = ("openace", "openace_ui", "openace_editor")
LANE_DATA = ("publish_calls", "publish_skipped", "publisher_requests",
             "http_get", "http_post", "http_delete", "http_failed")
UNIT_FIELDS = ("reply_rtt_ms_sum", "reply_count", "timeouts", "expired_unsent", "late_replies",
               "status_read_failures")


class CostCounters:
    """A lock-protected set of named integer counters."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._counts = Counter()  # type: Counter

    def add(self, name: str, n: int = 1) -> None:
        with self._lock:
            self._counts[name] += n

    def read(self, name: str) -> int:
        with self._lock:
            return self._counts.get(name, 0)

    def snapshot(self) -> Dict[str, int]:
        """A copy of every counter; later counting never changes it."""
        with self._lock:
            return dict(self._counts)

    def reset(self) -> None:
        with self._lock:
            self._counts.clear()


class CountingTransport:
    """Wraps a lane_data publisher transport and counts each request and each failed one.

    The wrapped transport's behaviour is unchanged: every call is passed through and every exception
    re-raised as it was."""

    def __init__(self, inner, counters: CostCounters) -> None:
        self.inner = inner
        self.counters = counters

    def __getattr__(self, name):
        """Anything else the wrapped transport offers (`base`, `timeout`, ...) is its own."""
        if name == "inner":
            raise AttributeError(name)
        return getattr(self.inner, name)

    def _call(self, name, fn, *args):
        self.counters.add(name)
        try:
            return fn(*args)
        except Exception:
            self.counters.add("http_failed")
            raise

    def get_namespace(self, ns):
        return self._call("http_get", self.inner.get_namespace, ns)

    def post_item(self, ns, key, value):
        return self._call("http_post", self.inner.post_item, ns, key, value)

    def delete_item(self, ns, key):
        return self._call("http_delete", self.inner.delete_item, ns, key)


def delta(before: Mapping[str, int], after: Mapping[str, int]) -> Dict[str, int]:
    """`after - before` for every name in either; a name missing from one side counts as 0."""
    return {name: after.get(name, 0) - before.get(name, 0) for name in set(before) | set(after)}


def unit_delta(before: Mapping[str, Mapping[str, int]],
               after: Mapping[str, Mapping[str, int]]) -> Dict[str, Dict[str, int]]:
    """Per-unit `delta`; a unit present on only one side is compared against zeros."""
    return {unit: delta(before.get(unit, {}), after.get(unit, {})) for unit in sorted(set(before) | set(after))}


def _unit_words(unit: str, row: Mapping[str, int]) -> str:
    count = int(row.get("reply_count", 0))
    mean = (float(row.get("reply_rtt_ms_sum", 0)) / count) if count else 0.0
    return "%s replies %d mean %.0f ms timeouts %d expired_unsent %d late %d read_failures %d" % (
        unit, count, mean, row.get("timeouts", 0), row.get("expired_unsent", 0), row.get("late_replies", 0),
        row.get("status_read_failures", 0))


def format_counts(counts: Mapping[str, int], units: Mapping[str, Mapping[str, int]],
                  unit_names: Optional[Iterable] = None) -> str:
    """The counters in one line: builds, lane_data, the hot-plug scan, then each unit.

    `unit_names` maps a unit key to the word shown for it (a label on the console, the id in the log)."""
    c = counts.get
    names = dict(unit_names or ())
    parts = [
        "reads openace=%d ui=%d editor=%d" % (c("status_reads.openace", 0), c("status_reads.openace_ui", 0),
                                               c("status_reads.openace_editor", 0)),
        "builds openace=%d ui=%d editor=%d reused=%d signatures=%d" % (
            c("status_builds.openace", 0), c("status_builds.openace_ui", 0),
            c("status_builds.openace_editor", 0), c("sections_reused", 0), c("editor_signatures", 0)),
        "lane_data publish=%d skipped=%d requests=%d GET=%d POST=%d DELETE=%d failed=%d" % (
            c("publish_calls", 0), c("publish_skipped", 0), c("publisher_requests", 0), c("http_get", 0),
            c("http_post", 0), c("http_delete", 0), c("http_failed", 0)),
        "walks=%d ticks=%d" % (c("candidate_walks", 0), c("candidate_ticks", 0)),
    ]
    parts.extend(_unit_words(names.get(unit, unit), row) for unit, row in sorted(units.items()))
    return "; ".join(parts)
