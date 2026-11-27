"""A manual destination must be usable before a print's start macro runs."""
from dataclasses import replace

import pytest

from openace.model.loaded import Evidence, HeadLoad
from openace.model.topology import Destination

D = Destination('h2')

def assert_no_motion(rig, before):
    assert rig['printer'].calls == before[0]
    assert rig['unit'].moves == before[1]

@pytest.mark.parametrize('present', [False, None])
def test_manual_submission_refuses_clear_or_unreadable_inlet_without_motion(rig, present):
    rig['printer'].set_sensor('h2', present)
    before = (list(rig['printer'].calls), list(rig['unit'].moves))
    problems = rig['coord'].preflight_destination(D, 250)
    assert problems and any('h2' in p and ('sensor' in p or 'inlet' in p) for p in problems)
    assert_no_motion(rig, before)

def test_manual_submission_refuses_missing_configured_sensor_object(rig):
    printer = rig['printer']
    printer._caps.heads['h2'] = replace(printer._caps.heads['h2'], toolhead_sensor=False)
    problems = rig['coord'].preflight_destination(D, 250)
    assert any('sensor' in p and ('usable' in p or 'missing' in p) for p in problems)

def test_manual_submission_requires_material_even_with_present_filament(rig):
    rig['identities'].pop('h2')
    problems = rig['coord'].preflight_destination(D, 0)
    assert any('material' in p and ('not set' in p or 'identity' in p) for p in problems)

def test_manual_submission_checks_only_the_actions_it_will_execute(rig):
    seen = []
    def preflight(actions):
        seen.append(actions)
        return ['change_tool macro is missing']
    rig['printer'].preflight = preflight
    problems = rig['coord'].preflight_destination(D, 250)
    assert 'change_tool macro is missing' in problems
    assert seen == [('change_tool',)]

def test_sensorless_manual_submission_needs_this_sessions_confirmed_source(rig):
    rig['topo'].heads['h2'] = replace(rig['topo'].heads['h2'], toolhead_sensor=None)
    printer = rig['printer']
    printer._caps.heads['h2'] = replace(printer._caps.heads['h2'], toolhead_sensor=False)
    ident = rig['identities']['h2']
    rig['loaded'].set('h2', HeadLoad.loaded(D, ident, Evidence.PERSISTED))
    problems = rig['coord'].preflight_destination(D, 250)
    assert any('CONFIRM' in p or 'this session' in p for p in problems)
    rig['loaded'].set('h2', HeadLoad.loaded(D, ident, Evidence.USER_CONFIRMED))
    assert rig['coord'].preflight_destination(D, 250) == []

def test_valid_manual_preflight_does_not_turn_presence_into_a_loaded_record(rig):
    before = rig['loaded'].get('h2')
    assert rig['coord'].preflight_destination(D, 250) == []
    assert rig['loaded'].get('h2') == before

def test_material_requirement_at_submission_does_not_block_standalone_manual_selection(rig):
    rig['identities'].pop('h2')
    assert rig['coord'].select_tool(4).ok


def test_manual_selection_discovered_midprint_requires_material_before_motion(rig):
    rig['coord'].config.job_active = lambda: True
    rig['identities'].pop('h2')
    before = (list(rig['printer'].calls), list(rig['unit'].moves))
    result = rig['coord'].select_tool(4)
    assert not result.ok and 'material' in result.reason
    assert_no_motion(rig, before)
    # A paused operator may load by hand without an identity, but selecting a
    # tool for the still-active job must wait until the material is declared.
    from openace.model.loaded import FilamentIdentity
    rig['identities']['h2'] = FilamentIdentity('PLA', '', 215, 55)
    assert rig['coord'].select_tool(4).ok
