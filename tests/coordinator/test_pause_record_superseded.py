"""An earlier pause record never refuses a selection or an unload; physical guards still do."""
from openace.model.topology import Destination


def loaded(rig):
    c = rig['coord']
    assert c.select_tool(0).ok
    return c


def test_a_selection_supersedes_the_record_of_an_earlier_failure(rig):
    c = loaded(rig)
    c.record_pause(1, Destination('h0', 'ace0', 1), 'feed', 'the earlier failure')
    assert c.paused and c.paused['tool'] == 1
    out = c.select_tool(0)                      # the filament already in the head: nothing to refuse
    assert out.ok, out
    assert c.paused is None


def test_an_unload_supersedes_the_record_of_an_earlier_failure(rig):
    c = loaded(rig)
    c.record_pause(1, Destination('h0', 'ace0', 1), 'feed', 'the earlier failure')
    out = c.unload_head('h0')
    assert out.stage != 'paused' and 'paused after a failed' not in (out.reason or ''), out
    assert c.paused is None or c.paused['reason'] != 'the earlier failure'


def test_an_unresolved_stop_still_refuses_after_the_record_is_superseded(rig):
    """A superseded record is no way around an unconfirmed stop. Since the plain-words sweep (owner:
    the next press does the next sensible thing) the press first confirms the stop as recovery would;
    one it cannot confirm (the unit is gone) still refuses before anything moves."""
    c = loaded(rig)
    c.record_pause(1, Destination('h0', 'ace0', 1), 'feed', 'the earlier failure')
    c._mark_stop_pending('ace0', slot=0)
    rig['unit'].disconnect()
    moved = len(rig['unit'].moves)
    out = c.select_tool(1)
    assert not out.ok and 'unresolved stop' in out.reason and 'OPENACE' not in out.reason, out
    out = c.unload_head('h0')
    assert not out.ok and 'unresolved stop' in out.reason, out
    assert not any(x[0] in ('feed', 'retract') for x in rig['unit'].moves[moved:])


def test_the_next_press_confirms_a_pending_stop_before_anything_moves(rig):
    c = loaded(rig)
    c._mark_stop_pending('ace0', slot=0)
    calls = len(rig['unit'].calls)
    out = c.select_tool(1)
    assert out.ok, out
    after = rig['unit'].calls[calls:]
    first_motion = next(i for i, x in enumerate(after) if x[0] in ('feed', 'retract'))
    assert any(x[0] == 'stop' for x in after[:first_motion]), after[:first_motion]
