"""Codex's review of 46f5282 (fix round 3), carried unmodified: an extruder half-step that submits and
then raises, or times out, leaves queued extrusion nobody has proven finished, so recovery must run the
printer's barrier and may release the trial's `printer:motion` only when it returns."""
import pytest
from tests.conftest import rig                                          # noqa: F401  (pytest fixture)
from tests.coordinator.test_qualify import positioned, stage


def test_recovery_cannot_release_after_extruder_submission_exception_without_barrier(rig, monkeypatch):
    positioned(rig)
    coord, printer = rig['coord'], rig['printer']
    printer.extrude_s = 1000
    original = printer.extrude
    def extrude(head, mm, op):
        original(head, mm, op)
        raise RuntimeError('queued extrusion, then raised')
    monkeypatch.setattr(printer, 'extrude', extrude)
    with pytest.raises(RuntimeError):
        stage(rig, 'pair', mm=3)
    assert coord.current_trial().uncertain
    barriers = []
    def failed_barrier():
        barriers.append(True)
        return False, 'printer motion is still unresolved'
    printer.verify_motion_stopped = failed_barrier
    coord.recover()
    assert barriers, 'recovery never checked queued printer motion'
    assert coord.current_trial() is not None
    assert coord.operation_manager.reservations.holder('printer:motion') == 'qualify#1'


def test_recovery_cannot_release_after_extruder_timeout_without_barrier(rig):
    positioned(rig)
    coord, printer = rig['coord'], rig['printer']
    printer.extrude_s = 1000
    coord.config.action_timeout_s = 0.2
    result = stage(rig, 'pair', mm=3)
    assert not result.ok and coord.current_trial().uncertain
    barriers = []
    printer.verify_motion_stopped = lambda: (barriers.append(True), (False, 'still moving'))[1]
    coord.recover()
    assert barriers, 'recovery never checked timed-out printer motion'
    assert coord.current_trial() is not None
    assert coord.operation_manager.reservations.holder('printer:motion') == 'qualify#1'
