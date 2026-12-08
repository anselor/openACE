"""UX-07 (owner, 2026-12-07; docs/design/2026-12-07-ux07-pause-after-tip.md): a Pause or Stop pressed
while a filament change shapes the tip lets the tip finish, then stops WITHOUT the pull-back. The filament
stays in the head with its shaped tip; Resume pulls it back without shaping it again and finishes the
change. A stop pressed during the pull-back still lets that pull-back finish (S2-11)."""
from openace.coordinator.typed_failure import OutcomeClass as C
from openace.model.loaded import Evidence
from openace.model.topology import Destination
from tests.coordinator.test_stop_after_pull_back import PAUSE_TEXT, STOP_TEXT, kinds, loaded, on_first, retracts


def with_e(rig, start=0.0):
    """The simulator reports the head's extruder position; tip segments move it by their net."""
    p = rig['printer']
    e = {'h0': float(start)}
    p.extruder_position = lambda head: e.get(head)
    real = p.run_tip_segment

    def segment(head, moves, op):
        if e.get(head) is not None:
            e[head] += sum(m[0] for m in moves)
        return real(head, moves, op)
    p.run_tip_segment = segment
    return e


def segments(rig):
    return [x for x in getattr(rig['printer'], 'tip_log', []) if x[0] == 'segment']


def on_segment(rig, action, index=0):
    """Run `action` as tip segment `index` is issued (before it runs)."""
    p = rig['printer']
    real = p.run_tip_segment
    count = {'n': 0}

    def segment(head, moves, op):
        if count['n'] == index:
            action()
        count['n'] += 1
        return real(head, moves, op)
    p.run_tip_segment = segment


def nothing_pulled_back(rig):
    return rig['printer'].retracts == [] and retracts(rig) == []


def stop_at_tip(rig, c, intent=None, answers=None):
    answers = [] if answers is None else answers
    if intent == 'pause':
        c.operator_stop = 'pause'
    on_segment(rig, lambda: answers.append(c.request_stop('stop pressed', finish_unload=True)))
    return answers


# ----- 1, 2: the tip finishes, nothing is pulled back ------------------------------------------------

def test_a_stop_during_the_tip_lets_it_finish_and_nothing_is_pulled_back(rig):
    c = loaded(rig)
    rig['printer'].tip_log = []
    answers = stop_at_tip(rig, c)
    out = c.select_tool(1)
    assert answers == [True]
    assert not out.ok and out.stage == 'stopped', out
    assert len(segments(rig)) == 2                         # every segment of the PLA recipe ran
    assert c.tip_last['result'] == 'done'
    assert nothing_pulled_back(rig), (rig['printer'].retracts, retracts(rig))
    assert 'feed' not in kinds(rig)
    assert c.paused['stage'] == 'stopped' and c.paused['reason'] == STOP_TEXT and c.paused['tool'] == 1


def test_a_pause_during_the_tip_is_worded_as_the_pause(rig):
    c = loaded(rig)
    stop_at_tip(rig, c, intent='pause')
    out = c.select_tool(1)
    assert not out.ok and out.stage == 'stopped'
    assert nothing_pulled_back(rig)
    assert c.paused['reason'] == PAUSE_TEXT


# ----- 3: the heat (R1) -------------------------------------------------------------------------------

def test_a_stop_during_the_tip_heat_ends_the_heat_and_shapes_nothing(rig):
    c = loaded(rig)
    rig['printer'].tip_log = []
    p = rig['printer']
    real = p.heat_and_settle
    seen = {}

    def heat(head, target, op_id, abort_check=None, **kw):
        seen['held'] = c.request_stop('stop pressed', finish_unload=True)
        seen['abort_check'] = bool(abort_check and abort_check())
        return real(head, target, op_id, abort_check=abort_check, **kw)
    p.heat_and_settle = heat
    out = c.select_tool(1)
    assert seen == {'held': True, 'abort_check': True}      # the heat is told to stop at once
    assert not out.ok and out.stage == 'stopped', out
    assert segments(rig) == []
    assert 'h0' not in getattr(c, '_tip_shaped', {})
    assert c.unload_status['state'] == 'stopped_before_tip'
    assert 'failure_classes' not in c.unload_status and not c.unload_status.get('reason')
    assert nothing_pulled_back(rig) and 'feed' not in kinds(rig)
    assert c.paused['reason'] == STOP_TEXT


def test_a_heat_that_honours_the_held_stop_ends_as_stopped_before_the_tip(rig):
    """Code review of cc1c030: the real heat returns early when `abort_check` reads true; that early end
    is the held stop, not "tip shaping heat failed"."""
    c = loaded(rig)
    rig['printer'].tip_log = []
    p = rig['printer']
    real = p.heat_and_settle

    def heat(head, target, op_id, abort_check=None, **kw):
        c.request_stop('stop pressed', finish_unload=True)
        if abort_check is not None and abort_check():
            p.fail_next('tip_heat', reason='aborted before heating: held')
        return real(head, target, op_id, abort_check=abort_check, **kw)
    p.heat_and_settle = heat
    out = c.select_tool(1)
    assert not out.ok and out.stage == 'stopped', out
    assert 'heat failed' not in out.reason
    assert segments(rig) == [] and 'h0' not in getattr(c, '_tip_shaped', {})
    assert c.unload_status['state'] == 'stopped_before_tip'
    assert 'failure_classes' not in c.unload_status
    assert c.paused['reason'] == STOP_TEXT


# ----- 4: what is left -------------------------------------------------------------------------------

def test_the_records_after_a_stop_at_the_tip(rig):
    events = []
    c = loaded(rig)
    e = with_e(rig)
    c.config.progress = lambda event, value: events.append((event, value))
    parked_before = c.loaded.parked(Destination('h0', 'ace0', 1))
    stop_at_tip(rig, c)
    assert not c.select_tool(1).ok
    load = rig['loaded'].get('h0')
    assert load.state != 'empty' and load.destination == Destination('h0', 'ace0', 0)
    assert load.moving                                     # in transit with the outgoing source
    old, target, e_after = c._tip_shaped['h0'][:3]          # RB-33: the shape's net rides as a 4th field
    assert old == Destination('h0', 'ace0', 0) and target > 0 and e_after == e['h0']
    assert c.loaded.parked(Destination('h0', 'ace0', 1)) == parked_before
    assert c.unload_status['state'] == 'tip_shaped'
    assert 'failure_classes' not in c.unload_status and not c.unload_status.get('reason')
    assert ('phase_done', 'unload') not in events
    assert ('step', ('tip_shape', None)) in events
    assert not c.stop_deferred() and not c.has_aborting_operations() and not c.has_active_operations()


def test_the_step_reads_tip_shape_from_the_moment_the_tip_window_opens(rig):
    """R4: a stop held before the first segment is worded "after the tip", not "after the pull-back"."""
    events = []
    c = loaded(rig)
    c.config.progress = lambda event, value: events.append((event, value))
    seen = {}
    real = c._unload_and_withdraw

    def unload(recipe, op, retry=False):
        steps = [v for k, v in events if k == 'step']
        seen['step'] = steps[-1] if steps else None
        return real(recipe, op, retry=retry)
    c._unload_and_withdraw = unload
    assert c.select_tool(1).ok
    assert seen['step'] == ('tip_shape', None)


# ----- 5, 6, 7: Resume --------------------------------------------------------------------------------

def test_resume_pulls_back_without_shaping_again_and_finishes_the_change(rig):
    c = loaded(rig)
    with_e(rig)
    stop_at_tip(rig, c)
    assert not c.select_tool(1).ok
    assert c.resume() == 1
    rig['printer'].tip_log = []
    out = c.select_tool(1)
    assert out.ok, out
    assert segments(rig) == []                             # the shaped tip was not shaped again
    assert retracts(rig)                                   # the pull-back ran
    assert 'feed' in kinds(rig)
    assert rig['loaded'].get('h0').destination == Destination('h0', 'ace0', 1)
    assert 'h0' not in c._tip_shaped


def test_resume_with_the_sensor_clear_after_the_tip_reseats_then_pulls_back_only(rig):
    c = loaded(rig)
    with_e(rig)
    stop_at_tip(rig, c)
    assert not c.select_tool(1).ok
    rig['printer'].set_sensor('h0', False)                 # the tip pulls carried it past the switch
    assert c.resume() == 1
    rig['printer'].tip_log = []
    out = c.select_tool(1)
    assert out.ok, out
    assert segments(rig) == []
    assert rig['loaded'].get('h0').destination == Destination('h0', 'ace0', 1)


def test_resume_after_a_forward_extrude_shapes_the_tip_again(rig):
    """R5e: any forward push (a console G1 E, a prime line, the screen's Extrude) undoes the shape."""
    c = loaded(rig)
    e = with_e(rig)
    stop_at_tip(rig, c)
    assert not c.select_tool(1).ok
    e['h0'] += 5.0
    assert c.resume() == 1
    rig['printer'].tip_log = []
    assert c.select_tool(1).ok
    assert len(segments(rig)) == 2


def test_a_backward_move_or_a_small_forward_one_keeps_the_memory(rig):
    c = loaded(rig)
    e = with_e(rig)
    stop_at_tip(rig, c)
    assert not c.select_tool(1).ok
    e['h0'] -= 10.0
    e['h0'] += 10.5                                        # 0.5 mm forward of where the tip left it
    assert c.resume() == 1
    rig['printer'].tip_log = []
    assert c.select_tool(1).ok
    assert segments(rig) == []


def test_an_unreadable_extruder_position_shapes_the_tip_again(rig):
    c = loaded(rig)
    e = with_e(rig)
    stop_at_tip(rig, c)
    assert not c.select_tool(1).ok
    e['h0'] = None
    assert c.resume() == 1
    rig['printer'].tip_log = []
    assert c.select_tool(1).ok
    assert len(segments(rig)) == 2


def test_the_job_boundary_drops_the_memory(rig):
    from openace.model.expectations import ExpectationSet
    from openace.model.maps import JobMap
    c = loaded(rig)
    old = rig['loaded'].get('h0').destination
    c._tip_shaped = {'h0': (old, 210.0, 0.0)}
    c.set_job(None, c.expectations)                        # the same job: kept
    assert 'h0' in c._tip_shaped
    c.set_job(JobMap.from_pairs([[0, 1]], rig['default']), ExpectationSet())
    assert 'h0' not in c._tip_shaped
    c._tip_shaped = {'h0': (old, 210.0, 0.0)}
    c.clear_job()
    assert 'h0' not in c._tip_shaped


# ----- 8: the second press -----------------------------------------------------------------------------

def test_a_second_request_during_the_tip_stops_at_once(rig):
    c = loaded(rig)
    rig['printer'].tip_log = []
    answers = []

    def insist():
        answers.append(c.request_stop('stop pressed', finish_unload=True))
        answers.append(c.request_stop('stop pressed again', finish_unload=True))
    on_segment(rig, insist)
    out = c.select_tool(1)
    assert answers == [True, False]
    assert not out.ok and len(segments(rig)) == 1          # the next segment never ran
    assert 'h0' not in getattr(c, '_tip_shaped', {})
    assert nothing_pulled_back(rig) and 'feed' not in kinds(rig)
    assert not c.stop_deferred()


# ----- 9, 10, 11, 12: the boundaries -------------------------------------------------------------------

def test_a_stop_just_after_the_tip_is_a_pull_back_stop(rig):
    c = loaded(rig)
    answers = []
    on_first(rig['printer'], 'retract', lambda: answers.append(c.request_stop('stop pressed', finish_unload=True)))
    out = c.select_tool(1)
    assert answers == [True]
    assert not out.ok and out.stage == 'stopped'
    assert retracts(rig) == [5, 125]                       # the whole pull-back
    assert rig['loaded'].get('h0').state == 'empty'


def test_a_tip_that_fails_by_itself_while_a_stop_is_held_reports_the_fault(rig):
    c = loaded(rig)
    p = rig['printer']
    answers = []

    def stop_then_fail():
        answers.append(c.request_stop('stop pressed', finish_unload=True))
        p.fail_next('tip_segment', reason='extruder error')
    on_segment(rig, stop_then_fail)
    out = c.select_tool(1)
    assert answers == [True]
    assert not out.ok and out.stage != 'stopped'
    assert c.paused['stage'] != 'stopped' and 'stopped' not in c.paused['reason'].lower()
    assert c.operator_stop is False


def test_a_retry_with_a_remembered_tip_has_no_tip_window(rig):
    c = loaded(rig)
    with_e(rig)
    old = rig['loaded'].get('h0').destination
    c._tip_shaped = {'h0': (old, 210.0, 0.0)}
    rig['printer'].tip_log = []
    answers = []
    on_first(rig['printer'], 'retract', lambda: answers.append(c.request_stop('stop pressed', finish_unload=True)))
    out = c.select_tool(1)
    assert answers == [True] and segments(rig) == []
    assert not out.ok and out.stage == 'stopped'
    assert retracts(rig) == [5, 125]                       # the pull-back finished
    assert rig['loaded'].get('h0').state == 'empty'


def test_a_stop_during_the_tip_of_a_standalone_unload_is_immediate(rig):
    c = loaded(rig)
    rig['printer'].tip_log = []
    answers = []
    on_segment(rig, lambda: answers.append(c.request_stop('stop pressed', finish_unload=True)))
    out = c.unload_head('h0')
    assert answers == [False]
    assert not out.ok and len(segments(rig)) == 1


# ----- R5a: the inlet edge during the tip ----------------------------------------------------------------

def rollback_rig(rig):
    from tests.coordinator.test_rollback_unload import configured
    c, u, p = configured(rig)
    p.retracts.clear()
    real = p.run_tip_segment

    def segment(head, moves, op):
        result = real(head, moves, op)
        if any(m[0] == -100 for m in moves):
            p.set_sensor('h0', False)                      # the armed pull clears the inlet
        return result
    p.run_tip_segment = segment
    return c, u, p


def test_the_edge_clears_during_the_tip_and_the_held_stop_stops_after_it(rig):
    c, u, p = rollback_rig(rig)
    answers = stop_at_tip(rig, c)
    out = c.select_tool(1)
    assert answers == [True]
    assert any(x[-1].endswith(':rollback:edge-stop') for x in u.calls)
    assert not out.ok and out.stage == 'stopped', out
    assert p.retracts == [] and not [m for m in u.moves if m[0] == 'retract']
    assert c.paused['reason'] == STOP_TEXT


def test_a_rejected_edge_stop_at_the_checkpoint_is_reported_as_the_fault(rig):
    from openace.interfaces.types import OpResult
    c, u, p = rollback_rig(rig)
    real_stop = u.stop

    def stop(slot, op):
        if op.endswith(':rollback:edge-stop'):
            u.calls.append(('stop', slot, op))
            return OpResult(False, op, 'rejected')
        return real_stop(slot, op)
    u.stop = stop
    answers = stop_at_tip(rig, c)
    out = c.select_tool(1)
    assert answers == [True]
    assert not out.ok and out.stage != 'stopped', out
    assert C.STOP_UNCONFIRMED in c.unload_status.get('failure_classes', []), c.unload_status
    assert 'edge' in c.paused['reason'], c.paused
    assert 'stopped' not in c.paused['reason'].lower()
    assert c.operator_stop is False
    assert p.retracts == [] and not [m for m in u.moves if m[0] == 'retract']


# ----- R5b: RB-25 staging ------------------------------------------------------------------------------

def test_a_stop_at_the_tip_stages_nothing_and_resume_stages_and_finishes(rig):
    from tests.coordinator.test_slot_distances import A, B, load_a, tube_rig
    c, u, p, tube, store = tube_rig(rig)
    load_a(c, tube)
    with_e(rig)
    before_b = (tube.pos[1], c.loaded.parked(B))
    p.tip_log = []
    answers = stop_at_tip(rig, c)
    out = c.select_tool(1)
    assert answers == [True]
    assert not out.ok and out.stage == 'stopped', out
    assert not [m for m in u.moves if m[0] == 'feed' and m[1] == 1]          # B never moved
    assert (tube.pos[1], c.loaded.parked(B)) == before_b
    assert c.loaded.get('h0').destination == A
    assert c.resume() == 1
    p.tip_log = []
    out = c.select_tool(1)
    assert out.ok, out
    assert segments(rig) == []
    assert c.loaded.get('h0').destination == B


# ----- R5d: the purge after Resume --------------------------------------------------------------------

def test_the_resumed_change_purges_the_slicers_volume(rig):
    from tests.coordinator.test_purge02 import BLACK, DARK_RED, in_print
    c = loaded(rig)
    with_e(rig)
    in_print(rig, matrix=[[0, 400], [300, 0]], filaments=[BLACK, DARK_RED])
    stop_at_tip(rig, c)
    assert not c.select_tool(1).ok
    assert c.resume() == 1
    assert c.select_tool(1).ok
    assert rig['printer'].last_purge_mm3 == 400.0


def test_amending_a_stopped_at_tip_keeps_its_kind_or_becomes_a_failure():
    from openace.coordinator.unload import StoppedAtTip, UnloadFailure
    stop = StoppedAtTip('stop pressed', True)
    again = stop.amended('stop pressed; note')
    assert isinstance(again, StoppedAtTip) and again.shaped and str(again) == 'stop pressed; note'
    worse = stop.amended('stop pressed; fault', C.STOP_UNCONFIRMED)
    assert type(worse) is UnloadFailure and C.STOP_UNCONFIRMED in worse.classes
