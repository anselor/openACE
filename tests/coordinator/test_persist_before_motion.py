"""RB-28 T-S1: every motion has a saved record naming its source before it starts; a failed save means
no motion.

The audit watches what is SAVED (the registry's owner callback), not the live record: a restart sees only
the saved one. Each ACE feed or retract on (unit, slot) must find, already saved, either the head record
naming that slot or a parked record for that route.
"""
import pytest

from openace.model.loaded import Evidence, HeadLoad, destination_key
from openace.model.topology import Destination


def audited(rig):
    loaded, coord, unit = rig['loaded'], rig['coord'], rig['unit']
    saved = {'loads': {h: l for h, l in loaded.all().items()}, 'parked': dict(loaded.parked_records())}
    owner = loaded.on_change

    def on_change(head, load, interrupted=False):
        answer = owner(head, load, interrupted) if owner is not None else True
        if answer is not False:
            saved['loads'][head] = load
            saved['parked'] = dict(loaded.parked_records())
        return answer
    loaded.on_change = on_change
    violations = []

    def check(kind, slot):
        head = coord.topology.head_for_slot(unit.unit_id, slot)
        if head is None:
            return
        d = Destination(head, unit.unit_id, slot)
        load = saved['loads'].get(head)
        named = load is not None and load.destination == d
        parked = destination_key(d) in saved['parked']
        if not (named or parked):
            violations.append((kind, slot, load))

    for kind in ('feed', 'retract'):
        real = getattr(unit, kind)
        def wrapped(slot, *a, _real=real, _kind=kind, **k):
            check(_kind, slot)
            return _real(slot, *a, **k)
        setattr(unit, kind, wrapped)
    return violations


def test_every_ace_motion_of_a_swap_has_its_source_saved_first(rig):
    violations = audited(rig)
    c = rig['coord']
    for tool in (0, 1, 0, 2, 3):
        out = c.select_tool(tool)
        assert out.ok, out
    for head in ('h0', 'h1'):
        out = c.unload_head(head)
        assert out.ok, out
    assert violations == []


def test_a_failed_save_before_a_load_moves_nothing(rig):
    c, unit = rig['coord'], rig['unit']
    rig['loaded'].on_change = lambda head, load, interrupted=False: False
    moves = len(unit.moves)
    out = c.select_tool(0)
    assert not out.ok
    assert len(unit.moves) == moves


def test_a_failed_save_before_an_unload_moves_nothing(rig):
    c, unit = rig['coord'], rig['unit']
    assert c.select_tool(0).ok
    rig['loaded'].on_change = lambda head, load, interrupted=False: False
    moves = len(unit.moves)
    out = c.select_tool(1)
    assert not out.ok
    assert len(unit.moves) == moves
