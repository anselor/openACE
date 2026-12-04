"""REL-04 F6: the cost counter set and the counting lane_data transport."""
import threading

import pytest

from openace.binding.cost_counters import (CostCounters, CountingTransport, delta, format_counts,
                                           unit_delta)
from openace.binding.publisher import LaneDataPublisher, TransportError
from tests.binding.test_publisher import MemTransport


def test_counters_add_read_snapshot_and_reset():
    c = CostCounters()
    c.add("status_builds.openace")
    c.add("status_builds.openace", 2)
    assert c.read("status_builds.openace") == 3 and c.read("never") == 0
    snap = c.snapshot()
    c.add("status_builds.openace")
    assert snap == {"status_builds.openace": 3}                  # a snapshot is a copy
    c.reset()
    assert c.snapshot() == {}


def test_counting_from_many_threads_loses_nothing():
    c = CostCounters()

    def work():
        for _ in range(2000):
            c.add("http_get")
    threads = [threading.Thread(target=work) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert c.read("http_get") == 16000


def test_delta_and_unit_delta_treat_a_missing_name_as_zero():
    assert delta({"a": 2, "b": 1}, {"a": 5, "c": 4}) == {"a": 3, "b": -1, "c": 4}
    assert unit_delta({"ace0": {"reply_count": 2}}, {"ace0": {"reply_count": 7}, "ace1": {"timeouts": 1}}) == {
        "ace0": {"reply_count": 5}, "ace1": {"timeouts": 1}}


def test_the_line_names_every_counter_and_each_units_mean_reply_time():
    counts = {"status_builds.openace": 148, "status_builds.openace_ui": 290, "status_builds.openace_editor": 3,
              "publish_calls": 6, "publish_skipped": 4, "http_get": 2, "http_post": 3, "candidate_ticks": 7}
    units = {"ace0": {"reply_rtt_ms_sum": 4120, "reply_count": 412, "timeouts": 1, "late_replies": 2,
                      "status_read_failures": 3}}
    line = format_counts(counts, units)
    assert "builds openace=148 ui=290 editor=3 reused=0" in line
    assert "lane_data publish=6 skipped=4 requests=0 GET=2 POST=3 DELETE=0 failed=0" in line
    assert "walks=0 ticks=7" in line
    assert "ace0 replies 412 mean 10 ms timeouts 1 expired_unsent 0 late 2 read_failures 3" in line
    assert "ACE A replies 412" in format_counts(counts, units, {"ace0": "ACE A"}.items())
    assert "replies 0 mean 0 ms" in format_counts({}, {"ace0": {}})          # no replies: no division


def test_counting_transport_counts_each_request_and_passes_everything_through():
    inner, c = MemTransport(), CostCounters()
    t = CountingTransport(inner, c)
    pub = LaneDataPublisher(t, run_in_thread=lambda fn: fn(), on_result=lambda r: None)
    inner.ns["lane_data"]["openace_tool_9"] = {"lane": "9"}
    pub.request({"openace_tool_0": {"lane": "0"}, "openace_tool_1": {"lane": "1"}}, 1)
    assert inner.ns["lane_data"] == {"openace_tool_0": {"lane": "0"}, "openace_tool_1": {"lane": "1"}}
    assert c.snapshot() == {"http_get": 1, "http_post": 2, "http_delete": 1}
    assert [kind for kind, _ in inner.log] == ["post", "post", "delete"]


def test_counting_transport_counts_a_failure_and_reraises_it():
    inner, c = MemTransport(fail_times=1), CostCounters()
    t = CountingTransport(inner, c)
    with pytest.raises(TransportError):
        t.get_namespace("lane_data")
    assert c.snapshot() == {"http_get": 1, "http_failed": 1}
    assert t.get_namespace("lane_data") == {}
    assert c.snapshot() == {"http_get": 2, "http_failed": 1}


def test_counting_transport_passes_other_attributes_through():
    inner = MemTransport()
    inner.base = "http://127.0.0.1:7125"
    t = CountingTransport(inner, CostCounters())
    assert t.base == "http://127.0.0.1:7125" and t.ns is inner.ns
    with pytest.raises(AttributeError):
        t.missing_attribute
