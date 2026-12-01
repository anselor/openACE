"""Composed manual-print containment -> explicit correction -> continuation.

The failing target port publishes an accepted ACTION_FAILED/unknown-motion receipt;
no Python/native exception is relabeled as that receipt. Source recovery and printer
holds use public workflows. No coordinator, recovery result, or hold is fabricated.
"""
from tests.klipper.klipper_helpers import remembered
import json

import pytest

from openace.interfaces.types import OpResult
from openace.model.topology import Destination
from tests.klipper.fake_klippy import FakeCommandError
from tests.klipper.test_zero_unit_runtime import manual_printer

def test_paused_manual_prime_unknown_motion_corrected_then_same_job_continues(
        manual_printer, tmp_path, monkeypatch):
    r = manual_printer()
    r.prepare_heads()
    native, starts = r.install_print()
    path = tmp_path / 'manual-prime-cycle.gcode'
    path.write_text('T0\nG1 X7 Y8\n')
    r.run('SDCARD_PRINT_FILE FILENAME="%s" OPENACE_MAP="[[0,2]]"' % path)
    sd = r.printer.lookup_object('virtual_sdcard')
    sd.run_sd_line(r.gcode, 'T0')
    before = r.obj.store.loaded.get('h2')
    assert before.verified and before.destination == Destination('h2')
    generation, job = r.obj._job_generation, r.obj._job_identity()
    sd.run_sd_line(r.gcode, 'PAUSE')
    assert native.is_paused and not sd.is_active()
    pause_record = r.obj.resume_transaction.pending
    assert pause_record.required_tool == 0
    # Actual public preparation heats the parked, mounted head after PAUSE cooled it.
    r.run('OPENACE_LOAD_DIRECT HEAD=h2 TEMP=212')
    actions = r.obj.printer_actions
    original_extrude, original_barrier = actions.extrude, actions._barrier
    toolhead = r.printer.lookup_object('toolhead')
    helper = r.printer.lookup_object('gcode_macro _OPENACE_ZRU_EXTRUDE')
    monkeypatch.setattr(helper, 'on_call', lambda command: r.gcode.run(
        'G1 E%d F100' % command.get_int('MM')))
    submissions = []

    def unconfirmed_barrier():
        return RuntimeError('modeled target barrier cannot establish stopped motion')

    def accepted_unknown_prime(head, mm, operation):
        submissions.append(mm)
        r.gcode.run_script_from_command('_OPENACE_ZRU_EXTRUDE MM=%d' % mm)
        assert actions._barrier() is not None
        # This is the target's allowed asynchronous failure contract, not an exception.
        actions._fail(operation, 'extrude', head, 'prime barrier unconfirmed', motion='unknown')
        return OpResult(True, operation)

    monkeypatch.setattr(actions, '_barrier', unconfirmed_barrier)
    monkeypatch.setattr(actions, 'extrude', accepted_unknown_prime)
    with pytest.raises(FakeCommandError, match='unconfirmed'):
        r.run('OPENACE_LOAD_DIRECT HEAD=h2 DONE=1 PRIME=25')
    assert submissions == [10], 'failure continued priming or credited an unconfirmed step'
    assert native.is_paused and not sd.is_active()
    assert r.obj.resume_transaction.pending is pause_record
    assert r.obj.store.loaded.get('h2').state == 'unknown'
    assert r.obj.coordinator.operation_manager.motion_holds()
    assert r.obj.operation is None and not r.obj.coordinator.has_aborting_operations()
    held = r.obj.get_status(r.printer.get_reactor().monotonic())
    # Ordinary RESUME must not quietly repair unknown prime travel or replay it.
    r.run('RESUME')
    assert native.is_paused and not sd.is_active()
    assert r.obj.store.loaded.get('h2').state == 'unknown'
    assert r.obj.coordinator.operation_manager.motion_holds()
    assert submissions == [10]
    # Explicit modeled operator correction: stop/settle the physical toolhead and
    # inspect the hand-fed strand still belonging to h2. Restore the actual target
    # barrier, then provide that source confirmation through the public command.
    monkeypatch.setattr(actions, '_barrier', original_barrier)
    monkeypatch.setattr(actions, 'extrude', original_extrude)
    r.printer.lookup_object('filament_switch_sensor filament2').set(True)
    waits = toolhead.waits
    remembered(r.obj, 'h2')
    r.run('OPENACE_RECOVER HEAD=h2')
    assert toolhead.waits > waits, 'source confirmation bypassed fresh motion-stop verification'
    assert not r.obj.coordinator.operation_manager.motion_holds()
    assert r.obj.store.loaded.get('h2').verified
    assert r.obj.store.loaded.get('h2').destination == before.destination
    r.run('RESUME')
    assert not native.is_paused and sd.is_active()
    assert r.obj.resume_transaction.pending is None
    assert r.obj._job_generation == generation and r.obj._job_identity() == job
    assert r.obj.store.loaded.get('h2').verified
    assert r.obj.store.loaded.get('h2').destination == before.destination
    assert not r.obj.coordinator.operation_manager.statuses()
    assert not r.obj.coordinator.has_unconfirmed_printer_motion()
    assert r.obj.units == {} and r.unit_calls == []
    assert submissions == [10] and len(helper.calls) == 1, 'RESUME replayed manual priming'
    sd.run_sd_line(r.gcode, 'G1 X7 Y8')
    assert r.printer.lookup_object('gcode_move').gcode_position[:2] == [7., 8.]
    assert len(starts) == 1
    (tmp_path / 'paused-manual-prime-cycle.json').write_text(json.dumps({'scope': 'zero-unit paused manual-prime correction',
                                   'generation': generation, 'job_identity': job,
                                   'submitted_prime_mm': submissions,
                                   'manual_prime_helper_calls': len(helper.calls),
                                   'held': held,
                                   'continued': r.obj.get_status(r.printer.get_reactor().monotonic()),
                                   'next_xy': [7., 8.]}, indent=2) + '\n')
