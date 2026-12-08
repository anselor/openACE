"""UNLOAD-01: measure the assisted clearing reverse, don't repeat it blind.

docs/design/2026-12-06-unload01-measure-dont-repeat.md. Head 4 failed twice on 2026-12-05: five
identical 35 mm assisted reverses with the head sensor never clearing, then a 100 mm forward purge and
a "broken filament or faulty sensor" pause. Each try is now measured (the ACE encoder, through the
rollback counter window), the record keeps totals across tries, two tries in a row that moved nothing
stop the loop, and a forward purge runs only when the filament is known to be loose.
"""
import json

import pytest
from dataclasses import replace

from openace.binding.ui_status import ATTENTION_CODES
from openace.coordinator.unload import RETAINED_PURGE_MAX_MM, UNLOAD_SLACK_MM
from openace.interfaces.types import CounterSamplingCaps
from tests.coordinator.test_rollback_unload import configured


def measured(rig, travel_per_try=(0,), never_clears=True):
    """Rollback-assist rig whose unit samples assist counters. `travel_per_try[i]` is the encoder
    travel (mm, toward the unit) the window of try i reports (the last value repeats); None: that
    try's window has a gap. `never_clears`: the head sensor reads filament throughout."""
    c, u, p = configured(rig)
    u.declare(counter_sampling=CounterSamplingCaps(assist_bursts=True))
    c.config.unload_retries = 4
    assert c.assist_off('h0') == ''         # the load's feed assist is not part of the unload
    opened = []
    real_begin = u.begin_assist_window

    def begin(slot, assist_op_id, window_id, direction, interval_s, on_ready):
        travel = travel_per_try[min(len(opened), len(travel_per_try) - 1)]
        opened.append((window_id, direction))
        if travel is None:
            u.queue_assist_counter_samples(slot, [(0, 0, 0), (5, 5, -5), (-1, -1, 1), (6, 6, -6)])
        else:
            u.queue_assist_counter_samples(slot, [(0, 0, 0), (travel, travel, -travel)])
        return real_begin(slot, assist_op_id, window_id, direction, interval_s, on_ready)
    u.begin_assist_window = begin
    if never_clears:
        real_set = p.set_sensor

        def set_sensor(head, present):
            if head == 'h0' and present is False:
                return
            real_set(head, present)
        p.set_sensor = set_sensor
    return c, u, p, opened


def purges(p):
    return [mm for _head, mm, op in p.extrudes if ':tail:' in op]


def test_two_tries_that_moved_nothing_stop_and_pause_held_without_a_purge(rig):
    c, u, p, opened = measured(rig, travel_per_try=(0,))
    out = c.unload_head('h0')
    assert not out.ok
    tries = c.unload_status['tries']
    assert [t['verdict'] for t in tries] == ['none', 'none'], tries     # OD2: not five
    assert all(d == 'rollback' for _w, d in opened) and len(opened) == 2
    assert not purges(p), 'nothing is pushed forward when nothing moved'
    assert c.paused['stage'] == 'held' and ATTENTION_CODES['held'] == 'unload_stuck'
    reason = c.paused['reason']
    assert 'did not come back' in reason and 'Nothing was pushed forward' in reason, reason
    assert 'over 2 tries' in reason and 'encoder measured 0 mm' in reason, reason
    assert reason.endswith('try again'), reason
    assert c.unload_status['held'] is True
    assert c.loaded.get('h0').destination.slot == 0      # the record stays
    json.dumps(c.unload_status)


def test_totals_cover_every_try_not_only_the_last(rig):
    c, u, p, opened = measured(rig, travel_per_try=(0,))
    c.unload_head('h0')
    totals = c.unload_status['totals']
    per_try = [t['ext_mm'] for t in c.unload_status['tries']]
    assert totals['tries'] == 2 and totals['ext_completed_mm'] == sum(per_try) > per_try[0], totals
    ext = [a for a in c.unload_status['attempts'] if a['motor'] == 'ext' and ':rollback:' in a['id']]
    assert sum(a['mm'] for a in ext) == totals['ext_completed_mm']


def test_a_try_that_moved_resets_the_count(rig):
    c, u, p, opened = measured(rig, travel_per_try=(20, 0, 0))
    c.unload_head('h0')
    assert [t['verdict'] for t in c.unload_status['tries']] == ['moved', 'none', 'none']


def test_unmeasurable_tries_keep_the_retry_cap_and_pause_held_with_no_reading(rig):
    c, u, p, opened = measured(rig, travel_per_try=(None,))
    out = c.unload_head('h0')
    assert not out.ok
    tries = c.unload_status['tries']
    assert len(tries) == 1 + c.config.unload_retries and {t['verdict'] for t in tries} == {'unknown'}
    assert not purges(p)
    assert c.paused['stage'] == 'held'
    assert 'gave no reading on 5 tries' in c.paused['reason'], c.paused['reason']


def test_a_unit_without_counter_sampling_is_unknown_never_none(rig):
    c, u, p, opened = measured(rig, travel_per_try=(0,))
    u.declare(counter_sampling=CounterSamplingCaps(assist_bursts=False))
    c.unload_head('h0')
    assert {t['verdict'] for t in c.unload_status['tries']} == {'unknown'}
    assert not purges(p)


def test_case_b_enough_pull_back_purges_to_clear_then_the_past_clear_amount(rig):
    """The encoder says the strand end should have cleared the head: a broken piece is purged."""
    c, u, p, opened = measured(rig, travel_per_try=(200,))
    real_set = p.set_sensor
    state = {'pushed': 0}
    real_extrude = p.extrude

    def extrude(head, mm, op_id):
        if ':tail:' in op_id:
            state['pushed'] += mm
            if state['pushed'] >= 130:
                p.__class__.set_sensor(p, 'h0', False)
        return real_extrude(head, mm, op_id)
    p.extrude = extrude
    c.unload_head('h0')
    purge = c.unload_status['purge']
    assert purge['case'] == 'b' and purge['cleared_at_mm'] == 130, purge
    assert purge['purged_mm'] == 130 + int(c.config.runout_purge_mm)
    # This rig's unit cannot measure finite moves, so the spool-side piece is not localized: today's
    # broken-strand alert follows the purge (RB-28 P2, unchanged).
    assert "filament broke" in c.paused['reason'], c.paused['reason']


def test_case_b_threshold_includes_the_slack_allowance(rig):
    c, u, p, opened = measured(rig, travel_per_try=(0,))
    recipe_loose = []
    real = c._retained_case

    def spy(recipe, why):
        result = real(recipe, why)
        recipe_loose.append(c.unload_status['totals']['loose_mm'])
        return result
    c._retained_case = spy
    c.unload_head('h0')
    loose = recipe_loose[0]
    assert loose > 0
    # Just under loose + slack on one try: still held, nothing pushed.
    rig2 = __import__('tests.conftest', fromlist=['build_rig']).build_rig()
    c2, u2, p2, _ = measured(rig2, travel_per_try=(loose + UNLOAD_SLACK_MM - 2,))
    c2.config.unload_retries = 0
    c2.unload_head('h0')
    assert c2.paused['stage'] == 'held' and not purges(p2)


def test_case_b_cap_never_pushes_more_than_500_and_pauses_retained(rig):
    c, u, p, opened = measured(rig, travel_per_try=(200,))
    out = c.unload_head('h0')
    assert not out.ok
    search = RETAINED_PURGE_MAX_MM - int(c.config.runout_purge_mm)
    assert sum(purges(p)) == search <= RETAINED_PURGE_MAX_MM
    assert c.paused['stage'] == 'retained'
    reason = c.paused['reason']
    assert 'after purging %d mm at the purge spot' % search in reason, reason
    assert "would have cleared the head" in reason and '(what openACE saw: ' in reason


def test_a_failed_park_before_the_purge_pushes_nothing(rig):
    c, u, p, opened = measured(rig, travel_per_try=(200,))
    real_park = c._park
    state = {'in_purge': False}
    real_problem = c._purge_spot_problem

    def problem(head):
        state['in_purge'] = True
        return 'moved away'
    c._purge_spot_problem = problem

    def park(head, op, sub=None):
        if state['in_purge']:
            from openace.interfaces.types import OpResult
            return OpResult(False, op, 'blocked')
        return real_park(head, op, sub) if sub else real_park(head, op)
    c._park = park
    out = c.unload_head('h0')
    assert not out.ok and not purges(p)
    assert c.paused['stage'] == 'retained'
    assert 'could not reach the purge spot, so nothing was pushed forward' in c.paused['reason']


def test_leaving_the_purge_spot_mid_purge_stops_it_and_reports_the_amount(rig):
    c, u, p, opened = measured(rig, travel_per_try=(200,))
    real_problem = c._purge_spot_problem
    calls = {'n': 0}

    def problem(head):
        calls['n'] += 1
        return 'moved away' if calls['n'] > 4 else ''
    c._purge_spot_problem = problem
    out = c.unload_head('h0')
    assert not out.ok
    assert 0 < sum(purges(p)) < 100
    assert 'left the purge spot after %d mm' % sum(purges(p)) in c.paused['reason'], c.paused['reason']


def test_case_a_the_slot_empty_tail_is_bounded_by_its_distance_not_500(rig):
    """Owner: a 1.1 m tail clears in one go; the bound is the slot's distance to the head + 100."""
    c, u, p, opened = measured(rig, travel_per_try=(0,))
    c.config.path_clear_mm['ace0:0'] = 1100
    real_extrude = p.extrude
    state = {'pushed': 0}

    def extrude(head, mm, op_id):
        if ':tail:' in op_id:
            state['pushed'] += mm
            if state['pushed'] >= 1050:
                p.__class__.set_sensor(p, 'h0', False)
        return real_extrude(head, mm, op_id)
    p.extrude = extrude
    u.remove(0)                             # the spool ran out; its tail is in the head
    out = c.unload_head('h0')
    assert out.ok, (out, c.unload_status.get('purge'))
    purge = c.unload_status['purge']
    assert purge['case'] == 'a' and purge['cleared_at_mm'] == 1050
    assert purge['purged_mm'] == 1050 + int(c.config.runout_purge_mm) > RETAINED_PURGE_MAX_MM


def test_per_try_fields_start_fresh(rig):
    c, u, p, opened = measured(rig, travel_per_try=(0,))
    seen = []
    real = c._auto_assisted_reverse

    def spy(*args):
        seen.append((c.unload_status.get('inlet_clear_edge_phase'), c.unload_status.get('state')))
        c.unload_status['inlet_clear_edge_phase'] = 'clearing'      # as if this try saw an edge
        return real(*args)
    c._auto_assisted_reverse = spy
    c.unload_head('h0')
    assert len(seen) >= 2 and all(edge is None for edge, _state in seen[1:]), seen


def test_window_order_open_before_the_reverse_finish_after_the_confirmed_stop(rig):
    c, u, p, opened = measured(rig, travel_per_try=(0,))
    order = []
    real_begin, real_finish, real_retract = u.begin_assist_window, u.finish_assist_window, p.retract

    def begin(*args):
        order.append('open')
        return real_begin(*args)

    def finish(*args):
        order.append('finish')
        return real_finish(*args)

    def retract(head, mm, op_id):
        if ':rollback:' in op_id:
            order.append('reverse')
        return real_retract(head, mm, op_id)
    real_assist = u.assist

    def assist(slot, on, op, direction='feed', purpose=None):
        if not on and order and order[-1] == 'reverse':
            order.append('stop')
        return real_assist(slot, on, op, direction, purpose=purpose)
    u.begin_assist_window, u.finish_assist_window, p.retract, u.assist = begin, finish, retract, assist
    c.unload_head('h0')
    first = order[:order.index('finish') + 1]
    assert first[0] == 'open' and 'reverse' in first and first.index('stop') < first.index('finish'), order


def test_a_reading_from_another_device_is_unknown(rig):
    c, u, p, opened = measured(rig, travel_per_try=(0,))
    real_finish = u.finish_assist_window

    def finish(window_id, settle_s, required_mm, on_done):
        return real_finish(window_id, settle_s, required_mm,
                           lambda r: on_done(replace(r, device='someone-else')))
    u.finish_assist_window = finish
    c.unload_head('h0')
    assert {t['verdict'] for t in c.unload_status['tries']} == {'unknown'}


def test_an_early_exit_cancels_the_window(rig):
    c, u, p, opened = measured(rig, travel_per_try=(0,))
    cancelled = []
    real_cancel = u.cancel_assist_window

    def cancel(window_id, reason):
        cancelled.append(window_id)
        return real_cancel(window_id, reason)
    u.cancel_assist_window = cancel
    from openace.interfaces.types import OpResult
    p.retract = lambda head, mm, op_id: OpResult(False, op_id, 'refused')
    c.unload_head('h0')
    assert cancelled and not u._burst_windows




def test_the_swap_path_pauses_held_too_and_the_print_is_paused_not_cancelled(rig):
    c, u, p, opened = measured(rig, travel_per_try=(0,))
    c.config.print_active = lambda: True
    out = c.select_tool(1)
    assert not out.ok
    assert len(c.unload_status['tries']) == 2 and not purges(p)
    assert c.paused['stage'] == 'held' and c.paused['tool'] == 1
    assert c.paused['reason'].endswith('press Resume to try again'), c.paused['reason']
    assert c.loaded.get('h0').destination.slot == 0       # still on record; nothing incoming moved
    assert not [m for m in u.moves if m[1] == 1]


def test_case_a_search_reaches_the_head_distance_plus_the_past_clear_amount(rig):
    """Review: head_mm runs from the ACE rest, past the feeder grip, so the tail can be longer than it;
    the search ends at head_mm + runout_purge_mm (1200 for 1100), then pauses with the amount."""
    c, u, p, opened = measured(rig, travel_per_try=(0,))
    c.config.path_clear_mm['ace0:0'] = 1100
    u.remove(0)
    out = c.unload_head('h0')
    assert not out.ok
    assert sum(purges(p)) == 1100 + int(c.config.runout_purge_mm) == 1200
    assert c.paused['stage'] == 'retained'
    assert 'after purging 1200 mm' in c.paused['reason'] and 'reads empty' in c.paused['reason']


def test_case_a_a_short_distance_never_searches_less_than_the_fallback(rig):
    c, u, p, opened = measured(rig, travel_per_try=(0,))
    c.config.path_clear_mm['ace0:0'] = 50
    u.remove(0)
    c.unload_head('h0')
    assert sum(purges(p)) == RETAINED_PURGE_MAX_MM - int(c.config.runout_purge_mm)


# ---- code review round (tests written before the fixes) ------------------------------------------

def _open_windows(u):
    return dict(u._burst_windows)


def test_an_exception_while_the_window_waits_for_its_baseline_leaves_no_window_open(rig):
    """Review 1: the window is opened inside the try/finally; whatever was opened is cancelled."""
    c, u, p, opened = measured(rig, travel_per_try=(0,))
    real_pump = c.config.pump
    state = {'armed': False}
    real_begin = u.begin_assist_window

    def begin(*args):
        state['armed'] = True
        return real_begin(*args)
    u.begin_assist_window = begin

    def pump():
        if state['armed']:
            state['armed'] = False
            raise RuntimeError('reactor fault while waiting for the baseline')
        return real_pump()
    c.config.pump = pump
    try:
        c.unload_head('h0')
    except RuntimeError:
        pass
    assert opened, 'a window was opened'
    assert not _open_windows(u), u._burst_windows


def test_a_failing_finish_cancels_the_window_and_the_try_is_unknown(rig):
    """Review 2: a raising finish is contained: the window is cancelled, logged, the try unknown."""
    c, u, p, opened = measured(rig, travel_per_try=(0,))

    def finish(*args):
        raise RuntimeError('finish raised')
    u.finish_assist_window = finish
    out = c.unload_head('h0')
    assert not out.ok
    assert not _open_windows(u)
    assert {t['verdict'] for t in c.unload_status['tries']} == {'unknown'}


def test_a_failing_finish_does_not_mask_the_reverse_s_own_exception(rig):
    c, u, p, opened = measured(rig, travel_per_try=(0,))

    def finish(*args):
        raise RuntimeError('finish raised')
    u.finish_assist_window = finish
    real_retract = p.retract

    def retract(head, mm, op_id):
        if ':rollback:' in op_id:
            raise ValueError('the reverse itself raised')
        return real_retract(head, mm, op_id)
    p.retract = retract
    with pytest.raises(ValueError):
        c.unload_head('h0')
    assert not _open_windows(u)


@pytest.mark.parametrize('field,value', [('reason', 'read timed out'), ('assist_op_id', 'other:start'),
                                         ('direction', 'feed'), ('unit', 'ace9'),
                                         ('window_id', 'another-window'), ('slot', 3),
                                         ('session', 99), ('device', 'someone-else')])
def test_a_reading_that_does_not_match_or_carries_a_reason_is_unknown(rig, field, value):
    """Review 3 and 8: correlation as load verification does it, and a reading with a reason."""
    c, u, p, opened = measured(rig, travel_per_try=(0,))
    real_finish = u.finish_assist_window

    def finish(window_id, settle_s, required_mm, on_done):
        return real_finish(window_id, settle_s, required_mm,
                           lambda r: on_done(replace(r, **{field: value})))
    u.finish_assist_window = finish
    c.unload_head('h0')
    assert {t['verdict'] for t in c.unload_status['tries']} == {'unknown'}, c.unload_status['tries']


def test_a_disconnected_unit_at_finish_gives_no_reading(rig):
    c, u, p, opened = measured(rig, travel_per_try=(0,))
    real_snapshot = u.snapshot
    state = {'finishing': False}
    real_finish = u.finish_assist_window

    def finish(*args):
        state['finishing'] = True
        try:
            return real_finish(*args)
        finally:
            pass
    u.finish_assist_window = finish

    def snapshot():
        snap = real_snapshot()
        return replace(snap, connected=False) if state['finishing'] else snap
    u.snapshot = snapshot
    c._finish_probe = True
    try:
        c.unload_head('h0')
    except Exception:
        pass
    tries = (c.unload_status or {}).get('tries') or []
    assert tries and tries[0]['verdict'] == 'unknown', tries


def test_a_sensor_turning_unreadable_is_unknown_not_moved(rig):
    """Review 4: present -> None is not a change of reading."""
    from openace.interfaces.types import BurstWindowResult
    c, u, p, opened = measured(rig, travel_per_try=(0,))
    from openace.model.topology import Destination
    old = Destination('h0', 'ace0', 0)
    caps = c.printer.capabilities().heads['h0']
    c.unload_status = {'inlet_clear_edge_phase': None}
    clean = BurstWindowResult('ace0', 'ace0', 1, 0, 'x:start', 'w', 'rollback', 0.0, 1.0, .2, 0.0,
                              0.0, 0.0, 0.0, 'no_observation')
    c._presence = lambda head, caps: None
    row = c._record_try(old, caps, clean, 35, 35, True, None, None)
    assert row['verdict'] == 'unknown', row


def test_a_sensor_change_counts_as_moved(rig):
    c, u, p, opened = measured(rig, travel_per_try=(0,), never_clears=False)
    real_retract = p.retract

    def retract(head, mm, op_id):
        result = real_retract(head, mm, op_id)
        if ':rollback:' in op_id:
            rig['clock'].schedule(rig['clock'].now() + .1, lambda: p.set_sensor('h0', False))
        return result
    p.retract = retract
    c.unload_head('h0')
    assert c.unload_status['tries'][0]['verdict'] == 'moved', c.unload_status['tries']


def test_a_rejected_baseline_gives_unknown(rig):
    c, u, p, opened = measured(rig, travel_per_try=(0,))
    def begin(slot, assist_op_id, window_id, direction, interval_s, on_ready):
        u.queue_assist_counter_samples(slot, [(0, 0, 5)])     # wrong direction for a rollback
        return type(u).begin_assist_window(u, slot, assist_op_id, window_id, direction, interval_s, on_ready)
    u.begin_assist_window = begin
    c.unload_head('h0')
    assert {t['verdict'] for t in c.unload_status['tries']} == {'unknown'}
    assert not _open_windows(u)


def _loose(rig_factory):
    from tests.conftest import build_rig
    c, u, p, _ = measured(build_rig(), travel_per_try=(0,))
    c.config.unload_retries = 0
    c.unload_head('h0')
    return c.unload_status['totals']['loose_mm']


def test_the_exact_threshold_is_case_b(rig):
    loose = _loose(None)
    c, u, p, opened = measured(rig, travel_per_try=(loose + UNLOAD_SLACK_MM,))
    c.config.unload_retries = 0
    c.unload_head('h0')
    assert c.unload_status.get('purge', {}).get('case') == 'b', c.unload_status.get('purge')


def test_case_b_uses_the_largest_single_try_not_the_sum(rig):
    """Lead (review 9): buffer slack re-taken on every try against a held strand must not add up past
    the threshold. Three or more tries of 25 mm on a held strand are case (c)."""
    c, u, p, opened = measured(rig, travel_per_try=(25,))
    c.unload_head('h0')
    tries = c.unload_status['tries']
    assert len(tries) >= 3 and sum(t['ace_encoder_mm'] for t in tries) >= 75
    assert c.unload_status['totals']['loose_mm'] + UNLOAD_SLACK_MM <= sum(t['ace_encoder_mm'] for t in tries)
    assert c.paused['stage'] == 'held' and not purges(p)


def test_case_a_uses_the_learned_rb25_head_distance(rig):
    c, u, p, opened = measured(rig, travel_per_try=(0,))
    c._distances = lambda d: (None, 900.0)          # learned; path_clear_mm (50) is only the fallback
    u.remove(0)
    c.unload_head('h0')
    assert sum(purges(p)) == 900 + int(c.config.runout_purge_mm), c.unload_status.get('purge')


def test_pairs_mode_keeps_today_s_runout_tail_purge(rig):
    """Review 6: pairs mode is out of scope; a released tail there keeps today's purge."""
    c = rig['coord']
    assert c.select_tool(0).ok
    c.config.path_clear_mm['ace0:0'] = 1100
    rig['unit'].remove(0)
    c.unload_head('h0')
    assert sum(mm for _h, mm, op in rig['printer'].extrudes if ':tail:' in op) <= 2 * int(c.config.runout_purge_mm)
    assert 'purge' not in (c.unload_status or {})


def test_purge_stop_and_refusal_texts_say_what_to_do_next(rig):
    """Review 5."""
    c, u, p, opened = measured(rig, travel_per_try=(200,))
    from openace.interfaces.types import OpResult
    real_extrude = p.extrude

    def extrude(head, mm, op_id):
        if ':tail:' in op_id:
            return OpResult(False, op_id, 'refused by the target')
        return real_extrude(head, mm, op_id)
    p.extrude = extrude
    c.unload_head('h0')
    assert 'refused by the target; try again' in c.paused['reason'], c.paused['reason']


def test_the_operation_note_names_the_amount_and_the_slot(rig):
    """Review 7."""
    c, u, p, opened = measured(rig, travel_per_try=(200,))
    real_extrude = p.extrude
    state = {'pushed': 0}

    def extrude(head, mm, op_id):
        if ':tail:' in op_id:
            state['pushed'] += mm
            if state['pushed'] >= 130:
                p.__class__.set_sensor(p, 'h0', False)
        return real_extrude(head, mm, op_id)
    p.extrude = extrude
    c.unload_head('h0')
    # RB-35 §3: the note is the purge's own labelled words, with no head id ("purged N mm of <slot>'s filament ...")
    assert "purged 230 mm of ace0:0's filament" in c.last_note and "head h0" not in c.last_note, c.last_note


def test_raw_samples_are_logged_capped_at_64(rig, caplog):
    import logging
    c, u, p, opened = measured(rig, travel_per_try=(0,))
    real_begin = u.begin_assist_window

    def begin(slot, assist_op_id, window_id, direction, interval_s, on_ready):
        reply = real_begin(slot, assist_op_id, window_id, direction, interval_s, on_ready)
        u.queue_assist_counter_samples(slot, [(i, i, -0.0) for i in range(100)])
        return reply
    u.begin_assist_window = begin
    with caplog.at_level(logging.INFO):
        c.unload_head('h0')
    lines = [r.getMessage() for r in caplog.records if 'unload try samples' in r.getMessage()]
    assert lines, 'raw samples are logged'
    payload = json.loads(lines[0].split('unload try samples ', 1)[1])
    assert len(payload['samples']) == 64 and payload['samples_omitted'] > 0


def test_resume_after_held_runs_only_the_measured_reverse_and_completes(rig):
    """Review 8: the next press picks up where it stopped: no second tip shaping."""
    c, u, p, opened = measured(rig, travel_per_try=(0,))
    p.extruder_position = lambda head: 0.0                     # UX-07 R3: the shaped tip's E is checked
    out = c.unload_head('h0')
    assert not out.ok and c.paused['stage'] == 'held'
    segments = []
    real_segment = p.run_tip_segment

    def segment(*args):
        segments.append(args)
        return real_segment(*args)
    p.run_tip_segment = segment
    p.set_sensor = p.__class__.set_sensor.__get__(p)          # the hold is cleared
    real_retract = p.retract

    def retract(head, mm, op_id):
        result = real_retract(head, mm, op_id)
        if ':rollback:' in op_id:
            rig['clock'].schedule(rig['clock'].now() + .1, lambda: p.set_sensor('h0', False))
        return result
    p.retract = retract
    out = c.unload_head('h0')
    assert out.ok, out
    assert not segments, 'the tip was not shaped a second time'
    assert c.loaded.get('h0').verified_empty


@pytest.mark.parametrize('scenario', ['held', 'unknown', 'b_cleared', 'b_cap', 'a_cap', 'park_failed'])
def test_status_and_pause_are_plain_json_in_every_case(rig, scenario):
    travel = {'held': (0,), 'unknown': (None,), 'b_cleared': (200,), 'b_cap': (200,), 'a_cap': (0,),
              'park_failed': (200,)}[scenario]
    c, u, p, opened = measured(rig, travel_per_try=travel)
    if scenario == 'b_cleared':
        real_extrude = p.extrude

        def extrude(head, mm, op_id):
            if ':tail:' in op_id:
                p.__class__.set_sensor(p, 'h0', False)
            return real_extrude(head, mm, op_id)
        p.extrude = extrude
    if scenario == 'a_cap':
        u.remove(0)
    if scenario == 'park_failed':
        from openace.interfaces.types import OpResult
        real_park, flag = c._park, {'purge': False}

        def problem(head):
            flag['purge'] = True
            return 'moved away'
        c._purge_spot_problem = problem
        c._park = lambda head, op, sub=None: (OpResult(False, op, 'blocked') if flag['purge']
                                             else real_park(head, op))
    c.unload_head('h0')
    json.dumps(c.unload_status)
    json.dumps(c.paused)


def test_a_driver_that_raises_at_sampling_start_never_ends_the_unload(rig):
    """No halting errors: a measurement failure leaves the try unmeasured ('unknown'); the reverse runs."""
    c, u, p, opened = measured(rig, travel_per_try=(0,))

    def begin(*args):
        raise RuntimeError('serial write failed')
    u.begin_assist_window = begin
    p.retracts.clear()
    out = c.unload_head('h0')
    assert any(':rollback:' in op for _h, _mm, op in p.retracts), 'the reverse ran'
    assert c.unload_status['tries'] and {t['verdict'] for t in c.unload_status['tries']} == {'unknown'}
    assert c.paused['stage'] == 'held'
    assert not _open_windows(u)
