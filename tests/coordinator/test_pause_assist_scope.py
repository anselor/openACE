"""TEST-01 follow-ups at the coordinator: what a print pause switches off, across two real units."""
from openace.coordinator.assist_state import ASSIST_UNCERTAIN
from openace.interfaces.types import ASSIST_BUFFER, AssistCaps


def print_assist_on_second_unit(rig2):
    """h1 <- ace1:0 (T4) loaded during a print, with the print's own feed assist on (handed off by
    its load, so no operation owns it). A selection switches other heads' assist off, so the print
    runs one assisted head at a time; this one is on the SECOND unit."""
    c = rig2['coord']
    for unit in rig2['units'].values():
        unit.declare(assist=AssistCaps(kind=ASSIST_BUFFER, required_while_loading=True))
    c.config.print_active = lambda: True
    assert c.select_tool(4).ok
    owner = c.buffer_owners['h1']
    assert owner.unit == 'ace1' and owner.abort_scope is None and owner.borrowed_by is None
    return c, owner


def test_a_fault_on_the_first_unit_stops_the_second_units_print_assist_as_unowned(rig2):
    c, owner = print_assist_on_second_unit(rig2)
    ids = c.pause_assist_ids('ace0')
    assert ids == {owner.owner_id}, 'the second unit\'s print assist is unowned and must go off'
    c.stop_buffers('print paused: ace0 faulted', owner_ids=ids)
    assert 'h1' not in c.buffer_owners
    assert any(call[0] == 'assist_off' for call in rig2['units']['ace1'].calls)
    assert rig2['loaded'].get('h1').state == 'loaded'          # a confirmed off keeps the record


def test_an_uncertain_owner_is_left_out_and_keeps_its_first_reason(rig2):
    c, owner = print_assist_on_second_unit(rig2)
    c._buffer_fault(owner, 'connection lost')
    assert owner.state == ASSIST_UNCERTAIN
    assert c.pause_assist_ids() == set() and c.pause_assist_ids('ace1') == set()
    c.stop_buffers('print paused', uncertain=False)            # what an unscoped stop would do
    assert owner.reason == 'connection lost', 'the alert must keep the real cause'
