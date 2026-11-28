"""D19: idle wire status must not hide a driver's unconfirmed stop obligation."""
import pytest

from tests.klipper.test_full_extra import rig  # noqa: F401
from tests.klipper.test_qualify import booted, reverse_booted, refused


def test_pending_other_slot_stop_refuses_reverse_begin_before_any_action(rig):
    r = booted(rig)
    r.obj.store.loaded.mark_unknown('h0')
    r.printer.lookup_object('filament_switch_sensor filament0').set(True)
    r.run('_OPENACE_ZRU_PARK')
    r.run('M99109 S250 T0')
    driver = r.obj.units['ace0'].driver
    assert driver.stop(2, 'ace0:shutdown_stop:2').ok
    assert not r.obj.coordinator.stop_pending.get('ace0')
    refused(r, 'OPENACE_QUALIFY STAGE=unload_begin UNIT=ace0 SLOT=0 TEMP=250 LIMIT=120 CONFIRM=1',
            'unresolved stop')
    assert r.obj.coordinator.current_trial() is None


def test_stop_appearing_between_stages_refuses_first_pair_not_second(rig):
    r = reverse_booted(rig)
    driver = r.obj.units['ace0'].driver
    assert driver.stop(2, 'late:stop').ok
    macro = r.printer.lookup_object('gcode_macro _OPENACE_ZRU_RETRACT')
    before = len(macro.calls)
    refused(r, 'OPENACE_QUALIFY STAGE=unload_pair TRIAL=1 MM=1', 'unresolved stop')
    assert len(macro.calls) == before


def test_shutdown_followup_completed_before_wait_is_written_not_timed_out(rig):
    r = booted(rig)
    runtime = r.obj.units['ace0']
    result = runtime.driver.stop(0, 'fast-completed-stop')
    assert result.ok
    assert r.wait(lambda: not runtime.driver._stops, timeout=3)
    assert result.op_id not in runtime.driver.stop_request_ids
    r.obj.config.shutdown_stop_deadline = 0
    r.obj._await_shutdown_delivery([('ace0', 0, runtime.session, result)], 'late reporter')
    # One answer per stop, covering its follow-up too (the unit contract's StopStatus.delivery).
    assert r.obj.shutdown_stop_delivery['ace0'] == {result.op_id: 'written'}


def test_recovery_imports_driver_only_stop_obligation_and_confirms_every_slot(rig):
    r = booted(rig)
    c, driver = r.obj.coordinator, r.obj.units['ace0'].driver
    assert driver.stop(2, 'not-yet-in-coordinator').ok
    assert not c.stop_pending.get('ace0')
    r.run('OPENACE_RECOVER')
    assert not driver.stop_obligations()
    assert not c.stop_pending.get('ace0')


def test_driver_stop_obligation_blocks_select_before_heating_or_motion(rig):
    r = booted(rig)
    driver = r.obj.units['ace0'].driver
    assert driver.stop(2, 'select-pending-stop').ok
    before = list(r.device.moves)
    refused(r, 'OPENACE_SELECT TOOL=0', 'unresolved stop')
    assert r.device.moves == before


def test_recovery_clears_only_resolved_unexpected_motion_abort_scope(rig):
    """D24: a synthetic unexpected-stop owner has a terminal state too."""
    from openace.interfaces.types import EventKind
    r = booted(rig)
    c = r.obj.coordinator
    driver = r.obj.units['ace0'].driver
    reason = 'motion/error observed after confirmed stop; recovery required'
    driver._emit(EventKind.MOTION_FAULT, 'previous-stop',
                 {'slot': 2, 'unexpected_motion': True, 'stop_confirmed': False, 'reason': reason})
    assert c.operation_manager.abort_reason() == reason
    assert 'unexpected:ace0:2' in c.operation_manager.aborting_operations()
    observed = r.obj.get_status(0)['devices']['abort']['observations']
    assert len(observed) == 1 and not observed[0]['resolved']
    assert observed[0]['source'] == 'ace0' and observed[0]['slot'] == 2
    assert observed[0]['session'] == driver.snapshot().session
    assert observed[0]['seq'] > 0 and observed[0]['reason'] == reason
    # Unrelated loaded-head questions do not keep a resolved source abort latched.
    r.printer.lookup_object('filament_switch_sensor filament1').set(True)
    # (A hand-fed head whose sensor reads filament is settled as loaded since 2026-11-27, so this
    # no longer leaves a question behind.)
    r.run('OPENACE_RECOVER UNIT=ace0')
    r.run('OPENACE_RECOVER HEAD=h0')
    assert not c.stop_pending.get('ace0')
    assert not c.operation_manager.unresolved_status() and not c.operation_manager.reservations.all()
    assert not c.operation_manager.abort_reason(), c.operation_manager.aborting_operations()
    assert not c.abort_status()['scopes']
    assert c.abort_status()['observations'][0]['resolved']
    assert c.abort_status()['observations'][0]['reason'] == reason
    published = r.obj.get_status(0)['devices']['abort']
    assert not published['requested']
    assert published['observations'][0]['resolved']
    published['observations'][0]['reason'] = 'client mutation'
    assert c.abort_status()['observations'][0]['reason'] == reason
    r.run('OPENACE_QUALIFY UNIT=ace0 SLOT=0 STAGE=begin')
    assert c.current_trial().state == 'staged'


def test_recovery_of_unexpected_owner_does_not_clear_another_running_abort(rig):
    from openace.interfaces.types import EventKind
    r = booted(rig)
    c = r.obj.coordinator
    c.operation_manager.ensure('still-running', 'h1')
    driver = r.obj.units['ace0'].driver
    reason = 'motion/error observed after confirmed stop; recovery required'
    driver._emit(EventKind.MOTION_FAULT, 'previous-stop',
                 {'slot': 2, 'unexpected_motion': True, 'stop_confirmed': False, 'reason': reason})
    r.run('OPENACE_RECOVER UNIT=ace0')
    assert set(c.operation_manager.aborting_operations()) == {'still-running'}
    assert c.operation_manager.abort_reason() == reason


def test_recovery_keeps_unexpected_abort_with_unresolved_stop(rig):
    from openace.interfaces.types import EventKind
    r = booted(rig)
    c = r.obj.coordinator
    driver = r.obj.units['ace0'].driver
    driver._emit(EventKind.MOTION_FAULT, 'previous-stop',
                 {'slot': 2, 'unexpected_motion': True, 'stop_confirmed': False,
                  'reason': 'motion/error observed after confirmed stop; recovery required'})
    c._confirmed_stop = lambda *args, **kwargs: False
    refused(r, 'OPENACE_RECOVER UNIT=ace0', 'could not confirm stop')
    assert c.operation_manager.abort_reason() and 'unexpected:ace0:2' in c.operation_manager.aborting_operations()
    assert c.stop_pending['ace0'] and c.operation_manager.reservations.all()


def test_recovery_keeps_unexpected_abort_with_unresolved_printer_barrier(rig):
    from openace.interfaces.types import EventKind
    r = booted(rig)
    c = r.obj.coordinator
    driver = r.obj.units['ace0'].driver
    driver._emit(EventKind.MOTION_FAULT, 'previous-stop',
                 {'slot': 2, 'unexpected_motion': True, 'stop_confirmed': False,
                  'reason': 'motion/error observed after confirmed stop; recovery required'})
    c.operation_manager.hold_motion('unexpected:ace0:2', '', 'barrier unresolved')
    c.printer.verify_motion_stopped = lambda: (False, 'still unconfirmed')
    refused(r, 'OPENACE_RECOVER UNIT=ace0', 'still unconfirmed')
    assert not c.stop_pending.get('ace0')
    assert c.operation_manager.abort_reason() and 'unexpected:ace0:2' in c.operation_manager.aborting_operations()
    assert c.operation_manager.reservations.all() and c.operation_manager.motion_hold_reasons()


@pytest.mark.parametrize("new_error", [False, True])
def test_aborted_assist_recovery_distinguishes_stale_and_new_stop_obligation(rig, new_error):
    from tests.klipper.test_measure_path import assist_ready, PROBE_ASSIST
    from tests.klipper.fake_klippy import FakeCommandError
    import pytest
    r = assist_ready(rig, arrives=False)
    c = r.obj.coordinator
    clock = c.clock
    clock.schedule(clock.now() + .25, lambda: c.request_abort('operator abort'))
    with pytest.raises(FakeCommandError):
        r.run(PROBE_ASSIST)
    r.run('OPENACE_QUALIFY STAGE=abort TRIAL=1')
    r.run('OPENACE_RECOVER HEAD=h0')
    assert c.current_trial() is None
    assert not c.stop_pending.get('ace0')
    assert not c.units['ace0'].stop_obligations()
    r.run('OPENACE_RECOVER HEAD=h0 FORGET=1')
    r.run('OPENACE_QUALIFY STAGE=unload_begin UNIT=ace0 SLOT=1 TEMP=220 LIMIT=120 ACE_LIMIT=1000 CONFIRM=1')
    if new_error:
        before_seq = c.units['ace0'].snapshot().seq
        clock.schedule(clock.now() + .2, lambda: setattr(r.device.slots[0], 'state', 'feed_error'))
        refused(r, 'OPENACE_QUALIFY STAGE=unload_more TRIAL=2 MM=100', 'earlier stop')
        assert c.stop_pending.get('ace0')
        observations = c.abort_status()['observations']
        assert len(observations) == 1
        assert observations[0]['slot'] == 0 and observations[0]['seq'] > before_seq
        assert not observations[0]['resolved']
        r.run('OPENACE_RECOVER HEAD=h0')
        assert c.abort_status()['observations'][0]['resolved']
    else:
        r.run('OPENACE_QUALIFY STAGE=unload_more TRIAL=2 MM=100')
    assert not c.stop_pending.get('ace0')
    assert not c.units['ace0'].stop_obligations()
