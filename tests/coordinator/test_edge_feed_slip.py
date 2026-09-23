"""Finite telemetry feeds stop between <=50mm chunks before repeating observed slip."""
import pytest

from openace.coordinator.edge_feed import edge_feed
from openace.model.topology import Destination
from tests.coordinator.test_measure_path import observed_unit


D = Destination('h0', 'ace0', 0)


def setup(rig, **observation):
    c, u, p = rig['coord'], rig['unit'], rig['printer']
    observed_unit(u, rig['clock'])
    u.observed_feed = dict(decoder_mm=50, motor_length_mm=50, motor_steps=617)
    u.observed_feed.update(observation)
    # A 50mm move never reaches this inlet. Tests explicitly inject arrival when needed.
    u.filament_reaches_head_at_mm[0] = 10000
    c._track_slot('edge-slip', 'ace0', 0)
    return c, u, p


def run(c):
    return edge_feed(c, D, 'edge-slip')


def test_two_no_progress_chunks_stop_before_full_860(rig):
    c,u,p = setup(rig, decoder_mm=0)
    c.config.feed_to_sensor_mm = 860
    result = run(c)
    assert not result.ok and 'consecutive no-progress' in result.reason and 'inspect spool' in result.reason
    assert [m[2] for m in u.moves] == [50,50]
    assert [a['length_mm'] for a in result.attempts] == [50,50]
    assert result.attempts[0]['outcome'] == 'done'  # motor completed; no physical credit invented
    assert len([call for call in u.calls if call[0]=='stop']) == 2
    assert not c.scheduler._waiters


def test_natural_chunk_completion_does_not_consume_d18_reserved_tail_early(rig):
    c,u,p = setup(rig)
    # 1000mm first envelope +200mm continuation, all completed local50mm observations.
    out = run(c)
    assert not out.ok and 'distance budget exhausted' in out.reason
    assert [m[2] for m in u.moves] == [50] * 24
    assert len({m[3] for m in u.moves}) == 24
    assert sum(a['length_mm'] for a in out.attempts) == 1200
    assert len([call for call in u.calls if call[0]=='stop']) == 24


def test_partial_chunks_preserve_both_envelopes_and_total_budget(rig):
    c,u,p = setup(rig)
    c.config.feed_to_sensor_mm = 123
    c.config.feed_retry_mm = 53
    u.observed_feed = [dict(decoder_mm=mm,motor_length_mm=mm,motor_steps=int(mm*12.34855))
                       for mm in (50,20,50,3)]
    out=run(c)
    assert not out.ok and 'budget exhausted' in out.reason
    assert [m[2] for m in u.moves] == [50,50,50]   # a 3 mm remainder is within counter tolerance: no sub-resolution catch-up
    assert out.travel_mm==120


@pytest.mark.parametrize('patch', [
    {'op_id':'old'}, {'session':999}, {'identity':[9]}, {'generation':0},
    {'valid':False}, {'stale':True}, {'padded':True}, {'attribution_failed':True},
    {'decoder_mm':float('nan')}, {'decoder_mm':80883}, {'decoder_mm':-1},
    {'motor_length_mm':-1}, {'motor_steps':float('inf')}, {'kind':'rollback'},
    {'requested_mm':51}, {'fields_valid':{'steps':True,'length':True,'decoder':False}},
    {'start_written_at':None}, {'read_requested_at':-1}, {'start_handle':None},
])
def test_torn_stale_and_unattributed_observations_never_allow_a_second_chunk(rig,patch):
    c,u,p=setup(rig,**patch)
    out=run(c)
    assert not out.ok and 'telemetry invalid' in out.reason
    assert [m[2] for m in u.moves] == [50]


@pytest.mark.parametrize('decoder', [21.9,22,25])
def test_partial_progress_continues_instead_of_percentage_slip_failure(rig,decoder):
    c,u,p=setup(rig,decoder_mm=decoder)
    c.config.feed_to_sensor_mm=100
    c.config.feed_retry_mm=0
    out=run(c)
    assert len(u.moves)>=4
    assert not out.contact
    assert all(m[2]<=50 for m in u.moves)
    assert sum(m[2] for m in u.moves)<=200


def test_arrival_still_requires_valid_correlated_chunk_telemetry(rig):
    c,u,p=setup(rig,decoder_mm=0,valid=False)
    u.filament_reaches_head_at_mm[0]=10
    out=run(c)
    assert not out.ok and 'telemetry invalid' in out.reason
    assert [m[2] for m in u.moves]==[50]
    assert len([call for call in u.calls if call[0]=='stop'])==1


def test_generation_replay_between_chunks_cannot_authorize_more_motion(rig):
    c,u,p=setup(rig)
    u.observed_feed=[dict(decoder_mm=50,motor_length_mm=50,motor_steps=617,generation=1)]*2
    out=run(c)
    assert not out.ok and 'generation' in out.reason
    assert len(u.moves)==2


def test_missing_record_is_not_safe_motion(rig):
    c,u,p=setup(rig)
    u.slot_report=lambda: [{'index':i,'telemetry':None} for i in range(4)]
    out=run(c)
    assert not out.ok and 'telemetry invalid' in out.reason
    assert len(u.moves)==1


def test_all_chunks_keep_one_absolute_deadline(rig):
    c,u,p=setup(rig)
    c.config.feed_timeout_s=1.2
    before=rig['clock'].now()
    out=run(c)
    assert not out.ok
    assert rig['clock'].now()-before <= 1.25
    assert len(u.moves)<=3


def test_v1_or_nontelemetry_retains_original_bounded_d18_path(rig):
    c,u,p=setup(rig)
    u.supports_motion_telemetry=False
    out=run(c)
    assert not out.ok and 'budget exhausted' in out.reason
    assert [m[2] for m in u.moves]==[1000,200]


def test_catchup_command_limit_stops_tiny_but_real_progress(rig):
    from openace.coordinator.edge_feed import MotionProgress
    progress=MotionProgress(100,100)
    while True:
        mm=progress.next_mm()
        if not mm:
            break
        progress.record(mm,20 if progress.commands==1 else 6)
    # 20 observed, then whole-remainder catch-ups each yielding 6 mm (real progress, above the
    # floor) until the commanded-travel ceiling (2x target) stops it short of the target.
    assert not progress.done and progress.commanded <= progress.budget
    assert 'catch-up budget' in progress.refusal('ace0:0')


def test_progress_floor_is_five_mm_or_ten_percent():
    from openace.coordinator.edge_feed import MotionProgress
    for requested,observed in [(900,5),(50,5),(5,.5)]:
        progress=MotionProgress(requested,requested)
        progress.record(requested,observed)
        assert progress.no_progress==0
        progress.record(requested,0)
        assert progress.no_progress==1


def test_progress_small_shortfall_is_done_without_catchup():
    """Live 2026-09-19: pre-clear 50 read 48 and the loop chased 2 mm catch-ups into a false stop."""
    from openace.coordinator.edge_feed import MotionProgress
    p = MotionProgress(50, 50)
    assert p.next_mm() == 50
    p.record(50, 48)
    assert p.done and p.next_mm() == 0 and p.no_progress == 0


def test_progress_carries_shortfall_then_completes():
    from openace.coordinator.edge_feed import MotionProgress
    p = MotionProgress(900, 900)
    assert p.next_mm() == 900
    p.record(900, 425)
    assert not p.done and p.next_mm() == 475
    p.record(475, 470)
    assert p.done and p.next_mm() == 0


def test_progress_two_no_progress_commands_stop():
    from openace.coordinator.edge_feed import MotionProgress
    p = MotionProgress(900, 150)
    for observed in (140, 0, 0):
        mm = p.next_mm(); assert mm == 150
        p.record(mm, observed)
    assert p.no_progress == 2 and p.next_mm() == 0 and "consecutive no-progress" in p.refusal("ace0:0")


def test_progress_never_commands_below_minimum():
    from openace.coordinator.edge_feed import MotionProgress
    p = MotionProgress(100, 50)
    p.record(p.next_mm(), 45); p.record(p.next_mm(), 43)   # observed 88 of 100: shortfall 12 > 10 mm tolerance
    assert p.next_mm() == 12
    r = MotionProgress(60, 50)
    r.record(r.next_mm(), 52)                              # shortfall 8 is within the 10 mm tolerance: done
    assert r.done and r.next_mm() == 0
    q = MotionProgress(200, 200)
    q.record(q.next_mm(), 185)                             # shortfall 15 > 10 mm: catch-up 15
    assert q.next_mm() == 15
    q2 = MotionProgress(200, 200)
    q2.record(q2.next_mm(), 230)                           # over is accepted as is
    assert q2.done and q2.next_mm() == 0
    c = MotionProgress(35, 5)                              # capture keeps its 5 mm steps
    assert c.next_mm() == 5


@pytest.mark.production_stall_moves
def test_production_stall_threshold_gives_worn_sections_several_attempts():
    """Operator, 2026-09-19: ground/thin sections slip in the gear and need extra pushes."""
    from openace.coordinator.edge_feed import MotionProgress
    assert MotionProgress.STALL_MOVES == 5
    p = MotionProgress(900, 150)
    for observed in (140, 0, 0, 0, 0, 0):
        mm = p.next_mm(); assert mm == 150, mm
        p.record(mm, observed)
    assert p.next_mm() == 0 and "5 consecutive" in p.refusal("ace0:0")


@pytest.mark.production_stall_moves
def test_single_chunk_probe_budget_allows_the_stall_attempts():
    """Live 2026-09-19: a 50 mm probe chunk read 5 then 0 and hit the 100 mm budget after two
    commands, so the five-attempt worn-section rule never applied."""
    from openace.coordinator.edge_feed import MotionProgress
    p = MotionProgress(50, 50)
    seen = []
    for observed in (5, 0, 0, 0, 0, 0):
        mm = p.next_mm(); assert mm > 0, (seen, p.commanded)
        seen.append(mm); p.record(mm, observed)
    assert p.no_progress == 5 and p.next_mm() == 0 and "5 consecutive" in p.refusal("ace0:3")
