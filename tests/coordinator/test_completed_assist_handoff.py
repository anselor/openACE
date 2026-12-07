"""Simulated-buffer assist remains live after completed workflow handoff fails."""
import pytest
from tests.conftest import rig
from tests.coordinator.test_buffer_assist import buffer
from openace.interfaces.types import OpResult
from tests.klipper.fake_klippy import FakeCommandError


def test_completed_select_handoff_failure_does_not_leave_unleased_live_assist(buffer, monkeypatch):
    c, unit = buffer['coord'], buffer['unit']
    failure = RuntimeError('assist lease handoff failed')
    def restore(*args, **kwargs): raise failure
    monkeypatch.setattr(c.operation_manager, 'restore_lease', restore)
    with pytest.raises(RuntimeError) as caught:
        c.select_tool(0)
    assert caught.value is failure
    owner = c.buffer_owners.get('h0')
    assert unit.snapshot().slots[0].motion != 'assisting', (
        owner.status().as_dict() if owner is not None else None,
        c.operation_manager.reservations.held_by(owner.owner_id) if owner is not None else None,
        c.operation_manager.active_statuses())


def test_failed_handoff_and_unconfirmed_stop_keep_independent_owner_lease(buffer, monkeypatch):
    c, unit = buffer['coord'], buffer['unit']
    original = RuntimeError('lease handoff failed')
    assist = unit.assist
    def assist_reply(slot, on, op, **kwargs):
        return assist(slot, on, op, **kwargs) if on else OpResult(False, op, 'stop rejected')
    def handoff(*args, **kwargs):
        # Preparation must succeed: inject only after the workflow releases its lease.
        monkeypatch.setattr(unit, 'assist', assist_reply)
        monkeypatch.setattr(unit, 'stop', lambda slot, op: OpResult(False, op, 'stop rejected'))
        raise original
    monkeypatch.setattr(c.operation_manager, 'restore_lease', handoff)
    with pytest.raises(RuntimeError) as caught:
        c.select_tool(0)
    assert caught.value is original
    owner = c.buffer_owners['h0']
    assert owner.state == 'uncertain'
    assert c.operation_manager.is_held(owner.owner_id)
    # A failed blocking stop may itself hold the unit lease. Both independent
    # records remain held; the unit must never become available for motion.
    holder = c.operation_manager.holder('unit:ace0')
    assert holder is not None and c.operation_manager.is_held(holder)
    assert c.stop_pending.get('ace0')
    assert c.assist_alerts()[0]['severity'] == 'critical'
    assert not any(s.op_id == owner.abort_scope for s in c.operation_manager.active_statuses())


def test_completed_cleanup_does_not_stop_an_owner_from_another_scope(buffer):
    c, unit = buffer['coord'], buffer['unit']
    assert c.select_tool(0).ok
    owner = c.buffer_owners['h0']
    calls = list(unit.calls)
    c._cleanup_unhanded_assist('obsolete-select')
    assert c.buffer_owners['h0'] is owner
    assert unit.calls == calls and unit.snapshot().slots[0].motion == 'assisting'
    assert c.operation_manager.holder('unit:ace0') == owner.owner_id


def test_native_error_during_unhanded_owner_stop_survives_internal_handoff_error(buffer, monkeypatch):
    c, unit, printer = buffer['coord'], buffer['unit'], buffer['printer']
    original, native = RuntimeError('handoff failed'), FakeCommandError('native stop failure')
    def native_stop(*args, **kwargs):
        raise native
    def handoff(*args, **kwargs):
        # Driver communication exceptions become stop results; a native printer
        # error escaping the executor must retain its safety precedence.
        monkeypatch.setattr(c.motion_executor, 'stop', native_stop)
        raise original
    monkeypatch.setattr(c.operation_manager, 'restore_lease', handoff)
    monkeypatch.setattr(printer, 'is_safety_exception', lambda exc: isinstance(exc, FakeCommandError), raising=False)
    with pytest.raises(FakeCommandError) as caught:
        c.select_tool(0)
    assert caught.value is native
    owner = c.buffer_owners['h0']
    assert owner.state == 'uncertain' and c.operation_manager.is_held(owner.owner_id)
    assert c.operation_manager.holder('unit:ace0') == owner.owner_id
