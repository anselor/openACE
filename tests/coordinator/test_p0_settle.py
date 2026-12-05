"""RB-28 T-P0: heads settle by their sensor, with no question.

A single-route head (one ACE slot, or hand-fed only) whose sensor reads filament and that has no source
on record is loaded from that route; its identity is the route's, reported as assumed. A clear sensor
records it empty. A head with two or more routes and sourceless filament is NOT settled here: it waits
for the next load or unload (P1), and no message asks what is in it.
"""
from dataclasses import replace

import pytest

from openace.model.loaded import Evidence, HeadLoad
from openace.model.topology import Destination


@pytest.fixture
def single_ace_head(rig):
    """h1 keeps only its ace0:2 route (T2); T3 is removed so h1 is a single-route ACE head."""
    rig['default'].unassign(3, rig['topo'])
    return rig


def no_question(report):
    text = " ".join(report.waiting + report.applied)
    assert "CONFIRM" not in text and "FORGET" not in text and "EMPTY=1" not in text, text


def test_a_single_route_ace_head_with_sourceless_filament_is_loaded_from_that_route(single_ace_head):
    r = single_ace_head
    assert [d for d in r['topo'].destinations() if d.head == 'h1'] == [Destination('h1', 'ace0', 2)]
    r['loaded'].set('h1', HeadLoad.unknown())
    r['printer'].set_sensor('h1', True)
    report = r['coord'].recover('h1')
    load = r['loaded'].get('h1')
    assert load.state == 'loaded' and load.destination == Destination('h1', 'ace0', 2), (load, report)
    assert any('assumed' in line for line in report.applied), report.applied
    no_question(report)


def test_a_single_route_hand_head_is_loaded_with_its_hand_identity_reported_as_assumed(rig):
    r = rig
    r['loaded'].set('h2', HeadLoad.unknown())
    r['printer'].set_sensor('h2', True)
    report = r['coord'].recover('h2')
    load = r['loaded'].get('h2')
    assert load.state == 'loaded' and load.destination == Destination('h2')
    assert load.identity == r['identities']['h2']
    assert any('assumed' in line for line in report.applied), report.applied


def test_a_single_route_head_reading_clear_is_empty(single_ace_head):
    r = single_ace_head
    r['loaded'].set('h1', HeadLoad.unknown())
    r['printer'].set_sensor('h1', False)
    r['coord'].recover('h1')
    assert r['loaded'].get('h1').verified_empty


def test_filament_at_a_verified_empty_single_route_head_is_that_routes(single_ace_head):
    r = single_ace_head
    r['loaded'].set('h1', HeadLoad.empty(Evidence.TOOLHEAD_SENSOR))
    r['printer'].set_sensor('h1', True)
    report = r['coord'].recover('h1')
    assert r['loaded'].get('h1').destination == Destination('h1', 'ace0', 2), report
    no_question(report)


def test_sourceless_filament_at_a_two_route_head_waits_for_the_next_change_without_a_question(rig):
    r = rig
    r['loaded'].set('h0', HeadLoad.empty(Evidence.TOOLHEAD_SENSOR))
    r['printer'].set_sensor('h0', True)
    report = r['coord'].recover('h0')
    load = r['loaded'].get('h0')
    assert load.state == 'unknown' and load.destination is None
    assert not r['loaded'].is_held_unknown('h0')
    no_question(report)
    assert report.ok, report.waiting                    # AUD-05 A12: noted, never a hold
    assert 'next load or unload' in " ".join(report.applied), report.applied
