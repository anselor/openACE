"""REL-04 F6: openACE counts its own cost -- one klippy.log line per operation and OPENACE_COUNTERS."""
import logging
import re

from tests.klipper.test_full_extra import rig  # noqa: F401  (fixture)


def cost_lines(caplog):
    return [rec.getMessage() for rec in caplog.records if rec.getMessage().startswith("openace: cost ")]


def test_a_selection_logs_exactly_one_cost_line_with_the_real_lane_data_requests(rig, caplog):
    r = rig()
    r.setup_map()
    transport = r.obj.publisher.transport
    inner = transport.inner                                       # the rig's MemTransport, counted
    gets = []
    original_get = inner.get_namespace
    inner.get_namespace = lambda ns: (gets.append(ns), original_get(ns))[1]
    log_before, gets_before = len(inner.log), len(gets)
    caplog.set_level(logging.INFO)
    r.run("OPENACE_SELECT TOOL=0")
    r.wait(lambda: False, timeout=0.3)                            # let the publisher's results land
    assert r.obj.store.loaded.get("h0").state == "loaded"
    lines = cost_lines(caplog)
    assert len(lines) == 1, lines
    line = lines[0]
    assert re.match(r"openace: cost \(all activity during\) select \S+ \d+\.\d s: ", line), line
    posts = sum(1 for kind, _ in inner.log[log_before:] if kind == "post")
    deletes = sum(1 for kind, _ in inner.log[log_before:] if kind == "delete")
    got = re.search(r"GET=(\d+) POST=(\d+) DELETE=(\d+) failed=(\d+)", line).groups()
    assert tuple(int(n) for n in got) == (len(gets) - gets_before, posts, deletes, 0)
    assert posts >= 1                                             # the load changed a row
    replies = int(re.search(r"ace0 replies (\d+) mean \d+ ms timeouts \d+ expired_unsent \d+ late \d+ read_failures \d+",
                            line).group(1))
    assert replies > 0
    builds = re.search(r"builds openace=(\d+) ui=(\d+) editor=(\d+)", line)
    assert builds is not None
    # Only the log line: nothing went to the console about it.
    assert not any("cost" in str(msg) for msg in r.printer.lookup_object("gcode").responses)


def test_reads_and_builds_are_counted_per_object(rig):
    r = rig()
    counters = r.obj.cost_report.counters
    r.obj._status_cache_s = r.obj.STATUS_CACHE_S                  # as under the real Klipper host
    before = counters.snapshot()
    r.obj.get_status(0.0)
    r.obj._status_cache = None
    r.obj.get_status(0.0)
    r.obj.get_status(0.0)                                         # served from the 0.5 s cache
    r.obj.ui_status.invalidate()
    r.obj.ui_status.get_status()
    r.obj.ui_status.get_status()                                  # inside the interval: not built
    r.obj.editor_status.get_status()
    after = counters.snapshot()

    def moved(name):
        return after.get(name, 0) - before.get(name, 0)
    assert moved("status_reads.openace") == 3 and moved("status_builds.openace") == 2
    assert moved("status_reads.openace_ui") == 2 and moved("status_builds.openace_ui") == 1
    assert moved("status_reads.openace_editor") == 1
    assert moved("editor_signatures") >= 2                        # the ui build and the editor read


def test_openace_counters_reports_totals_by_label_and_resets(rig):
    r = rig()
    seen = r.printer.lookup_object("gcode").responses
    r.obj._scan_candidates()
    r.run("OPENACE_COUNTERS")
    text = seen[-1]
    assert text.startswith("openace: counters: ") and "ACE A replies" in text
    assert "ace0" not in text                                     # labels, never ids, on the console
    assert int(re.search(r"ticks=(\d+)", text).group(1)) >= 1
    r.run("OPENACE_COUNTERS RESET=1")
    assert seen[-1] == "openace: counters reset"
    r.run("OPENACE_COUNTERS")
    text = seen[-1]
    assert "ticks=0" in text and "walks=0" in text and "ACE A replies 0 mean 0 ms" in text


def test_a_failed_status_read_is_counted_for_its_unit(rig):
    r = rig()
    runtime = r.obj.units["ace0"]
    before = runtime.cost_counters()["status_read_failures"]
    r.link.faults.drop_next = 1
    r.wait(lambda: runtime.cost_counters()["status_read_failures"] > before, timeout=10.0)
    row = runtime.cost_counters()
    assert row["status_read_failures"] == before + 1 and row["timeouts"] >= 1
