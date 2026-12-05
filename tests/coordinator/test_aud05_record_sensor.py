"""AUD-05 A12: a head record the head sensor contradicts never refuses a load or holds a Resume.

The sensor is trusted for presence. A head with one route takes the filament as that route's and
carries on; at a hub head (two or more slots) WHICH slot is unknown, so the change identifies it
(RB-28 P1) instead of refusing, and recovery only notes it. Nobody is asked what is in the head.
"""
from openace.model.loaded import Evidence, HeadLoad
from openace.model.topology import Destination
from tests.coordinator.test_p1_identify import A, B, sourceless
from tests.coordinator.test_p0_settle import single_ace_head  # noqa: F401  (fixture)


def test_a_hub_head_recorded_empty_that_reads_filament_is_identified_by_the_change(rig):
    c = rig['coord']
    sourceless(rig, {0: (0, 0), 1: (1, 1)}, occupant=0)
    rig['loaded'].set('h0', HeadLoad.empty(Evidence.TOOLHEAD_SENSOR))      # the record says empty
    out = c.select_tool(1)
    assert out.ok, out
    assert c.identify_status['occupant'] == str(A)
    load = rig['loaded'].get('h0')
    assert load.destination == B and load.verified


def test_a_hub_head_with_a_saved_empty_record_that_reads_filament_is_identified_too(rig):
    c = rig['coord']
    sourceless(rig, {0: (0, 0), 1: (1, 1)}, occupant=0)
    rig['loaded'].set('h0', HeadLoad.empty(Evidence.PERSISTED))
    out = c.select_tool(1)
    assert out.ok, out
    assert rig['loaded'].get('h0').destination == B


def test_recovery_notes_unidentified_filament_at_a_hub_head_without_holding_the_resume(rig):
    c = rig['coord']
    rig['loaded'].set('h0', HeadLoad.empty(Evidence.TOOLHEAD_SENSOR))
    rig['printer'].set_sensor('h0', True)
    for _press in range(2):                        # the second press finds the sourceless record
        report = c.recover('h0')
        assert report.ok, report.waiting
        load = rig['loaded'].get('h0')
        assert load.state == 'unknown' and load.destination is None
        assert any('next load or unload' in line for line in report.applied), report.applied


def test_a_single_route_head_recorded_empty_that_reads_filament_is_that_routes_on_select(single_ace_head):
    r = single_ace_head
    d = Destination('h1', 'ace0', 2)
    r['loaded'].set('h1', HeadLoad.empty(Evidence.TOOLHEAD_SENSOR))
    r['printer'].set_sensor('h1', True)
    moves = len(r['unit'].moves)
    out = r['coord'].select_tool(2)
    assert out.ok, out
    load = r['loaded'].get('h1')
    assert load.destination == d and load.verified, load
    assert r['unit'].moves[moves:] == [], 'nothing is fed into a head that already holds its filament'
