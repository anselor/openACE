"""Unresolved stop checks include every participating unit, before and after yielding barriers."""
from tests.coordinator.test_qualify import reverse_ready, stage


def test_shared_guard_checks_all_units_even_when_first_is_clear(rig):
    c, u = rig['coord'], rig['unit']
    c.units['second'] = u
    c.stop_pending['second'] = True
    assert 'second' in c._unit_stop_refusal('ace0', 'second')


def test_revalidation_rechecks_driver_obligation_after_barrier(rig):
    reverse_ready(rig)
    c, p, u = rig['coord'], rig['printer'], rig['unit']
    pending = []
    u.stop_obligations = lambda: tuple(pending)
    original = p.settle_motion
    def settle():
        result = original()
        pending.append(3)
        return result
    p.settle_motion = settle
    result = stage(rig, 'unload_pair', mm=1)
    assert not result.ok and 'unresolved stop' in result.reason
    assert not p.retracts
    assert c.stop_pending['ace0']


def test_resolve_cannot_release_a_driver_only_stop_obligation(rig):
    from tests.coordinator.test_qualify import cleaned, held
    cleaned(rig)
    c, u = rig['coord'], rig['unit']
    assert not c.stop_pending.get('ace0')
    u.stop_obligations = lambda: (2,)
    before = held(rig)
    result = stage(rig, 'resolve', confirm=True, result='clear')
    assert not result.ok and 'unresolved stop' in result.reason
    assert result.state == 'cleaned'
    assert held(rig) == before
    assert c.loaded.get('h0').state == 'unknown'
    assert c.stop_pending['ace0']
