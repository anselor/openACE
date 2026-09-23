from openace.binding.publisher import LaneDataPublisher, TransportError, check_conflict


class MemTransport:
    def __init__(self, fail_times=0):
        self.ns = {"lane_data": {}}
        self.fail_times = fail_times
        self.log = []

    def get_namespace(self, ns):
        if self.fail_times > 0:
            self.fail_times -= 1
            raise TransportError("boom")
        return dict(self.ns.get(ns, {}))

    def post_item(self, ns, key, value):
        self.ns.setdefault(ns, {})[key] = value
        self.log.append(("post", key))

    def delete_item(self, ns, key):
        self.ns.get(ns, {}).pop(key, None)
        self.log.append(("delete", key))


def make(transport, afc=False, generation=1):
    threads, results = [], []
    pub = LaneDataPublisher(transport, run_in_thread=lambda fn: threads.append(fn),
                            on_result=results.append, afc_present=afc, generation=generation)
    return pub, threads, results


def run_all(threads):
    while threads:
        threads.pop(0)()


def test_publish_writes_deletes_and_preserves_foreign_keys():
    t = MemTransport()
    t.ns["lane_data"] = {"openace_tool_5": {"lane": "5"}, "lane1": {"lane": "0", "material": "AFC"}}
    pub, threads, results = make(t)
    pub.request({"openace_tool_0": {"lane": "0", "material": "PLA"}}, revision=1)
    run_all(threads)
    assert ("post", "openace_tool_0") in t.log and ("delete", "openace_tool_5") in t.log
    assert "lane1" in t.ns["lane_data"] and results[-1].ok and results[-1].foreign_keys == ["lane1"]


def test_coalesces_to_latest_revision():
    t = MemTransport()
    pub, threads, results = make(t)
    pub.request({"openace_tool_0": {"lane": "0", "material": "A"}}, 1)
    pub.request({"openace_tool_0": {"lane": "0", "material": "B"}}, 2)
    pub.request({"openace_tool_0": {"lane": "0", "material": "C"}}, 3)
    run_all(threads)
    assert t.ns["lane_data"]["openace_tool_0"]["material"] == "C"
    assert results[-1].revision == 3 and len(threads) == 0


def test_unchanged_rows_are_not_rewritten():
    t = MemTransport()
    pub, threads, results = make(t)
    pub.request({"openace_tool_0": {"lane": "0"}}, 1)
    run_all(threads)
    n = len(t.log)
    pub.request({"openace_tool_0": {"lane": "0"}}, 2)
    run_all(threads)
    assert len(t.log) == n


def test_decline_happens_before_any_write_and_stops_the_publisher():
    t = MemTransport()
    t.ns["lane_data"] = {"lane1": {"lane": "0", "material": "AFC"}}
    pub, threads, results = make(t, afc=True)
    pub.request({"openace_tool_0": {"lane": "0"}}, 1)
    run_all(threads)
    assert t.log == []                                   # nothing written or deleted before the decision
    assert t.ns["lane_data"] == {"lane1": {"lane": "0", "material": "AFC"}}
    assert results[-1].declined and "AFC" in results[-1].declined and pub.stopped
    pub.request({"openace_tool_0": {"lane": "0"}}, 2)    # further requests are ignored once stopped
    pub.retry()
    assert threads == [] and t.log == []


def test_failures_ask_for_a_retry_and_give_up_after_three():
    t = MemTransport(fail_times=99)
    pub, threads, results = make(t)
    pub.request({"openace_tool_0": {"lane": "0"}}, 1)
    delays = []
    for _ in range(5):
        run_all(threads)
        delays.append(results[-1].retry_after)
        pub.retry()
    assert delays[:4] == [2.0, 4.0, 6.0, None]
    assert all(not r.ok for r in results) and "boom" in results[-1].error


def test_stopped_publisher_arms_no_more_work():
    t = MemTransport(fail_times=99)
    pub, threads, results = make(t)
    pub.request({"openace_tool_0": {"lane": "0"}}, 1)
    run_all(threads)
    pub.stop("klippy:disconnect")
    pub.retry()
    pub.request({"openace_tool_0": {"lane": "0"}}, 2)
    assert threads == []


def test_results_carry_the_publisher_generation():
    t = MemTransport()
    pub, threads, results = make(t, generation=7)
    pub.request({"openace_tool_0": {"lane": "0"}}, 1)
    run_all(threads)
    assert results[-1].generation == 7


def test_conflict_rule():
    assert check_conflict([], afc_present=True) is None
    assert check_conflict(["lane1"], afc_present=False) is None
    assert "AFC" in check_conflict(["lane1"], afc_present=True)


def test_a_stop_during_the_namespace_read_writes_nothing():
    """stop() can land while the GET is in flight; no mutation may begin afterwards."""
    t = MemTransport()
    t.ns["lane_data"] = {"openace_tool_9": {"lane": "9"}}
    holder = {}

    class StopDuringGet(MemTransport):
        def get_namespace(self, ns):
            out = MemTransport.get_namespace(self, ns)
            holder["pub"].stop("klippy:disconnect")
            return out

    t = StopDuringGet()
    t.ns["lane_data"] = {"openace_tool_9": {"lane": "9"}}
    pub, threads, results = make(t)
    holder["pub"] = pub
    pub.request({"openace_tool_0": {"lane": "0"}}, 1)
    run_all(threads)
    assert t.log == []                                   # no POST and no DELETE were issued
    assert t.ns["lane_data"] == {"openace_tool_9": {"lane": "9"}}
    assert results == [] and threads == []


def test_a_stop_between_writes_stops_the_rest():
    class StopAfterFirstPost(MemTransport):
        def __init__(self, holder):
            MemTransport.__init__(self)
            self.holder = holder

        def post_item(self, ns, key, value):
            MemTransport.post_item(self, ns, key, value)
            self.holder["pub"].stop("klippy:shutdown")

    holder = {}
    t = StopAfterFirstPost(holder)
    t.ns["lane_data"] = {"openace_tool_9": {"lane": "9"}}
    pub, threads, results = make(t)
    holder["pub"] = pub
    pub.request({"openace_tool_0": {"lane": "0"}, "openace_tool_1": {"lane": "1"}}, 1)
    run_all(threads)
    assert t.log == [("post", "openace_tool_0")]         # the in-flight write finished, nothing more began
    assert "openace_tool_9" in t.ns["lane_data"]         # the stale row was never deleted


def test_non_transport_error_is_handled_and_retried():
    """Any exception (not just TransportError) is caught and treated as a failed attempt."""
    class FailingTransport(MemTransport):
        def post_item(self, ns, key, value):
            raise RuntimeError("post failed!")

    t = FailingTransport()
    pub, threads, results = make(t)
    pub.request({"openace_tool_0": {"lane": "0"}}, revision=1)
    run_all(threads)
    # First attempt should fail with the RuntimeError
    assert not results[-1].ok and "post failed" in results[-1].error
    assert results[-1].retry_after == 2.0
    # The pending snapshot should be restored for retry
    assert pub._pending is not None
    # A subsequent request() should still run the worker
    pub.request({"openace_tool_1": {"lane": "1"}}, revision=2)
    assert len(threads) > 0  # Worker should be queued


def test_urllib_404_returns_empty_namespace(monkeypatch):
    """HTTPError with code 404 returns empty namespace, not an exception."""
    from urllib.error import HTTPError
    from openace.binding.publisher import UrllibTransport

    def fake_urlopen_404(req, timeout):
        raise HTTPError(req.full_url, 404, "Not Found", {}, None)

    monkeypatch.setattr("openace.binding.publisher.urlrequest.urlopen", fake_urlopen_404)

    t = UrllibTransport("http://localhost")
    ns = t.get_namespace("lane_data")
    assert ns == {}


def test_urllib_5xx_raises_transport_error(monkeypatch):
    """HTTPError with code 500 raises TransportError."""
    from urllib.error import HTTPError
    from openace.binding.publisher import UrllibTransport

    def fake_urlopen_500(req, timeout):
        raise HTTPError(req.full_url, 500, "Server Error", {}, None)

    monkeypatch.setattr("openace.binding.publisher.urlrequest.urlopen", fake_urlopen_500)

    t = UrllibTransport("http://localhost")
    try:
        t.get_namespace("lane_data")
        assert False, "Should have raised TransportError"
    except TransportError as e:
        assert "500" not in str(e) or "Server Error" in str(e)


def test_a_base_url_containing_404_does_not_mask_a_real_failure(monkeypatch):
    """A base URL like http://host:8404/x embeds the literal text '404'; the namespace-absent check
    must key off the HTTP status, not a substring match on the error text, or a 500/connect failure on
    such a host would be silently treated as an empty (unowned) namespace."""
    from urllib.error import HTTPError
    from openace.binding.publisher import UrllibTransport

    def fake_urlopen_500(req, timeout):
        raise HTTPError(req.full_url, 500, "Server Error", {}, None)

    monkeypatch.setattr("openace.binding.publisher.urlrequest.urlopen", fake_urlopen_500)

    t = UrllibTransport("http://host:8404/x")
    try:
        t.get_namespace("lane_data")
        assert False, "a 500 on a URL containing '404' must not be swallowed as namespace-absent"
    except TransportError:
        pass


def test_get_namespace_404_is_a_typed_exception_not_a_text_match():
    from openace.binding.publisher import NamespaceNotFound, TransportError

    assert issubclass(NamespaceNotFound, TransportError)


def test_a_raising_on_result_still_clears_in_flight():
    """A callback exception on the success/decline dispatch path must be treated as a failed attempt,
    not leave _in_flight stuck True forever (which would silently wedge every future request())."""
    t = MemTransport()
    threads = []
    calls = {"n": 0}

    def flaky_on_result(result):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("boom from on_result")

    pub = LaneDataPublisher(t, run_in_thread=lambda fn: threads.append(fn),
                            on_result=flaky_on_result, afc_present=False, generation=1)
    pub.request({"openace_tool_0": {"lane": "0"}}, 1)
    try:
        run_all(threads)
    except RuntimeError:
        pass                                              # the daemon-thread wrapper would swallow this

    assert pub._in_flight is False
    assert pub._pending is not None                       # restored so a retry can pick it up

    # A later request() must still start a worker instead of returning early on a stuck _in_flight.
    pub.request({"openace_tool_1": {"lane": "1"}}, 2)
    assert len(threads) > 0
