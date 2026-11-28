"""A load whose auto-advance will not move the filament gets one bounded plain feed first.

Live 2026-09-27: after an unload, yellow sat a few mm short of h2's inlet; five auto-advance probes
each moved it 0 mm (the assist feeds only while something downstream pulls) and the load paused.
"""
from types import SimpleNamespace

from openace.coordinator.typed_failure import OutcomeClass, TypedFailure
from openace.model.topology import Destination


def nudge_result(ok, travel_mm, attempts, contact, reason='', classes=()):
    """An edge-feed result as `_edge_feed` returns it: the reason carries its typed classes."""
    reason = TypedFailure(classes, reason) if not ok else reason
    return SimpleNamespace(ok=ok, travel_mm=travel_mm, reason=reason, attempts=attempts, contact=contact,
                           classes=frozenset(classes))

STALL = (OutcomeClass.NO_PROGRESS,)


def _rig(rig, monkeypatch, nudge):
    c = rig['coord']
    c.operation_manager.ensure('load', 'h0')   # a live operation owns the load (track 1, I4)
    rig['unit'].declare(assist_probe_travel=True)
    d = Destination('h0', 'ace0', 0)
    c._adaptive_freeze = lambda dd: dict(session=rig['unit'].snapshot().session,
                                          unit_identity=c._unit_identity(rig['unit']))
    probes = []
    def probe(dd, op, serial, time_s, frozen, **kw):
        probes.append(serial)
        return {'reason': '', 'travel_mm': 0, 'arrived': False, 'contact': True}
    c._adaptive_assist_probe = probe
    c._overfeed_retract = lambda *a, **k: {'reason': '', 'withdrawn_mm': 0.0, 'remaining_mm': 0.0,
                                           'command_count': 1}
    calls = []
    def fake_edge_feed(dest, op, **kw):
        calls.append((op, kw.get('total_override')))
        return nudge
    monkeypatch.setattr(c, '_edge_feed', fake_edge_feed)
    return c, d, probes, calls


def test_a_nudge_that_reaches_the_inlet_completes_the_load(rig, monkeypatch):
    c, d, probes, calls = _rig(rig, monkeypatch, nudge_result(True, 6.0, [1], False))
    assert c._assist_load(d, 'load') == ''
    assert len(probes) == 1 and len(calls) == 1 and calls[0][1] == 100
    assert any('nudge' in a for a in c.adaptive_status['attempts'])


def test_a_nudge_that_does_not_move_falls_back_to_the_retries(rig, monkeypatch):
    c, d, probes, calls = _rig(rig, monkeypatch,
                               nudge_result(False, 0.0, [1, 2], True, 'no-progress', STALL))
    why = c._assist_load(d, 'load')
    assert 'met resistance' in why
    assert len(calls) == 1                         # nudged once, not on every retry


def test_a_nudge_that_fails_for_a_non_physical_reason_says_so_and_moves_nothing_more(rig, monkeypatch):
    """Codex, 2026-09-27: a session change or unconfirmed stop is not resistance."""
    c, d, probes, calls = _rig(rig, monkeypatch,
                               nudge_result(False, 0.0, [1], False, 'stop unconfirmed after the feed',
                                            (OutcomeClass.STOP_UNCONFIRMED,)))
    why = c._assist_load(d, 'load')
    assert why.startswith('the nudge toward the h0 inlet failed: stop unconfirmed')
    assert len(probes) == 1                        # no further probe after an unresolved stop


def test_no_nudge_when_the_attempt_budget_cannot_cover_it(rig, monkeypatch):
    c, d, probes, calls = _rig(rig, monkeypatch, nudge_result(True, 6.0, [1], False))
    c.config.adaptive_attempts = 3                 # probe 1 + nudge 2 leaves no room for the pull-back
    c._assist_load(d, 'load')
    assert calls == []


def test_a_nudge_that_creeps_then_contacts_at_the_budget_boundary_keeps_its_pull_back_inside(rig, monkeypatch):
    """Codex, 2026-09-27: probe (1) + nudge (2) + the pull-back after contact (1) must fit."""
    c, d, probes, calls = _rig(rig, monkeypatch,
                               nudge_result(False, 4.0, [1, 2], True, 'no-progress', STALL))
    retracts = []
    c._overfeed_retract = lambda dd, op, serial, mm, frozen, **kw: retracts.append(serial) or \
        {'reason': '', 'withdrawn_mm': mm, 'remaining_mm': 0.0, 'command_count': 1}
    c.config.adaptive_attempts = 4
    c._assist_load(d, 'load', retries=0)
    assert len(calls) == 1 and retracts and max(retracts) <= 4


def test_the_pull_back_is_given_the_remaining_budget_and_its_catch_ups_are_counted(rig, monkeypatch):
    """Codex, 2026-09-27: a short first reverse needs a catch-up; at the budget boundary the pull-back
    must receive what is left, and an incomplete one stops the load rather than retrying."""
    c, d, probes, calls = _rig(rig, monkeypatch,
                               nudge_result(False, 4.0, [1, 2], True, 'no-progress', STALL))
    seen = []
    def pull(dd, op, serial, mm, frozen, command_limit=None):
        seen.append(command_limit)
        return {'reason': 'attempt budget exhausted while pulling the filament back',
                'withdrawn_mm': 0.0, 'remaining_mm': float(mm), 'command_count': command_limit}   # nothing came back
    c._overfeed_retract = pull
    c.config.adaptive_attempts = 4
    why = c._assist_load(d, 'load', retries=4)
    assert seen == [1]                             # probe 1 + nudge 2 used; exactly one left
    assert 'could not be pulled all the way back' in why
    assert len(probes) == 1                        # no retry after an incomplete withdrawal


def test_a_stall_backs_off_50_mm_and_pushes_again_twice_before_the_full_pull_back(rig, monkeypatch):
    """Owner, 2026-11-27: "a short pullback of 50mm and repush on a stall twice to see if a short
    repush gets past the issue"."""
    c, d, probes, calls = _rig(rig, monkeypatch, nudge_result(False, 0.0, [1, 2], True, 'no-progress', STALL))
    travel = iter([1400.0, 0.0, 0.0, 0.0])
    def probe(dd, op, serial, time_s, frozen, **kw):
        mm = next(travel)
        probes.append(mm)
        return {'reason': '', 'travel_mm': mm, 'arrived': False, 'contact': mm < 5}
    c._adaptive_assist_probe = probe
    pulls = []
    def pull(dd, op, serial, mm, frozen, command_limit=None):
        pulls.append(round(mm))
        return {'reason': '', 'withdrawn_mm': float(mm), 'remaining_mm': 0.0, 'command_count': 1}
    c._overfeed_retract = pull
    why = c._assist_load(d, 'load', retries=0)
    assert pulls == [50, 50, 1235]                 # two short ones, then 95% of what is still out (never chased to "all")
    assert len(probes) == 4 and 'met resistance' in why


def test_a_short_re_push_that_gets_through_completes_the_load(rig, monkeypatch):
    c, d, probes, calls = _rig(rig, monkeypatch, nudge_result(False, 0.0, [1, 2], True, 'no-progress', STALL))
    steps = iter([(1400.0, False), (0.0, False), (62.0, True)])
    def probe(dd, op, serial, time_s, frozen, **kw):
        mm, arrived = next(steps)
        return {'reason': '', 'travel_mm': mm, 'arrived': arrived, 'contact': not arrived and mm < 5}
    c._adaptive_assist_probe = probe
    pulls = []
    c._overfeed_retract = lambda dd, op, serial, mm, frozen, command_limit=None: (
        pulls.append(round(mm)), {'reason': '', 'withdrawn_mm': float(mm), 'remaining_mm': 0.0, 'command_count': 1})[1]
    assert c._assist_load(d, 'load', retries=0) == ''
    assert pulls == [50]
