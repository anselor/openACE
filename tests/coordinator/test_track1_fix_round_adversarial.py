"""Additional independent attacks on track1 d79b14e; no production substitutions."""
from dataclasses import replace

from openace.model.topology import Destination




def test_new_driver_obligation_during_reread_blocks_tip_pulls(rig, monkeypatch):
    c, p, u, clock = rig['coord'], rig['printer'], rig['unit'], rig['clock']
    assert c.select_tool(0).ok
    p.calls.clear()
    original = u.snapshot
    state = {}
    obligations = []
    monkeypatch.setattr(u, 'stop_obligations', lambda: list(obligations))

    def snapshot():
        snap = original()
        if not state and any(name == 'park' for name, _, _ in p.calls):
            state['start'] = clock.now()
            # A new unresolved stop on another slot becomes visible through the driver
            # contract during the settle, without a terminal MOTION_FAULT callback.
            clock.schedule(clock.now() + .2, lambda: obligations.append(1))
        if state and clock.now() < state['start'] + .3:
            slots = list(snap.slots)
            slots[0] = replace(slots[0], present=None)
            return replace(snap, slots=slots)
        return snap

    u.snapshot = snapshot
    out = c.select_tool(1)
    assert obligations == [1], state
    assert not out.ok, out
    assert not any(name in ('tip_heat', 'tip_segment') for name, _, _ in p.calls), p.calls
