"""RB-28 T-P4: changing between hand-fed and ACE filament on a sensor-equipped head, with no question.

Hand-loaded filament, ACE tool wanted: openACE heats, tip-shapes it, makes one extruder reverse out of
the gears and says to pull it out; once the head's sensor reads clear the next press loads the ACE tool.
ACE filament, hand-fed tool wanted: openACE unloads it to rest; the hand-load flow follows.
"""
from openace.model.loaded import Evidence, HeadLoad
from openace.model.topology import Destination
from tests.coordinator.test_source_provenance import PLA

HAND, ACE0 = Destination('h0'), Destination('h0', 'ace0', 0)


def hand_loaded(rig):
    rig['default'].assign(5, HAND, rig['topo'])
    rig['printer'].set_sensor('h0', True)
    rig['loaded'].set('h0', HeadLoad.loaded(HAND, PLA, Evidence.TOOLHEAD_SENSOR))


def test_hand_filament_is_freed_and_the_person_asked_to_pull_it_out_then_the_ace_tool_loads(rig):
    c, p = rig['coord'], rig['printer']
    hand_loaded(rig)
    out = c.select_tool(0)
    assert not out.ok and out.stage == 'hand_loaded'
    assert out.reason.startswith('head h0 has hand-loaded filament. Pull it out of head h0')
    assert [name for name, _h, _op in p.calls if name == 'tip_segment'], 'no tip shape ran'
    assert p.retracts and p.retracts[-1][0] == 'h0', 'no extruder reverse out of the gears'
    assert not rig['unit'].moves, 'ACE filament moved'
    p.set_sensor('h0', False)                               # the person pulled it out
    out = c.select_tool(0)
    assert out.ok, out
    assert rig['loaded'].get('h0').destination == ACE0


def test_an_unload_of_hand_filament_frees_it_and_says_to_pull_it_out(rig):
    c, p = rig['coord'], rig['printer']
    hand_loaded(rig)
    out = c.unload_head('h0')
    assert not out.ok and 'Pull it out of head h0' in out.reason and 'OPENACE_' not in out.reason
    assert p.retracts


def test_ace_filament_is_unloaded_first_when_a_hand_tool_is_wanted(rig):
    c, p = rig['coord'], rig['printer']
    rig['default'].assign(5, HAND, rig['topo'])
    assert c.select_tool(0).ok
    out = c.select_tool(5)
    assert not out.ok                                       # the hand-load flow: nothing is in it yet
    load = rig['loaded'].get('h0')
    assert load.verified_empty, load
    assert 'OPENACE_' not in out.reason


def test_a_second_press_before_it_is_pulled_out_moves_nothing_more(rig):
    c, p = rig['coord'], rig['printer']
    hand_loaded(rig)
    assert not c.select_tool(0).ok
    calls = len(p.calls)
    out = c.select_tool(0)
    assert not out.ok and 'Pull it out of head h0' in out.reason
    assert [x for x in p.calls[calls:] if x[0] in ('tip_segment', 'retract', 'extrude', 'set_temp')] == []


def test_an_unreadable_sensor_frees_nothing_and_says_to_check_it(rig):
    c, p = rig['coord'], rig['printer']
    hand_loaded(rig)
    p._sensors['h0'] = None
    out = c.select_tool(0)
    assert not out.ok and "filament sensor cannot be read" in out.reason
    assert not p.retracts and not [x for x in p.calls if x[0] == 'tip_segment']
