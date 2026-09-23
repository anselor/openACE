"""Independent review regressions for automatic unload's pre-motion contract."""


def test_unload_recipe_envelope_is_rejected_before_tip_motion(rig):
    c, p = rig['coord'], rig['printer']
    assert c.select_tool(0).ok
    # Adapter permits the machine's 1000 mm max-only bound; coordinator supports <=200.
    p.auto_unload_recipe = lambda head, material: (
        {'remainders': {'pla': 276}, 'classes': ('pla',), 'total_mm': 333}, [])
    p.unload_prep = lambda head, material, op: p._action('unload_prep', head, op,
        {'class': 'pla', 'net': 57, 'remainder': 276, 'target': p._temps[head][1]})
    p.calls.clear()
    rig['unit'].moves.clear()
    outcome = c.select_tool(1)
    assert not outcome.ok and outcome.stage == 'preflight', outcome
    assert not p.calls and not rig['unit'].moves
