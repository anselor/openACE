"""The existing target barrier supplies facts, separately from permission to continue."""
import pytest

from tests.klipper.test_full_extra import rig
from tests.klipper.fake_klippy import FakeCommandError


def test_abort_before_submission_has_no_motion_receipt(rig):
    r = rig()
    target = r.obj.printer_actions
    target.abort_check = lambda: 'operator abort'
    log = r.printer.lookup_object('gcode_move').log
    result = target._run_script_outcome('G1 E-2 F900', 'resume_retract', 'h0', 'resume-test')
    assert not result.submitted and not result.completed
    assert 'G1 E-2 F900' not in log


def test_abort_after_successful_barrier_retains_independent_completion(rig):
    r = rig()
    target = r.obj.printer_actions
    toolhead = r.printer.lookup_object('toolhead')
    original = toolhead.wait_moves
    aborted = []
    def barrier():
        original()
        aborted.append(True)
    toolhead.wait_moves = barrier
    target.abort_check = lambda: 'operator abort' if aborted else ''
    result = target._run_script_outcome('M83\nG1 E-2 F900', 'resume_retract', 'h0', 'resume-test')
    assert result.submitted and result.completed
    assert result.motion == 'stopped' and result.reason.startswith('aborted')
    assert r.printer.lookup_object('gcode_move').log.count('G1 E-2 F900') == 1


@pytest.mark.parametrize('where', ['script', 'barrier'])
def test_native_failure_does_not_invent_completed_motion(where, rig):
    r = rig()
    target = r.obj.printer_actions
    error = FakeCommandError('native physical safety error')
    toolhead = r.printer.lookup_object('toolhead')
    if where == 'script':
        gcode = r.printer.lookup_object('gcode')
        original = gcode.run_script_from_command
        def script(line):
            original(line)
            raise error
        gcode.run_script_from_command = script
    else:
        def barrier():
            raise error
        toolhead.wait_moves = barrier
    result = target._run_script_outcome('M83\nG1 E-2 F900', 'resume_retract', 'h0', 'resume-test')
    assert result.submitted and not result.completed
    assert (result.cause if where == 'script' else result.barrier_error) is error
