"""Manual disposition of uncertain WM motion; never infer completion from RECOVER."""
from tests.klipper.test_full_extra import rig
from tests.klipper.test_wm_staged_resume_operational import actual_wm_resume, tail_counts
from tests.klipper.fake_klippy import FakeCommandError
import pytest


@pytest.mark.parametrize('stage, macro_name, stopped_counts', [
    ('retract', 'E_axis_move', (1, 0)), ('wipe', 'WIPE_NOZZLE', (1, 4))])
@pytest.mark.parametrize('invalidation', [None, 'identity', 'disconnect'])
def test_partial_motion_requires_explicit_repair_then_continues_file(rig, tmp_path,
                                            stage, macro_name, stopped_counts, invalidation):
    r, pr, gcode, native, events = actual_wm_resume(rig, tmp_path)
    macro = r.printer.lookup_object('gcode_macro ' + macro_name)
    original = macro.on_call
    def interrupted(gcmd):
        original(gcmd)
        # The helper queued E but never returned normally. RECOVER cannot prove
        # how much ran, even when its later stop and motion barrier succeed.
        r.obj.units['ace0'].driver.close('ACE lost while E helper was submitted')
        assert r.wait(lambda: r.obj._pending_fault is not None)
        # Inject the owned boundary interruption before the helper returns;
        # arbitrary Python exceptions in native dispatch invoke Klipper shutdown
        # and are intentionally outside a recoverable partial-motion case.
        r.obj.resume_transaction.command_checkpoint(gcmd)()
    macro.on_call = interrupted
    r.run('RESUME')
    record = r.obj.resume_transaction.pending
    assert pr.is_paused and record is not None
    receipt = record.continuation.status()['stages'][stage]
    assert receipt['state'] == 'uncertain' and receipt['travel_unknown']
    assert tail_counts(r) == stopped_counts
    macro.on_call = original
    r.run('OPENACE_RECOVER HEAD=h0 CONFIRM=1 UNIT=ace0 SLOT=0')
    r.run('RESUME')
    assert pr.is_paused and tail_counts(r) == stopped_counts, 'RECOVER erased uncertain motion'
    with pytest.raises(FakeCommandError, match='repair is blocked'):
        r.run('OPENACE_CONFIRM_RESUME_REPAIR STAGE=%s CONFIRM=1' % stage)
    assert record.continuation.status()['stages'][stage]['state'] == 'uncertain'
    # The refused handoff stops its prepared assist. Reconcile that stop before
    # confirming manual repair. Confirmation itself does not start assist;
    # the subsequent RESUME owns that prerequisite.
    r.run('OPENACE_RECOVER HEAD=h0 CONFIRM=1 UNIT=ace0 SLOT=0')
    with pytest.raises(FakeCommandError, match='literal CONFIRM=1'):
        r.run('OPENACE_CONFIRM_RESUME_REPAIR STAGE=%s' % stage)
    r.run('OPENACE_CONFIRM_RESUME_REPAIR STAGE=%s CONFIRM=1' % stage)
    repaired = record.continuation.status()['stages'][stage]
    assert repaired['state'] == 'operator_repaired' and repaired['travel_unknown'], '\n'.join(gcode.responses[-5:])
    assert repaired['evidence']['repair']['disposition'] == 'operator_repaired'
    if invalidation:
        old_revision = r.obj.resume_transaction.repair_revision(record)
        if invalidation == 'identity':
            r.run('OPENACE_SET_FILAMENT HEAD=h0 UNIT=ace0 SLOT=0 MATERIAL=PLA TEMP=210 COLOR=00FF00')
        else:
            old_driver = r.obj.units['ace0'].driver
            r.obj.units['ace0'].driver.close('new fault after manual repair')
            assert r.wait(lambda: r.obj._pending_fault is not None)
            r.run('OPENACE_RECOVER HEAD=h0 CONFIRM=1 UNIT=ace0 SLOT=0')
            # Reopen replaces the driver; its transport may legitimately start
            # numbering sessions at one again. Do not assume lifetime IDs.
            assert r.obj.units['ace0'].driver is not old_driver
        assert r.obj.resume_transaction.repair_revision(record) != old_revision
        r.run('RESUME')
        assert pr.is_paused and tail_counts(r) == stopped_counts
        expired = record.continuation.status()['stages'][stage]
        assert expired['state'] == 'uncertain' and expired['travel_unknown']
        assert 'expired' in expired['reason']
        r.run('OPENACE_RECOVER HEAD=h0 CONFIRM=1 UNIT=ace0 SLOT=0')
        r.run('OPENACE_CONFIRM_RESUME_REPAIR STAGE=%s CONFIRM=1' % stage)
    r.run('RESUME')
    assert not pr.is_paused and r.obj.resume_transaction.pending is None
    assert tail_counts(r) == (1, 4), 'repair disposition repeated uncertain extrusion'
    r.printer.lookup_object('virtual_sdcard').run_sd_line(gcode, 'G1 X7 Y8')
    assert r.printer.lookup_object('gcode_move').gcode_position[:2] == [7., 8.]
