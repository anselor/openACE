"""Independent D10 review: a raising settle barrier cannot permit recovery to release."""
import pytest

from openace.interfaces.types import OpResult
from tests.coordinator.test_next_resume import pending
from tests.coordinator.test_qualify import stage


def test_resume_raising_motion_barrier_retains_motion_obligation(rig, monkeypatch):
    c = pending(rig, monkeypatch)
    rig['printer']._temps['h0'][:] = [210, 210]
    def broken():
        raise RuntimeError('barrier disconnected')
    monkeypatch.setattr(rig['printer'], 'settle_motion', broken)
    with pytest.raises(RuntimeError, match='barrier disconnected'):
        stage(rig, 'resume')
    assert c.current_trial().state == 'stopped'
    assert c.current_trial().pending_half is None
    assert c._trial_motion_uncertain(c.current_trial())
    assert c.operation_manager.reservations.holder('printer:motion') == c.current_trial().op
    assert not rig['printer'].extrudes


def test_resume_timeout_never_repeats_ace_or_allows_second_resume(rig, monkeypatch):
    c = pending(rig, monkeypatch)
    rig['printer']._temps['h0'][:] = [210, 210]
    ace = list(rig['unit'].moves)
    submissions = []
    def silent(head, mm, op):
        submissions.append((head, mm, op))
        return OpResult(True, op)
    monkeypatch.setattr(rig['printer'], 'extrude', silent)
    result = stage(rig, 'resume')
    assert not result.ok and result.state == 'stopped'
    assert c.current_trial().pending_half is None
    assert c._trial_motion_uncertain(c.current_trial())
    assert not stage(rig, 'resume').ok
    assert len(submissions) == 1
    assert rig['unit'].moves == ace


def test_resume_never_continues_after_printer_session_changed(rig, monkeypatch):
    c = pending(rig, monkeypatch)
    rig['printer']._temps['h0'][:] = [210, 210]
    rig['printer']._session += 1
    result = stage(rig, 'resume')
    assert not result.ok and result.state == 'stopped'
    assert c.current_trial().pending_half is None
    assert not rig['printer'].extrudes


def test_late_resume_completion_clears_only_its_hold_never_reopens_resume(rig, monkeypatch):
    from openace.interfaces.types import Event, EventKind
    c = pending(rig, monkeypatch)
    rig['printer']._temps['h0'][:] = [210, 210]
    submissions = []
    def silent(head, mm, op):
        submissions.append(op)
        return OpResult(True, op)
    monkeypatch.setattr(rig['printer'], 'extrude', silent)
    result = stage(rig, 'resume')
    assert not result.ok
    trial = c.current_trial()
    sub = submissions[0]
    session = rig['printer'].snapshot().session
    c.on_printer_event(Event(EventKind.ACTION_DONE, 'printer', session - 1, 10000, sub,
                            {'op': 'extrude', 'head': 'h0'}))
    assert c._trial_motion_uncertain(trial)
    c.on_printer_event(Event(EventKind.ACTION_DONE, 'printer', session, 10001,
                            trial.stage_ops[-2] + ':ext', {'op': 'extrude', 'head': 'h0'}))
    assert c._trial_motion_uncertain(trial)
    c.on_printer_event(Event(EventKind.ACTION_DONE, 'printer', session, 10002, sub,
                            {'op': 'extrude', 'head': 'h0'}))
    assert not c._trial_motion_uncertain(trial)
    assert trial.state == 'stopped' and trial.pending_half is None
    assert c.operation_manager.reservations.holder('printer:motion') == trial.op
    assert not stage(rig, 'resume').ok
    assert len(submissions) == 1
