"""D14 command guard and registration through the booted Klipper extra."""
import pytest

from tests.klipper.fake_klippy import FakeCommandError
from tests.klipper.test_full_extra import rig  # noqa: F401


def test_registered_assist_off_is_idempotent_without_motion_enable(rig):
    r = rig(motion='false')
    assert 'OPENACE_ASSIST_OFF' in r.obj._openace_registered
    assert r.obj.coordinator is not None
    before = r.obj.store.loaded.get('h0')
    r.run('OPENACE_ASSIST_OFF HEAD=h0')
    r.run('OPENACE_ASSIST_OFF HEAD=h0')
    assert r.obj.operation is None
    assert r.obj.store.loaded.get('h0') == before
    assert not r.obj.coordinator.buffer_owners


@pytest.mark.parametrize('established', [False, True])
def test_assist_off_synchronously_refuses_active_and_unestablished_print(rig, established):
    r = rig()
    ps = r.printer.lookup_object('print_stats')
    ps.note_start()
    if established:
        r.obj.job_active = True
        r.obj._job_established = True
    def forbidden(head):
        pytest.fail('assist stop dispatched during print')
    r.obj.coordinator.assist_off = forbidden
    with pytest.raises(FakeCommandError, match='active/unestablished print'):
        r.run('OPENACE_ASSIST_OFF HEAD=h0')
    assert r.obj.job_active


def test_assist_off_refuses_binding_operation_without_touching_it(rig):
    r = rig()
    r.obj.operation = 'reconnecting ace0'
    with pytest.raises(FakeCommandError, match='reconnecting ACE A is in progress'):
        r.run('OPENACE_ASSIST_OFF HEAD=h0')
    assert r.obj.operation == 'reconnecting ace0'


def test_assist_off_coordinator_failure_clears_binding_operation(rig):
    r = rig()
    r.obj.coordinator._mark_stop_pending('ace0')
    with pytest.raises(FakeCommandError, match='try again'):
        r.run('OPENACE_ASSIST_OFF HEAD=h0')
    assert r.obj.operation is None
    assert r.obj.coordinator.stop_pending['ace0']
