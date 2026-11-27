"""Delivery evidence outlives requests only while a client still needs it."""
from openace.transport.delivery import DeliveryJournal


def test_recent_delivery_history_is_bounded_without_evicting_claimed_start():
    journal = DeliveryJournal(recent_limit=3)
    journal.retain("active-assist", [1])
    journal.written(1, 1.0)
    for handle in range(2, 100):
        journal.written(handle, float(handle))
    assert len(journal.records) <= 4
    assert journal.state(1) == "written" and journal.time(1) == 1.0
    assert journal.state(2) == "unknown"
    journal.release("active-assist")
    assert len(journal.records) <= 3 and journal.time(1) is None


def test_pending_callback_and_blocked_writer_keep_delivery_evidence():
    journal = DeliveryJournal(recent_limit=1)
    journal.pin(1)  # request/result callback
    journal.pin(1)  # committed writer
    journal.failed(1)
    journal.unpin(1)  # timeout callback finished, writer still blocked
    journal.written(2, 2.0)
    assert journal.state(1) == "failed"
    journal.written(1, 3.0)  # actual late write takes precedence over timeout
    journal.unpin(1)
    journal.written(3, 4.0)
    assert journal.state(1) == "unknown"


def test_replacing_claim_releases_previous_start_and_cancellation_is_retained():
    journal = DeliveryJournal(recent_limit=0)
    journal.retain("slot0", [1])
    journal.cancelled(1)
    assert journal.cancelled_before_write(1)
    journal.retain("slot0", [2])
    assert not journal.cancelled_before_write(1)
    journal.failed(2)
    assert journal.state(2) == "failed"
    journal.release("slot0")
    assert journal.records == {}


def test_disconnect_failure_is_not_erased_by_uncommitted_completion():
    journal = DeliveryJournal()
    journal.failed(1)
    journal.cancelled(1)
    assert journal.state(1) == "failed"
    assert journal.cancelled_before_write(1)
