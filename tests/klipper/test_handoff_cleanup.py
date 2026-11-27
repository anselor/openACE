import pytest
from openace.interfaces.faults import OpenACEFault, UNIT_COMMUNICATION
from tests.klipper.fake_klippy import FakeCommandError
from tests.klipper.test_recovery_track2 import paused_job
from tests.klipper.test_full_extra import rig  # noqa: F401


def test_original_vendor_safety_error_survives_failed_containment(rig, tmp_path, monkeypatch):
    r, pr, events = paused_job(rig, tmp_path)
    original = FakeCommandError('original vendor safety error')
    def vendor(gcmd): raise original
    def broken_hold(*args): raise RuntimeError('containment hold failed')
    monkeypatch.setattr(r.obj.coordinator, 'hold_external_printer_motion', broken_hold)
    with pytest.raises(FakeCommandError) as raised:
        r.obj.resume_transaction.run(r.printer.lookup_object('gcode')._make_command('RESUME'), vendor)
    assert raised.value is original
    assert r.obj.resume_transaction.pending.handoff_hold and pr.is_paused


def test_new_native_pause_safety_error_during_known_filament_containment_propagates(rig, tmp_path, monkeypatch):
    r, pr, events = paused_job(rig, tmp_path)
    safety = FakeCommandError('new native pause safety error')
    def vendor(gcmd):
        r.obj._refuse(gcmd, OpenACEFault(UNIT_COMMUNICATION, 'filament fault during handoff'))
    def broken_pause(gcmd): raise safety
    monkeypatch.setattr(pr, 'cmd_PAUSE', broken_pause)
    with pytest.raises(FakeCommandError) as raised:
        r.obj.resume_transaction.run(r.printer.lookup_object('gcode')._make_command('RESUME'), vendor)
    assert raised.value is safety
    assert r.obj.resume_transaction.pending.handoff_hold and pr.is_paused


def test_vendor_resume_return_move_is_settled_before_accepting_continuation(rig, tmp_path, monkeypatch):
    r, pr, events = paused_job(rig, tmp_path)
    record = r.obj.resume_transaction.pending
    native_wait = r.printer.lookup_object('toolhead').wait_moves
    observed = []
    def wait():
        if 'vendor_resume' in events:
            observed.append(r.obj.resume_transaction.pending is record)
        native_wait()
    monkeypatch.setattr(r.printer.lookup_object('toolhead'), 'wait_moves', wait)
    r.run('RESUME')
    assert observed == [True]
    assert not pr.is_paused and r.obj.resume_transaction.pending is None


def test_failed_return_barrier_retains_pause_and_motion_obligation(rig, tmp_path, monkeypatch):
    r, pr, events = paused_job(rig, tmp_path)
    record = r.obj.resume_transaction.pending
    native_wait = r.printer.lookup_object('toolhead').wait_moves
    def wait():
        if 'vendor_resume' in events:
            raise RuntimeError('return position not established')
        native_wait()
    monkeypatch.setattr(r.printer.lookup_object('toolhead'), 'wait_moves', wait)
    r.run('RESUME')
    assert pr.is_paused and r.obj.resume_transaction.pending is record
    assert record.handoff_hold
    assert r.obj.coordinator.operation_manager.motion_holds()
    assert 'STOP_UNCONFIRMED' in r.obj.get_status(0)['recovery']['blocking_flags']


def test_recovery_barrier_preserves_native_safety_error(rig, tmp_path, monkeypatch):
    r, pr, events = paused_job(rig, tmp_path)
    safety = FakeCommandError('native motion safety error')
    def wait(): raise safety
    monkeypatch.setattr(r.printer.lookup_object('toolhead'), 'wait_moves', wait)
    with pytest.raises(FakeCommandError) as raised:
        r.obj.printer_actions.verify_motion_stopped()
    assert raised.value is safety


@pytest.mark.parametrize('replacement', [False, True])
def test_old_failed_return_barrier_cannot_hold_cancelled_or_replacement_pause(rig, tmp_path, monkeypatch, replacement):
    r, pr, events = paused_job(rig, tmp_path)
    transaction = r.obj.resume_transaction
    previous = transaction.pending
    new_records = []
    def settle():
        transaction.clear()
        if replacement:
            r.obj._job_generation += 1
            new_records.append(transaction.retain(1))
        return False, 'old return barrier failed'
    monkeypatch.setattr(r.obj.printer_actions, 'settle_motion', settle)
    r.run('RESUME')
    assert events.count('vendor_resume') == 1
    assert not pr.is_paused  # no stale native pause after ownership was revoked
    assert not r.obj.coordinator.operation_manager.motion_holds()
    if replacement:
        assert transaction.pending is new_records[0]
        assert not transaction.pending.handoff_hold
    else:
        assert transaction.pending is None
    assert not previous.handoff_hold


def test_handoff_error_reporting_cannot_hide_native_pause_safety(rig, tmp_path, monkeypatch):
    r, pr, events = paused_job(rig, tmp_path)
    gcode = r.printer.lookup_object('gcode')
    command = gcode.create_gcode_command('RESUME', 'RESUME', {})
    safety = FakeCommandError('native safety re-pausing interrupted vendor handoff')
    reporting = RuntimeError('handoff response publication failed')
    def pause(gcmd):
        raise safety
    monkeypatch.setattr(pr, 'cmd_PAUSE', pause)
    respond = command.respond_raw
    def report(message):
        if 'original resume state could not be restored' in message:
            raise reporting
        return respond(message)
    command.respond_raw = report
    def vendor(gcmd):
        raise RuntimeError('ordinary vendor handoff failure')
    with pytest.raises(FakeCommandError) as raised:
        r.obj.resume_transaction.run(command, vendor)
    assert raised.value is safety
    assert pr.is_paused and r.obj.resume_transaction.pending.handoff_hold
    assert not r.obj.resume_transaction.running
