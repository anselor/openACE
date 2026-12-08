from openace.interfaces.types import StopStatus, STOP_CONFIRMED, STOP_CONFIRMING, STOP_WRITTEN
"""OPENACE_UNLOAD: the swap's unload half on its own, then the head is verified empty."""
from tests.coordinator.test_next_unload import loaded


def test_unload_head_runs_tip_shape_and_clearance_then_marks_empty(rig):
    c = loaded(rig)
    c.config.path_clear_mm['ace0:0'] = 125
    out = c.unload_head('h0')
    assert out.ok, out
    retracts = [x[2] for x in rig['unit'].moves if x[0] == 'retract']
    assert 125 in retracts
    load = rig['loaded'].get('h0')
    assert load.state == 'empty' and load.verified_empty
    assert not c.operation_manager.reservations.all()
    assert c.unload_status['state'] == 'recipe_complete'


def test_unload_head_is_a_no_op_on_a_verified_empty_head(rig):
    c = loaded(rig)
    c.config.path_clear_mm['ace0:0'] = 125
    assert c.unload_head('h0').ok
    moves = len(rig['unit'].moves)
    out = c.unload_head('h0')
    assert out.ok and 'already empty' in out.reason
    assert len(rig['unit'].moves) == moves


def test_unload_head_refuses_an_unverified_record(rig):
    c = loaded(rig)
    rig['loaded'].mark_unknown('h0')
    out = c.unload_head('h0')
    # RB-28: sourceless filament at a two-route head is identified first (P1); here no slot can be
    # matched, so it ends in the alert, never a question.
    assert not out.ok and out.stage in ('identify', 'preflight')
    assert 'CONFIRM' not in out.reason


def test_unload_head_to_unit_walks_back_in_bounded_steps_until_the_ace_endpoint(rig):
    c = loaded(rig)
    c.config.path_clear_mm['ace0:0'] = 125
    u = rig['unit']
    from tests.coordinator.rig_helpers import observed_unit
    observed_unit(u, rig['clock'])
    # two full steps, then the ACE takes nothing more: that is its parking point, not a stall
    u.observed_reverse = [dict(decoder_mm=-5, motor_length_mm=5, motor_steps=60),
                          dict(decoder_mm=-125, motor_length_mm=125, motor_steps=1543),
                          dict(decoder_mm=-300, motor_length_mm=300, motor_steps=3704),
                          dict(decoder_mm=-300, motor_length_mm=300, motor_steps=3704),
                          dict(decoder_mm=0, motor_length_mm=0, motor_steps=0)]
    out = c.unload_head('h0', to_unit=True)
    assert out.ok, out
    assert 'stopped moving at the ACE' in out.reason and '600' in out.reason
    steps = [x[2] for x in u.moves if x[0] == 'retract' and x[2] == 300]
    assert len(steps) == 3


def test_confirmed_stop_accepts_the_drivers_own_confirmation_when_the_event_window_is_missed(rig):
    """Live 2026-09-20: an in-print capture's stop event missed both windows while the driver's stop
    guard had confirmed the stop from guarded idle samples; the swap halted the print for nothing."""
    from openace.interfaces.types import OpResult
    c, u = rig['coord'], rig['unit']
    assert c.select_tool(0).ok
    c.config.stop_confirm_s = 0.2
    u.stop = lambda slot, op: OpResult(True, op)          # acknowledged, but no MOTION_STOPPED event
    assert not c._confirmed_stop(u, 0, 'x:stop')          # no driver evidence either: unresolved
    assert c.stop_pending['ace0']
    c.operation_manager.clear_unit('ace0')
    u.stop_status = lambda slot, op: StopStatus('ace0', u.snapshot().session, slot, op, STOP_WRITTEN, STOP_CONFIRMED)
    assert c._confirmed_stop(u, 0, 'y:stop')
    assert not c.stop_pending.get('ace0')
    u.stop_status = lambda slot, op: StopStatus('ace0', u.snapshot().session, slot, op, STOP_WRITTEN, STOP_CONFIRMING)
    assert not c._confirmed_stop(u, 0, 'z:stop')


def test_resume_restores_the_purge_provenance_the_abort_dropped(rig):
    """Live 2026-09-20: the redone swap after RESUME purged "unknown: no provenance"."""
    from openace.model.topology import Destination
    c = rig['coord']
    assert c.select_tool(0).ok
    assert c._head_tool['h0'] == 0
    c._selection_from_tool = ('h0', c._head_tool['h0'], id(c.job))   # what select_destination captures on entry
    c._pause(1, Destination('h0', 'ace0', 1), 'feed', 'test')
    c._head_tool.pop('h0', None)                       # what the abort after a failure does
    assert c.resume() == 1
    assert c._head_tool['h0'] == 0


def test_unload_head_restores_the_quieted_runout_sensor_on_success(rig):
    c, p = rig['coord'], rig['printer']
    assert c.select_tool(0).ok
    c.config.path_clear_mm['ace0:0'] = 125
    quieted, restored = [], []
    p.quiet_sensor = lambda head: (quieted.append(head) or (True, ''))
    p.restore_sensor = lambda head: (restored.append(head) or (True, ''))
    assert c.unload_head('h0').ok
    assert quieted == ['h0'] and restored == ['h0']
    assert not c.operation_manager.quieted_status()


def test_unload_head_to_unit_with_an_unresolved_stop_is_a_failure_that_keeps_reservations(rig):
    from openace.interfaces.types import OpResult
    c, u = rig['coord'], rig['unit']
    assert c.select_tool(0).ok
    c.config.path_clear_mm['ace0:0'] = 125
    from tests.coordinator.rig_helpers import observed_unit
    observed_unit(u, rig['clock'])
    u.observed_reverse = [dict(decoder_mm=-5, motor_length_mm=5, motor_steps=60),
                          dict(decoder_mm=-125, motor_length_mm=125, motor_steps=1543),
                          dict(decoder_mm=-300, motor_length_mm=300, motor_steps=3704)]
    real_stop = u.stop
    calls = {'n': 0}
    def stop(slot, op):
        calls['n'] += 1
        return real_stop(slot, op) if calls['n'] < 4 else OpResult(True, op)   # the eject's stops go unconfirmed
    u.stop = stop
    c.config.stop_confirm_s = 0.2
    out = c.unload_head('h0', to_unit=True)
    assert not out.ok and out.stage == 'retract_to_unit'
    assert c.loaded.get('h0').state != 'loaded'            # the abort path marks it for recovery
    assert c.stop_pending.get('ace0') and c.operation_manager.reservations.all()


def test_stop_confirmation_fallback_rejects_evidence_from_a_dead_session(rig):
    from openace.interfaces.types import OpResult
    from dataclasses import replace
    c, u = rig['coord'], rig['unit']
    assert c.select_tool(0).ok
    c.config.stop_confirm_s = 0.2
    u.stop = lambda slot, op: OpResult(True, op)
    u.stop_status = lambda slot, op: StopStatus('ace0', real().session, slot, op, STOP_WRITTEN, STOP_CONFIRMED)
    real = u.snapshot
    u.snapshot = lambda: replace(real(), connected=False)
    assert not c._confirmed_stop(u, 0, 'dead:stop')


def test_pause_provenance_is_job_scoped_and_captured_at_selection_entry(rig):
    from openace.model.topology import Destination
    from openace.model.expectations import ExpectationSet
    c = rig['coord']
    assert c.select_tool(0).ok
    c._selection_from_tool = ('h0', c._head_tool['h0'], id(c.job))
    c._pause(1, Destination('h0', 'ace0', 1), 'feed', 'test')
    assert c.paused['from_tool'] == 0
    from openace.model.maps import JobMap
    c.set_job(JobMap.from_pairs([[0, 1]], rig['default']), ExpectationSet())   # a different job
    assert c.paused is None and c._head_tool == {}
    assert c.resume() is None


def test_a_change_persists_unknown_before_any_filament_moves(rig):
    """Codex second pass 2026-09-20: the record is invalidated BEFORE park/unload, so a crash midway
    cannot leave the old load on disk."""
    c = rig['coord']
    seen = []
    c.loaded.on_change = lambda head, load, interrupted=False: seen.append((head, load.state, interrupted))
    assert c.select_tool(0).ok
    seen.clear()
    assert c.select_tool(1).ok
    assert seen[0] == ('h0', 'unknown', True)          # first change: the interrupted-unknown, persisted
    assert seen[-1][1] == 'loaded'


def test_a_pause_from_a_previous_routing_revision_is_not_retried_or_restored(rig):
    """Codex third pass 2026-09-20: the coordinator never sees a job object; the routing revision
    scopes a pause."""
    from openace.model.topology import Destination
    c = rig['coord']
    assert c.select_tool(0).ok
    c._selection_from_tool = ('h0', 0, 7); c.job_key = 7
    c._pause(1, Destination('h0', 'ace0', 1), 'feed', 'test')
    c._head_tool.pop('h0', None)
    c.job_key = 8                                      # a new job started (routing revision moved)
    assert c.resume() is None and c.paused is None
    assert 'h0' not in c._head_tool


def test_a_precheck_pause_in_a_new_job_is_keyed_on_the_new_job(rig):
    """Codex fourth pass 2026-09-20: a pre-check failure before any selection of a new job must not
    inherit the previous selection's key, or RESUME would discard the retry."""
    from openace.model.topology import Destination
    c = rig['coord']
    assert c.select_tool(0).ok               # sets job_key to that selection's revision
    c.job_key = 42                           # sync_job for the new job
    c._pause(1, None, 'preflight', 'unassigned')
    assert c.paused['job'] == 42
    assert c.resume() == 1


def _count_tip_shaping(rig):
    printer, shapes = rig['printer'], []
    original = printer.save_tip_state
    printer.save_tip_state = lambda head, op_id: (shapes.append(head), original(head, op_id))[1]
    return shapes


def test_an_unload_interrupted_after_tip_shaping_remembers_that_the_tip_is_shaped(rig):
    from openace.coordinator import unload as U
    c = loaded(rig)
    c.config.path_clear_mm['ace0:0'] = 125
    shapes = _count_tip_shaping(rig)
    c._clearance_retract = lambda recipe, op: U.UnloadFailure({U.C.INSPECT}, 'link dropped during the pull')
    rig['printer'].extruder_position = lambda head: -12.5
    out = c.unload_head('h0')
    assert not out.ok and shapes == ['h0']
    old, target, e_after = c._tip_shaped['h0'][:3]          # RB-33: the shape's net rides as a 4th field
    assert (old.unit, old.slot) == ('ace0', 0) and target > 0
    assert e_after == -12.5                                   # UX-07 R3: where the shape left the extruder


def test_a_retried_unload_after_an_interruption_does_not_shape_the_tip_again(rig):
    """Owner on hardware, 2026-11-28: after the ACE dropped mid-unload and Resume was pressed, the
    unload started over and the tip-shaping recipe pushed the already-shaped filament forward into the
    hot end. A later attempt on the same filament picks up where the first stopped: the pull only."""
    c = loaded(rig)
    c.config.path_clear_mm['ace0:0'] = 125
    old = rig['loaded'].get('h0').destination
    c._tip_shaped = {'h0': (old, 210.0, 0.0)}                 # what the interrupted attempt left
    rig['printer'].extruder_position = lambda head: 0.0       # nothing pushed it forward since
    shapes = _count_tip_shaping(rig)
    out = c.unload_head('h0')
    assert shapes == [], 'the tip was shaped a second time'
    assert out.ok, out
    assert 'h0' not in c._tip_shaped                          # forgotten once the filament is out
    assert rig['loaded'].get('h0').state == 'empty'


def test_a_shaped_tip_remembered_for_another_filament_is_ignored(rig):
    from openace.model.topology import Destination
    c = loaded(rig)
    c.config.path_clear_mm['ace0:0'] = 125
    c._tip_shaped = {'h0': (Destination('h0', 'ace0', 1), 210.0, 0.0)}
    rig['printer'].extruder_position = lambda head: 0.0
    shapes = _count_tip_shaping(rig)
    assert c.unload_head('h0').ok and shapes == ['h0']         # a different filament: shaped as usual
