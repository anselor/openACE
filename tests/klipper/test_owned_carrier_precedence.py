"""Actual target/host exception ports; physical motion is isolated in these tests."""
import pytest
from tests.klipper.test_full_extra import rig  # noqa: F401
from tests.klipper.test_recovery_track2 import paused_job
from tests.klipper.loader import load_extra
from tests.klipper.fake_klippy import FakeCommandError
from openace.interfaces.faults import OpenACEFault, UNIT_COMMUNICATION


@pytest.mark.parametrize('kind', ['SelectionInterrupted', 'ResumeInterrupted'])
@pytest.mark.parametrize('secondary', ['barrier_error', 'restore_error', None])
def test_boundary_carrier_preserved_unless_native_safety_supersedes_it(rig, kind, secondary):
    r = rig()
    target = r.obj.printer_actions
    fault = OpenACEFault(UNIT_COMMUNICATION, 'owned filament interruption')
    carrier = getattr(r.obj, kind)(fault.describe())
    carrier.fault = fault
    carrier.attempt = r.obj.resume_transaction.retain(0)
    safety = FakeCommandError('native safety from ' + str(secondary))
    outcome = load_extra('openace_printer_base').ScriptFailure(
        'isolated script interruption', 'unknown', cause=carrier,
        **({secondary: safety} if secondary else {}))
    expected = safety if secondary else carrier
    with pytest.raises(type(expected)) as caught:
        target._report_script_failure(outcome, 'review:carrier', 'purge', 'h0')
    assert caught.value is expected
    assert target.owned_action_fault(carrier)
    assert not target.is_safety_exception(carrier)


@pytest.mark.parametrize('secondary', ['barrier_error', 'restore_error'])
def test_resume_does_not_consume_secondary_native_safety(rig, tmp_path, secondary):
    r, pr, events = paused_job(rig, tmp_path)
    safety = FakeCommandError('native safety from ' + secondary)
    cmd = r.printer.lookup_object('gcode').create_gcode_command('RESUME', 'RESUME', {})
    def vendor(gcmd):
        owned = r.obj.resume_transaction.interruption(
            OpenACEFault(UNIT_COMMUNICATION, 'known fault inside vendor action'))
        outcome = load_extra('openace_printer_base').ScriptFailure(
            'isolated vendor action', 'unknown', cause=owned, **{secondary: safety})
        r.obj.printer_actions._report_script_failure(outcome, 'review:vendor', 'purge', 'h0')
    with pytest.raises(FakeCommandError) as caught:
        r.obj.resume_transaction.run(cmd, vendor)
    assert caught.value is safety
    assert pr.is_paused and r.obj.resume_transaction.pending.handoff_hold


@pytest.mark.parametrize('kind', ['SelectionInterrupted', 'ResumeInterrupted'])
def test_heater_preserves_boundary_unwind_instead_of_scalar_refusal(rig, kind):
    from types import SimpleNamespace
    r = rig()
    fault = OpenACEFault(UNIT_COMMUNICATION, 'owned boundary fault during heater dispatch')
    carrier = getattr(r.obj, kind)(fault.describe())
    carrier.fault = fault
    carrier.attempt = r.obj.resume_transaction.retain(0)
    def heat(*args):
        raise carrier
    r.obj.heater_primitive = SimpleNamespace(heat_physical=heat)
    with pytest.raises(type(carrier)) as caught:
        r.obj.printer_actions.set_temp('h0', 220, 'review:heater')
    assert caught.value is carrier


def test_carrier_class_without_typed_evidence_keeps_native_error_semantics(rig):
    r = rig()
    error = r.obj.ResumeInterrupted('unstructured error is not declared filament evidence')
    assert not r.obj.printer_actions.owned_action_fault(error)
    assert r.obj.printer_actions.is_safety_exception(error)
