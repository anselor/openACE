"""An OFF continuation can restore ownership, never establish a new cold load."""
import pytest
from openace.coordinator.select import Selection
from openace.interfaces.types import AssistCaps, ASSIST_BUFFER


def selection(rig, tool):
    c = rig['coord']
    return Selection(tool, c.default_map.get(tool), c.expectations, 0,
                     preserve_temperature=True)


@pytest.mark.parametrize('tool', [0, 4])
def test_preserving_temperature_requires_verified_exact_source(rig, tool):
    c, p = rig['coord'], rig['printer']
    before = list(p.calls)
    out = c.select_destination(selection(rig, tool))
    assert not out.ok and out.stage == 'preflight'
    assert p.calls == before and not rig['unit'].moves


@pytest.mark.parametrize('tool', [0, 4])
def test_preserving_temperature_never_heats_existing_load(rig, tool):
    c, p = rig['coord'], rig['printer']
    d = c.default_map.get(tool)
    if d.is_direct:
        p.set_sensor(d.head, True)
    assert c.select_tool(tool).ok
    p.set_temp(d.head, 0, 'test-off')
    before = len(p.calls)
    out = c.select_destination(selection(rig, tool))
    assert out.ok, out.reason
    assert not any(call[0] == 'set_temp' for call in p.calls[before:])
    assert p.snapshot().temps[d.head][1] == 0


@pytest.mark.parametrize('changed_fact', ['source', 'mount'])
def test_buffer_reconciliation_cannot_turn_preserve_into_cold_reload(rig, changed_fact):
    c, p = rig['coord'], rig['printer']
    assert c.select_tool(0).ok
    p.set_temp('h0', 0, 'test-off')
    rig['unit'].declare(assist=AssistCaps(kind=ASSIST_BUFFER, required_while_loading=True))
    original = c._prepare_buffer_selection
    def changed(*args):
        result = original(*args)
        if changed_fact == 'source':
            c.loaded.mark_unknown('h0', interrupted=True)
        else:
            p.mounted_override['h0'] = False
        return result
    c._prepare_buffer_selection = changed
    before = len(p.calls)
    out = c.select_destination(selection(rig, 0))
    assert not out.ok
    assert not any(call[0] == 'set_temp' for call in p.calls[before:])
