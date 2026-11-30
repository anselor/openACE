"""The Klipper layer asks for "finish the pull-back first" and reports whether the stop was held
(owner, 2026-11-29). What the coordinator then does with it: tests/coordinator/test_stop_after_pull_back.py."""
import json

import pytest

from tests.klipper.test_full_extra import rig  # noqa: F401


@pytest.fixture
def pulling_back(rig):
    """A booted printer whose coordinator has a selection in the middle of its pull-back."""
    r = rig()
    r.setup_map()
    host, c = r.obj, r.obj.coordinator
    op = c._op("select")
    assert c.operation_manager.open(op, "h0", "select", ["head:h0", "printer:motion"]) is not None
    c._stop_window = op                                    # what `_change_filament` sets as the unload starts
    host.operation = "select T1"
    host.progress.begin("select", head="h0", source="ace0:1", tool=1, op_id="change-1")
    yield r, host, c, op
    c.abort(op, "test over", "h0")
    host.operation = None


def test_a_stop_with_the_stop_intent_is_held_and_published(pulling_back):
    r, host, c, op = pulling_back
    answer = host.stop_operation("change-1", "stop pressed", "stop")
    assert answer == {"accepted": True, "reason": "", "deferred": True}
    assert c.stop_deferred() and c._deferred_stop == (op, "stop pressed")
    assert c.operation_manager.abort_reason() == ""        # nothing raised: the pull-back runs on
    assert host.coordinator.operator_stop is True and host.__dict__.get("_stop_intent") is None
    assert host.__dict__.get("_stopped_by_operator") is True
    row = host.progress.content()["operation"]
    assert row["stopping"] is True and row["result"] is None
    json.dumps(host.progress.content())
    # the second press is the person insisting: at once
    answer = host.stop_operation("change-1", "stop pressed again", "stop")
    assert answer == {"accepted": True, "reason": "", "deferred": False}
    assert not c.stop_deferred() and c.operation_manager.abort_reason(op) == "stop pressed again"
    assert "stopping" not in host.progress.content()["operation"]


def test_a_pause_intent_is_held_and_worded_as_a_pause(pulling_back):
    r, host, c, op = pulling_back
    answer = host.stop_operation("change-1", "pause pressed", "pause")
    assert answer["accepted"] is True and answer["deferred"] is True
    assert c.stop_deferred() and c.operation_manager.abort_reason() == ""
    assert c.operator_stop == "pause" and host.__dict__.get("_stop_intent") == "pause"
    # the record the coordinator makes at its decision point reads as today's pause
    c._pause(1, None, "stopped", "pause pressed", stopped=True)
    assert c.paused["reason"] == host.PAUSED_IN_CHANGE_TEXT
    c.paused = None


def test_a_stop_with_no_intent_is_immediate_as_before(pulling_back):
    r, host, c, op = pulling_back
    answer = host.stop_operation("change-1", "stop pressed")
    assert answer == {"accepted": True, "reason": "", "deferred": False}
    assert not c.stop_deferred() and c.operation_manager.abort_reason(op) == "stop pressed"
    assert "stopping" not in host.progress.content()["operation"]


def test_the_unscoped_webhook_can_ask_to_finish_the_pull_back(pulling_back):
    r, host, c, op = pulling_back
    webhooks = r.printer.lookup_object("webhooks")
    reply = webhooks.call("openace/abort", {"reason": "print stop", "finish_unload": True})
    assert reply == {"aborting": True, "reason": "print stop", "deferred": True}
    assert c.stop_deferred() and c.operation_manager.abort_reason() == ""
    assert host.progress.content()["operation"]["stopping"] is True
    reply = webhooks.call("openace/abort", {"reason": "print stop"})       # without it: immediate
    assert reply == {"aborting": True, "reason": "print stop", "deferred": False}
    assert not c.stop_deferred() and c.operation_manager.abort_reason(op) == "print stop"


def test_the_scoped_webhook_reports_deferred(pulling_back):
    r, host, c, op = pulling_back
    webhooks = r.printer.lookup_object("webhooks")
    reply = webhooks.call("openace/abort", {"id": "change-1", "reason": "pause", "intent": "pause"})
    assert reply == {"aborting": True, "reason": "pause", "deferred": True}
    reply = webhooks.call("openace/abort", {"id": "someone-else", "reason": "pause", "intent": "pause"})
    assert reply["aborting"] is False and reply["deferred"] is False
    assert c.stop_deferred()                               # a refused request changes nothing


def test_outside_a_pull_back_the_option_changes_nothing(rig):
    r = rig()
    r.setup_map()
    host, c = r.obj, r.obj.coordinator
    reply = r.printer.lookup_object("webhooks").call("openace/abort", {"reason": "x", "finish_unload": True})
    assert reply["deferred"] is False and not c.stop_deferred()
    assert host.abort_operation("CANCEL_PRINT") == host.abort_operation("CANCEL_PRINT", finish_unload=True)
    assert c.operation_manager.abort_reason() == ""        # nothing in flight: nothing latched


def test_the_finished_operation_no_longer_says_stopping(pulling_back):
    r, host, c, op = pulling_back
    host.stop_operation("change-1", "stop pressed", "stop")
    host.progress.finish("stopped", "stopped by the operator")
    assert "stopping" not in host.progress.content()["operation"]
