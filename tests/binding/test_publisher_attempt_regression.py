import pytest
from openace.binding.publisher import LaneDataPublisher, TransportError


class FailingTransport:
    def get_namespace(self, ns):
        raise TransportError("boom")

    def post_item(self, ns, key, value):
        raise AssertionError("never reached")

    def delete_item(self, ns, key):
        raise AssertionError("never reached")


def test_a_transport_error_with_a_raising_callback_is_one_attempt_not_two():
    """A work cycle that fails in the transport AND again in the result callback is ONE failed attempt.

    Counting it twice skipped a backoff step and gave up a retry early, which an operator reading
    'retrying in 4s' in the log would never see happen.
    """
    seen = []

    def on_result(res):
        seen.append(res)
        raise RuntimeError("the binding's callback blew up")

    threads = []
    pub = LaneDataPublisher(FailingTransport(), run_in_thread=threads.append, on_result=on_result)
    pub.request({"openace_tool_0": {"lane": "0"}}, revision=1)
    delays = []
    for _ in range(4):
        fn = threads.pop(0)
        with pytest.raises(RuntimeError):
            fn()
        delays.append(seen[-1].retry_after)
        pub.retry()
    assert delays == [2.0, 4.0, 6.0, None]
