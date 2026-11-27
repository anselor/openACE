import pytest

from openace.interfaces.types import ASSIST_BUFFER, AssistCaps, Event, EventKind, OpResult
from openace.coordinator.operations import Abort, Commit, HoldForOperator
from openace.model.expectations import ExpectationSet, ToolExpectation

from .helpers import EMPTY_FOOTPRINT, operation_footprint

TRIAL_KEYS = ["head:h0", "printer:motion", "unit:ace0"]


def _count_printer_operations(printer, monkeypatch):
    counts = {"begin": 0, "end": 0}
    begin, end = printer.begin_operation, printer.end_operation
    def counted_begin(*args, **kwargs):
        counts["begin"] += 1
        return begin(*args, **kwargs)
    def counted_end(*args, **kwargs):
        counts["end"] += 1
        return end(*args, **kwargs)
    monkeypatch.setattr(printer, "begin_operation", counted_begin)
    monkeypatch.setattr(printer, "end_operation", counted_end)
    return counts


def _assert_balanced(counts):
    assert counts["begin"] == counts["end"], counts


def _fail_feed_after_motion(rig):
    rig["unit"].filament_reaches_head_at_mm[0] = 5000
    return rig["coord"].select_tool(0)


def _reject_stops(unit, monkeypatch):
    monkeypatch.setattr(unit, "stop", lambda slot, op: OpResult(False, op, "stop rejected"))


def _abort_during_feed(rig, monkeypatch, unresolved=False):
    c, unit = rig["coord"], rig["unit"]
    unit.filament_reaches_head_at_mm[0] = 5000
    real_feed = unit.feed
    def feed(slot, mm, timeout, op):
        result = real_feed(slot, mm, timeout, op)
        c.request_abort("operator requested abort")
        return result
    monkeypatch.setattr(unit, "feed", feed)
    if unresolved:
        _reject_stops(unit, monkeypatch)
    return c.select_tool(0)


def test_successful_swap_releases_selection_but_keeps_distinct_assist_lease(rig, monkeypatch):
    c, unit = rig["coord"], rig["unit"]
    unit.declare(assist=AssistCaps(kind=ASSIST_BUFFER, required_while_loading=True))
    counts = _count_printer_operations(rig["printer"], monkeypatch)
    first = c.select_tool(0)
    assert first.ok, first.reason
    second = c.select_tool(1)
    assert second.ok, second.reason
    assert operation_footprint(c, first.op_id) == EMPTY_FOOTPRINT
    owner = c.buffer_owners["h0"]
    assert owner["id"] not in (first.op_id, second.op_id)
    assert owner.abort_scope is None
    assert c.operation_manager.reservations.holder("unit:ace0") == owner["id"]
    _assert_balanced(counts)
    assert operation_footprint(c, second.op_id) == EMPTY_FOOTPRINT


def test_real_failure_after_motion_with_confirmed_stops_cleans_and_persists_unknown(rig, monkeypatch):
    counts = _count_printer_operations(rig["printer"], monkeypatch)
    out = _fail_feed_after_motion(rig)
    assert not out.ok and out.stage == "feed"
    assert operation_footprint(rig["coord"], out.op_id) == EMPTY_FOOTPRINT
    assert rig["loaded"].is_held_unknown("h0")
    assert rig["loaded"].persistable()["h0"].state == "unknown"
    _assert_balanced(counts)


def test_real_failure_with_unconfirmed_stop_keeps_recovery_footprint(rig, monkeypatch):
    _reject_stops(rig["unit"], monkeypatch)
    out = _fail_feed_after_motion(rig)
    assert not out.ok
    footprint = operation_footprint(rig["coord"], out.op_id)
    assert footprint["head"] == "h0"
    assert footprint["unresolved_units"] == ["ace0"]
    assert footprint["held_after_abort"]
    assert footprint["reservation_keys"] == TRIAL_KEYS


@pytest.mark.parametrize("unresolved", [False, True], ids=["confirmed", "unresolved"])
def test_external_abort_during_real_selection_has_expected_terminal_footprint(rig, monkeypatch, unresolved):
    counts = _count_printer_operations(rig["printer"], monkeypatch)
    out = _abort_during_feed(rig, monkeypatch, unresolved)
    assert not out.ok and "abort" in out.reason
    footprint = operation_footprint(rig["coord"], out.op_id)
    if unresolved:
        assert footprint["unresolved_units"] == ["ace0"]
        assert footprint["held_after_abort"]
        assert footprint["reservation_keys"] == TRIAL_KEYS
    else:
        assert footprint == EMPTY_FOOTPRINT
    _assert_balanced(counts)


def test_late_matching_printer_evidence_clears_motion_hold_and_operation(rig):
    c = rig["coord"]
    op, sub = "architecture-op", "architecture-op:park"
    assert c.operation_manager.reservations.acquire(TRIAL_KEYS, op)
    c.operation_manager.ensure(op, "h0")
    c._register_submission(sub, op, rig["printer"]._session)
    c.operation_manager.hold_motion(op, sub, "barrier unknown")
    c.operation_manager.hold(op)
    assert operation_footprint(c, op)["motion_uncertain"] == "barrier unknown"
    c.on_printer_event(Event(EventKind.ACTION_DONE, "printer", rig["printer"]._session,
                             999, sub, {"motion": "stopped"}))
    assert operation_footprint(c, op) == EMPTY_FOOTPRINT


def test_supervised_qualification_stop_retains_trial_lease_but_ends_stage_op(rig, monkeypatch):
    from tests.coordinator.test_qualify import begin, stage
    counts = _count_printer_operations(rig["printer"], monkeypatch)
    assert begin(rig).ok
    out = stage(rig, "stop")
    assert out.ok, out.reason
    trial = rig["coord"].current_trial()
    assert trial is not None and trial.state == "stopped"
    assert rig["coord"].operation_manager.reservations.held_by(trial.op) == TRIAL_KEYS
    assert out.op_id not in rig["coord"].operation_manager.heads_status()
    assert operation_footprint(rig["coord"], out.op_id) == EMPTY_FOOTPRINT
    _assert_balanced(counts)


def test_measure_stop_clears_credit_and_candidate_and_retains_supervised_hold(rig, monkeypatch):
    from tests.coordinator.test_measure_path import begin, setup
    c, _printer, _unit = setup(rig)
    counts = _count_printer_operations(rig["printer"], monkeypatch)
    begin(rig)
    trial = c.current_trial()
    held = c.operation_manager.reservations.held_by(trial.op)
    trial.probe_credit_remaining = 17
    trial.candidate = {"path_clear_mm": 42}
    out = c.qualify("stop", trial=1)
    assert out.ok, out.reason
    assert trial.probe_credit_remaining == 0 and trial.candidate is None
    assert c.operation_manager.reservations.held_by(trial.op) == held
    assert out.op_id not in c.operation_manager.heads_status()
    _assert_balanced(counts)


def test_failed_recovery_keeps_original_hold_and_question_without_partial_release(rig, monkeypatch):
    _reject_stops(rig["unit"], monkeypatch)
    out = _fail_feed_after_motion(rig)
    before = operation_footprint(rig["coord"], out.op_id)
    report = rig["coord"].recover(head="h0")
    assert not report.ok and report.questions
    assert operation_footprint(rig["coord"], out.op_id) == before


def test_failed_persistent_assist_stop_keeps_uncertain_owner_lease_and_obligation(rig, monkeypatch):
    c, unit = rig["coord"], rig["unit"]
    unit.declare(assist=AssistCaps(kind=ASSIST_BUFFER, required_while_loading=True))
    assert c.select_tool(0).ok
    owner = c.buffer_owners["h0"]["id"]
    monkeypatch.setattr(unit, "assist", lambda slot, enabled, op: OpResult(False, op, "refused"))
    assert "OPENACE_RECOVER" in c.assist_off("h0")
    assert c.buffer_owners["h0"]["state"] == "uncertain"
    assert c.operation_manager.reservations.holder("unit:ace0") == owner
    assert c.operation_manager.unresolved_status()[owner] == {"ace0"}
    assert c.stop_pending["ace0"]


@pytest.mark.parametrize("path", ["success", "preflight", "confirmed_failure", "confirmed_abort"])
def test_named_paths_without_reported_hold_leave_no_operation_footprint(rig, monkeypatch, path):
    counts = _count_printer_operations(rig["printer"], monkeypatch)
    if path == "success":
        out = rig["coord"].select_tool(0)
    elif path == "preflight":
        exps = ExpectationSet(); exps.reset(declared=True)
        exps.set(ToolExpectation(0, material="PETG", temp=240, nozzle=0.4))
        rig["coord"].set_job(None, exps)
        out = rig["coord"].select_tool(0)
    elif path == "confirmed_failure":
        out = _fail_feed_after_motion(rig)
    else:
        out = _abort_during_feed(rig, monkeypatch, False)
    assert operation_footprint(rig["coord"], out.op_id) == EMPTY_FOOTPRINT
    assert getattr(rig["printer"], "operation_s", None) is None
    _assert_balanced(counts)


@pytest.mark.parametrize("path, decision", [
    ("success", Commit),
    ("failure", Abort),
    ("unresolved", HoldForOperator),
])
def test_selection_terminal_paths_use_typed_decisions(rig, monkeypatch, path, decision):
    manager = rig["coord"].operation_manager
    real_finish = manager.finish
    seen = []
    def finish(op_id, terminal, after_release=None):
        seen.append((op_id, terminal))
        return real_finish(op_id, terminal, after_release=after_release)
    monkeypatch.setattr(manager, "finish", finish)
    if path != "success":
        rig["unit"].filament_reaches_head_at_mm[0] = 5000
    if path == "unresolved":
        _reject_stops(rig["unit"], monkeypatch)
    out = rig["coord"].select_tool(0)
    assert out.ok is (path == "success")
    own = [terminal for op_id, terminal in seen if op_id == out.op_id]
    assert len(own) == 1 and isinstance(own[0], decision)
