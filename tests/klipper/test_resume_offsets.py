"""Native SAVE/RESTORE coordinate-frame contract, including G92 and a changed physical head."""
import pytest
from tests.klipper.test_recovery_track2 import paused_job
from tests.klipper.test_full_extra import rig  # noqa: F401


def test_resume_rebases_original_logical_point_in_selected_heads_frame(rig, tmp_path):
    r, pr, events = paused_job(rig, tmp_path)
    move = r.printer.lookup_object('gcode_move')
    # Old head offset (1,2,.1), plus a G92-style base shift (10,20,0).
    old_homing = [1., 2., .1, 0.]
    old_base = [11., 22., .1, 0.]
    desired_logical = [100., 50., 5., 0.]
    record = r.obj.resume_transaction.pending
    for name in r.obj.printer_actions.RETURN_STATE_NAMES:
        state = record.resume_states[name]
        state['homing_position'] = list(old_homing)
        state['base_position'] = list(old_base)
        state['last_position'] = tuple(desired_logical[i] + old_base[i] for i in range(4))
    r.obj.printer_actions.restore_resume_state(record.resume_states)
    # Required-head selection has installed its offsets; do not undo them with old native state.
    selected_homing = [3., 1., .4, 0.]
    move.homing_position = list(selected_homing)
    move.base_position = list(selected_homing)
    r.run('RESUME')
    assert not pr.is_paused and events.count('vendor_resume') == 1
    assert move.homing_position == selected_homing
    assert move.base_position[:3] == pytest.approx([13., 21., .4])
    assert move.gcode_position[:3] == pytest.approx(desired_logical[:3])
    assert move.saved_states['PAUSE_STATE']['last_position'][:3] == pytest.approx([113., 71., 5.4])


def test_invalid_return_frame_stays_paused_until_metadata_is_repaired(rig, tmp_path):
    r, pr, events = paused_job(rig, tmp_path)
    record = r.obj.resume_transaction.pending
    state = record.resume_states['PAUSE_STATE']
    original = state.pop('base_position')
    r.run('RESUME')
    assert pr.is_paused and 'vendor_resume' not in events
    assert r.obj.resume_transaction.pending is record
    assert not record.handoff_interrupted
    assert 'base_position' in record.resume_state_error
    state['base_position'] = original
    r.run('RESUME')
    assert not pr.is_paused and events.count('vendor_resume') == 1
    assert r.obj.resume_transaction.pending is None


@pytest.mark.parametrize('field,value', [
    ('base_position', [0., 0., 0.]),
    ('homing_position', [0., 0., 0.]),
    ('last_position', [0., 0., 0.]),
    ('base_position', [1e308, 0., 0., 0.]),
])
def test_return_frame_rejects_incomplete_or_overflowing_vectors_atomically(rig, tmp_path, field, value):
    from copy import deepcopy
    r, pr, events = paused_job(rig, tmp_path)
    target = r.obj.printer_actions
    move = r.printer.lookup_object('gcode_move')
    saved = deepcopy(r.obj.resume_transaction.pending.resume_states)
    saved['PAUSE_STATE'][field] = value
    if len(value) == 4:
        saved['PAUSE_STATE']['homing_position'][0] = -1e308
        move.homing_position[0] = 1e308
    before = deepcopy(move.saved_states)
    with pytest.raises(RuntimeError, match='coordinate frame'):
        target.prepare_return_state(saved, 'h0')
    assert move.saved_states == before
    assert pr.is_paused and 'vendor_resume' not in events
