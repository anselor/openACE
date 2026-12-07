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


def test_a_pause_during_the_tip_is_held_then_stops_before_any_pull_back(rig):
    """UX-07 (owner, 2026-12-07; hardware int-13: a Pause 5 s into "Shaping the tip" ran the tip, then a
    40 s pull-back, and paused 87 s after the press). The tip finishes; nothing is pulled back."""
    from openace.protocol.v2 import FEED_MODE_ROLLBACK
    from tests.klipper.klipper_helpers import booted
    from tests.klipper.test_tip_independence import swap
    r = booted(rig, extra='[openace_path ace0:0]\npath_clear_mm: 75\n')
    host = r.obj
    adapter = host.coordinator.printer
    webhooks = r.printer.lookup_object("webhooks")
    seen = {}
    real_segment = adapter.run_tip_segment
    real_retract = adapter.retract
    retracts = []

    def segment(head, moves, op_id):
        if "answer" not in seen and host.progress.running():
            op = host.progress.operation["id"]
            seen["answer"] = webhooks.call("openace/abort", {"id": op, "reason": "pause", "intent": "pause"})
            seen["stopping"] = host.progress.content()["operation"].get("stopping")
            seen["step"] = host.progress.content()["operation"].get("step")
        return real_segment(head, moves, op_id)

    def retract(head, mm, op_id):
        retracts.append((head, mm, op_id))
        return real_retract(head, mm, op_id)
    moves_at_second = {}
    pauses = []
    real_pause = host.coordinator._pause

    def pause(*args, **kwargs):
        out = real_pause(*args, **kwargs)
        pauses.append(dict(host.coordinator.paused or {}))
        return out
    host.coordinator._pause = pause

    def arm():
        adapter.run_tip_segment = segment
        adapter.retract = retract
        moves_at_second["n"] = len(r.device.moves)
    try:
        swap(r, before_second=arm)
    except Exception:
        pass                                               # the selection ends stopped
    assert seen["answer"] == {"aborting": True, "reason": "pause", "deferred": True}
    assert seen["stopping"] is True and seen["step"] == "tip_shape"
    row = host.progress.content()["operation"]
    assert row["result"] == "stopped" and "stopping" not in row
    assert pauses and pauses[-1]["stage"] == "stopped" and pauses[-1]["reason"] == host.PAUSED_IN_CHANGE_TEXT
    assert retracts == []                                  # no extruder reverse
    after = r.device.moves[moves_at_second["n"]:]
    assert not [m for m in after if m[2] == FEED_MODE_ROLLBACK and m[0] == 0 and m[1] > 5], after
    assert host.coordinator.loaded.get("h0").destination.slot == 0      # still in the head
