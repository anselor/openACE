"""Actual qualified target stage consuming already-declared selection intent.

Port-level evidence: uses real target plan/heat implementation and saved native
heating loop. Input shape is established by existing interrupted-T capture tests;
this does not claim a complete T failure/correction/SD cycle or hardware proof.
"""
from tests.klipper.test_full_extra import rig
from tests.klipper.test_wm_staged_resume_operational import actual_wm_resume

def test_staged_heat_applies_declared_selection_goal_above_observed_target(rig, tmp_path):
    r, pr, gcode, native, events = actual_wm_resume(rig, tmp_path)
    target = r.obj.printer_actions
    record = r.obj.resume_transaction.pending
    assert record.print_intent['heaters']['extruder'] == 220.
    # Same representation as actual host pre-selection evidence: observed old
    # physical target stays truthful; a new T command declared230 separately.
    record.print_intent['selection_heaters'] = {'extruder': 230.}
    target.prepare_resume_handoff('h0', record.print_intent)
    assert r.printer.lookup_object('gcode_macro RESUME').variables['resume_temperature0'] == 230.
    plan = target.resume_continuation_plan({}, 'h0')
    assert plan is not None
    result = target.run_resume_stage(plan.stages[0], gcode.create_gcode_command('RESUME', 'RESUME', {}),
                                    'h0', record.print_intent, record.resume_states)
    assert result.ok and result.completed
    assert native.heaters['extruder'].base.target == 230., 'stage discarded original declared T heat intent'


def test_staged_heat_keeps_inactive_heads_zero_observation_but_applies_selection_goal(rig, tmp_path):
    r, pr, gcode, native, events = actual_wm_resume(rig, tmp_path)
    target = r.obj.printer_actions
    record = r.obj.resume_transaction.pending
    record.print_intent['heaters']['extruder'] = 0.
    record.print_intent['selection_heaters'] = {'extruder': 230.}
    plan = target.resume_continuation_plan({}, 'h0')
    result = target.run_resume_stage(plan.stages[0],
        gcode.create_gcode_command('RESUME', 'RESUME', {}), 'h0',
        record.print_intent, record.resume_states)
    assert result.ok and result.completed
    assert native.heaters['extruder'].base.target == 230.
    assert record.print_intent['heaters']['extruder'] == 0.
    assert record.print_intent['selection_heaters']['extruder'] == 230.
