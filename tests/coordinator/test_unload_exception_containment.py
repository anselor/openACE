"""Coordinator correction-action error precedence proof; simulated ports only."""
import pytest
from tests.conftest import rig
from tests.klipper.fake_klippy import FakeCommandError


def test_unload_native_error_survives_abort_error_and_keeps_owned_hold(rig, monkeypatch):
    coord, printer = rig['coord'], rig['printer']
    assert coord.select_tool(0).ok
    original = FakeCommandError('native unload heater safety')
    def native(*args, **kwargs): raise original
    def abort(*args, **kwargs): raise RuntimeError('unload abort bookkeeping error')
    monkeypatch.setattr(printer, 'set_temp', native)
    monkeypatch.setattr(printer, 'is_safety_exception', lambda exc: isinstance(exc, FakeCommandError), raising=False)
    monkeypatch.setattr(coord, 'abort', abort)
    with pytest.raises(FakeCommandError) as raised:
        coord.unload_head('h0')
    assert raised.value is original
    statuses = coord.operation_manager.active_statuses()
    assert len(statuses) == 1 and coord.operation_manager.is_held(statuses[0].op_id)
