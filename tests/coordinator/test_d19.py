"""Unresolved stop checks include every participating unit, before and after yielding barriers."""


def test_shared_guard_checks_all_units_even_when_first_is_clear(rig):
    c, u = rig['coord'], rig['unit']
    c.units['second'] = u
    c._mark_stop_pending('second')
    assert 'second' in c._unit_stop_refusal('ace0', 'second')




