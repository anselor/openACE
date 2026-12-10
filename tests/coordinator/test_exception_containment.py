import pytest
from tests.klipper.fake_klippy import FakeCommandError


@pytest.mark.parametrize("exception_type", [RuntimeError, FakeCommandError])
def test_original_workflow_error_survives_abort_error_and_retains_hold(rig, monkeypatch, caplog, exception_type):
    coord, printer = rig["coord"], rig["printer"]
    original = exception_type("original workflow error")
    def broken_park(*args, **kwargs):
        raise original
    def broken_abort(*args, **kwargs):
        raise RuntimeError("abort cleanup failed")
    monkeypatch.setattr(printer, "park", broken_park)
    monkeypatch.setattr(coord, "abort", broken_abort)
    with pytest.raises(exception_type) as raised:
        coord.select_tool(0)
    assert raised.value is original
    assert "abort cleanup failed" in caplog.text
    statuses = coord.operation_manager.active_statuses()
    assert len(statuses) == 1
    assert coord.operation_manager.is_held(statuses[0].op_id)
    assert coord.operation_manager.motion_holds()
    assert coord.operation_manager.reservations.held_by(statuses[0].op_id)


def test_secondary_safety_error_during_abort_is_not_contained_as_internal(rig, monkeypatch):
    coord, printer = rig["coord"], rig["printer"]
    original = RuntimeError("original implementation error")
    safety = FakeCommandError("new safety error during abort")
    def broken_park(*args, **kwargs):
        raise original
    def broken_abort(*args, **kwargs):
        raise safety
    monkeypatch.setattr(printer, "park", broken_park)
    monkeypatch.setattr(coord, "abort", broken_abort)
    monkeypatch.setattr(printer, "is_safety_exception", lambda exc: isinstance(exc, FakeCommandError), raising=False)
    with pytest.raises(FakeCommandError) as raised:
        coord.select_tool(0)
    assert raised.value is safety
    assert coord.operation_manager.motion_holds()
    assert coord.operation_manager.active_statuses()


@pytest.mark.parametrize('workflow', ['select', 'unload'])
@pytest.mark.parametrize('primary_type,secondary_type,expected', [
    (RuntimeError, RuntimeError, 'original'),
    (FakeCommandError, RuntimeError, 'original'),
    (RuntimeError, FakeCommandError, 'secondary'),
    (FakeCommandError, FakeCommandError, 'original'),
])
def test_workflow_cleanup_uses_one_safety_precedence_policy(rig, monkeypatch, workflow,
                                                           primary_type, secondary_type, expected):
    coord, printer = rig['coord'], rig['printer']
    assert coord.select_tool(0).ok
    coord.current_tool = None          # PERF-01: as after a restart, so the re-select takes the full path
    original, secondary = primary_type('initial action failure'), secondary_type('abort failure')
    def action(*args, **kwargs):
        raise original
    def abort(*args, **kwargs):
        raise secondary
    monkeypatch.setattr(printer, 'set_temp', action)
    monkeypatch.setattr(printer, 'is_safety_exception', lambda exc: isinstance(exc, FakeCommandError), raising=False)
    monkeypatch.setattr(coord, 'abort', abort)
    selected = original if expected == 'original' else secondary
    with pytest.raises(type(selected)) as raised:
        coord.select_tool(0) if workflow == 'select' else coord.unload_head('h0')
    assert raised.value is selected
    statuses = coord.operation_manager.active_statuses()
    assert len(statuses) == 1
    assert coord.operation_manager.is_held(statuses[0].op_id)
    assert coord.operation_manager.motion_holds()
    assert coord.operation_manager.holder('head:h0') == statuses[0].op_id
    assert coord.operation_manager.holder('printer:motion') == statuses[0].op_id


@pytest.mark.parametrize('workflow', ['select', 'unload'])
def test_native_hold_callback_failure_takes_precedence_over_internal_action(rig, monkeypatch, workflow):
    coord, printer = rig['coord'], rig['printer']
    assert coord.select_tool(0).ok
    coord.current_tool = None          # PERF-01: as after a restart, so the re-select takes the full path
    original = RuntimeError('action implementation error')
    native = FakeCommandError('native error ending failed-cleanup scope')
    def action(*args, **kwargs):
        raise original
    def abort(*args, **kwargs):
        raise RuntimeError('abort bookkeeping failed')
    def end(*args, **kwargs):
        raise native
    monkeypatch.setattr(printer, 'set_temp', action)
    monkeypatch.setattr(printer, 'is_safety_exception', lambda exc: isinstance(exc, FakeCommandError), raising=False)
    monkeypatch.setattr(coord, 'abort', abort)
    monkeypatch.setattr(coord.operation_manager, 'end_printer', end)
    with pytest.raises(FakeCommandError) as raised:
        coord.select_tool(0) if workflow == 'select' else coord.unload_head('h0')
    assert raised.value is native
    statuses = coord.operation_manager.active_statuses()
    assert len(statuses) == 1 and coord.operation_manager.is_held(statuses[0].op_id)
    assert coord.operation_manager.holder('head:h0') == statuses[0].op_id


def test_completed_workflow_exception_cleanup_cannot_abort_a_successor(rig):
    from openace.coordinator.operations import Commit
    manager = rig['coord'].operation_manager
    operation = manager.open('old-cleanup', 'h0', 'test', ['head:h0'])
    operation.finish(Commit())
    successor = manager.open('new-cleanup', 'h0', 'test', ['head:h0'])
    calls = []
    assert manager.cleanup_exception('old-cleanup', RuntimeError('late failure'),
                                     lambda: calls.append('abort old scope'), 'test') is None
    assert calls == []
    assert manager.holder('head:h0') == successor.op_id
    assert [s.op_id for s in manager.active_statuses()] == [successor.op_id]
