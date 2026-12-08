"""Track 1 stage 4: I4 (a finished operation does no more work, U7) and I5 (unreadable is not
permissive), spec 01-track1.md.

I4: an abort that runs inside an event callback (SLOT_REMOVED -> `abort()`) finishes the operation and
clears its own abort flag, so `_aborting(op)` is false again when the workflow loop looks. The loop must
see that its operation is closed and issue nothing more: the assertions are on the simulator's command
trace. The spool is pulled and pushed straight back during a print, so neither the slot flag nor the
retained identity stops the loop by accident.

I5: an unreadable slot flag mid-reverse stops the reverse; one bounded re-read decides."""
from dataclasses import replace

from openace.coordinator.typed_failure import OutcomeClass
from openace.interfaces.types import EventKind
from tests.coordinator.test_adaptive_select import setup as adaptive_setup
from tests.coordinator.test_next_unload import loaded

MOTION = ('retract', 'feed', 'assist_on', 'rollback_assist_on')


def reseat_spool(rig, slot=0):
    """The operator pulls the spool and pushes it straight back: SLOT_REMOVED reaches the coordinator,
    whose handler aborts the operation synchronously (recovery.py on_unit_event)."""
    u = rig['unit']
    ident = u._present[slot]
    u.remove(slot)
    u.insert(slot, ident)


def during_print(c):
    c.config.job_active = lambda: True       # identities survive a mid-print reseat (operator rule)


def abort_in_barrier_after(rig, when):
    """Land the callback abort inside the printer motion barrier of the next workflow guard once
    `when(unit_calls)` holds -- the barrier pumps the reactor, so that is where a real callback runs.
    Returns the record of where the unit's command trace stood when the abort fired."""
    p, u = rig['printer'], rig['unit']
    real = p.settle_motion
    fired = {}

    def settle():
        result = real()
        if not fired and when(u.calls):
            fired['index'] = len(u.calls)
            fired['printer_retracts'] = len(p.retracts)
            reseat_spool(rig)
        return result
    p.settle_motion = settle
    return fired


def after_abort(u, fired):
    """Unit commands issued after the callback abort, other than the abort's own confirmed stops."""
    return [call for call in u.calls[fired['index']:] if not call[-1].endswith(':abort_stop')]


def test_callback_abort_during_clearance_retract_issues_nothing_further(rig):
    """U7: hub clearance in three commands; the abort lands between the first and the second."""
    c, u = loaded(rig), rig['unit']
    during_print(c)
    u.declare(max_feed_mm=50)
    c.config.path_clear_mm['ace0:0'] = 125
    u.calls.clear()
    fired = abort_in_barrier_after(
        rig, lambda calls: any(op.endswith(':path:0:0:stop') for _k, _s, op in calls))
    out = c.select_tool(1)
    assert fired, 'the abort never fired'
    assert not out.ok, out
    assert after_abort(u, fired) == [], u.calls[fired['index']:]
    assert [op for kind, _s, op in u.calls if kind == 'retract' and ':path:' in op] == ['select-2:path:0:0']
    assert len(rig['printer'].retracts) == fired['printer_retracts']
    assert OutcomeClass.OPERATOR_ABORT in c.unload_status['failure_classes']


def test_callback_abort_during_paired_reverse_issues_nothing_further(rig):
    """U7 in the paired (pairs mode) reverse: the abort lands after the second pair's ACE half."""
    c, u, p = loaded(rig), rig['unit'], rig['printer']
    during_print(c)
    c.config.path_clear_mm['ace0:0'] = 125
    real = p.set_sensor
    p.set_sensor = lambda head, value: real(head, True if head == 'h0' else value)   # several pairs
    u.calls.clear()
    fired = abort_in_barrier_after(
        rig, lambda calls: any(op.endswith(':reverse:1:ace:stop') for _k, _s, op in calls))
    out = c.select_tool(1)
    assert fired, 'the abort never fired'
    assert not out.ok, out
    assert after_abort(u, fired) == [], u.calls[fired['index']:]
    assert len(p.retracts) == fired['printer_retracts']          # no further extruder half either
    assert OutcomeClass.OPERATOR_ABORT in c.unload_status['failure_classes']


def test_callback_abort_in_the_adaptive_loop_issues_nothing_further(rig):
    """U7 in `_adaptive_arrive`: the abort runs while the probe waits; the flow must not go on to
    back off, re-probe or roll the occupant back (before the fix: ten more retracts)."""
    c, u, p, calls, probes = adaptive_setup(rig)
    probes[:] = [(True, 10)]
    assert c.select_tool(0).ok
    del c._adaptive_backoff                                      # the real, unit-commanding backoff
    during_print(c)
    # RB-34: a fixed 900 mm reading is torn on the unload's small paired reverses (past 2 x requested + 50),
    # which now credits nothing there; the simulator's own travel is a plausible reading for every move.
    u.observed_reverse = None
    fired = {}

    def probe(d, op, serial, time_s, frozen, **kw):
        calls.append(('probe', d.slot))
        if not fired:
            fired['index'] = len(u.calls)
            reseat_spool(rig, d.slot)
        return {'reason': '', 'arrived': False, 'travel_mm': 0, 'contact': True}
    c._adaptive_probe = probe
    u.calls.clear()
    calls.clear()
    out = c.select_tool(1)
    assert fired, 'the abort never fired'
    assert not out.ok, out
    assert after_abort(u, fired) == [], u.calls[fired['index']:]
    assert calls == [('probe', 1)]                               # no backoff, re-probe or rollback
    assert OutcomeClass.OPERATOR_ABORT in c.adaptive_status['failure_classes']


def unreadable_slot(rig, start_when, lasting_s=None):
    """Slot 0's flag reads None (unknown) from the moment `start_when(unit_calls)` first holds, for
    `lasting_s` seconds of reactor time (None: until the end of the test)."""
    u, clock = rig['unit'], rig['clock']
    real = u.snapshot
    window = {}

    def snapshot():
        snap = real()
        if 'start' not in window and start_when(u.calls):
            window['start'] = clock.now()
        start = window.get('start')
        if start is None or (lasting_s is not None and clock.now() >= start + lasting_s):
            return snap
        slots = list(snap.slots)
        slots[0] = replace(slots[0], present=None)
        return replace(snap, slots=slots)
    u.snapshot = snapshot
    return window


def test_unreadable_slot_mid_reverse_stops_after_one_bounded_reread(rig):
    """I5: `present is None` used to read as "not empty" and the reverse went on. Now: stop, one
    re-read after a settle of at most 1 s, still unreadable -> SENSOR_UNREADABLE, no further motion."""
    c, u, p = loaded(rig), rig['unit'], rig['printer']
    c.config.path_clear_mm['ace0:0'] = 125
    u.calls.clear()
    window = unreadable_slot(rig, lambda calls: any(op.endswith(':reverse:0:ace') for _k, _s, op in calls))
    out = c.select_tool(1)
    assert not out.ok, out
    assert 'start' in window
    motion = [op for kind, _s, op in u.calls if kind in MOTION]
    assert motion == ['select-2:reverse:0:ace'], u.calls          # no hub clearance, no feed
    assert len(p.retracts) == 1                                    # only the first pair's extruder half
    assert c.unload_status['failure_classes'] == [OutcomeClass.SENSOR_UNREADABLE]
    reread = c.unload_status['slot_reread']
    assert reread['result'] == 'unreadable' and 0 < reread['settle_s'] <= 1.0


def test_slot_that_reads_again_after_the_reread_continues_normally(rig):
    """I5: a transient unknown that the bounded re-read resolves to present is normal handling."""
    c, u = loaded(rig), rig['unit']
    c.config.path_clear_mm['ace0:0'] = 125
    unreadable_slot(rig, lambda calls: any(op.endswith(':reverse:0:ace') for _k, _s, op in calls),
                    lasting_s=0.3)
    out = c.select_tool(1)
    assert out.ok, out
    assert [x[2] for x in u.moves if x[0] == 'retract'] == [5, 125]
    assert c.unload_status['slot_reread']['result'] == 'present'
    assert rig['loaded'].get('h0').destination.slot == 1


def test_inlet_unreadable_during_edge_feed_stops_without_another_feed(rig):
    """I5 on the load side: a configured inlet that reads None after a chunk is never "clear"."""
    c, u, p = rig['coord'], rig['unit'], rig['printer']
    u.filament_reaches_head_at_mm[0] = 10_000                      # needs several chunks
    real = p.read_presence
    p.read_presence = lambda head: (None if head == 'h0' and any(k == 'feed' for k, _s, _o in u.calls)
                                    else real(head))
    out = c.select_tool(0)
    assert not out.ok, out
    feeds = [op for kind, _s, op in u.calls if kind == 'feed']
    assert len(feeds) == 1, u.calls
    first = u.calls.index(('feed', 0, feeds[0]))
    assert [kind for kind, _s, _op in u.calls[first + 1:] if kind in MOTION] == []
    assert c.edge_feed_status['reason'] == 'inlet reading unavailable after edge feed'


def test_scope_closed_follows_the_terminal_decision_not_the_abort_flag():
    """The query the loops use: open while live, closed after any terminal decision, for every sub-id,
    and a later `ensure()` of the same id (a stop obligation, a submission) does not reopen it."""
    from openace.coordinator.operations import Abort, HoldForOperator, OperationManager
    m = OperationManager()
    op = m.open('select-1', 'h0', 'select')
    assert not m.scope_closed('select-1') and not m.scope_closed('select-1:path:0:0')
    op.finish(Abort('slot removed'))
    assert m.scope_closed('select-1') and m.scope_closed('select-1:adaptive:3:backoff')
    m.ensure('select-1')                                    # a zombie record: still finished
    assert m.scope_closed('select-1:edge:0')
    held = m.open('select-2', 'h0', 'select')
    held.finish(HoldForOperator('stop unconfirmed', ('ace0',)))
    assert m.scope_closed('select-2')                       # held for recovery: no workflow motion
    assert m.scope_closed('never-opened')
    m.open('select-10', 'h0', 'select')                     # finished select-1 is not its prefix
    assert not m.scope_closed('select-10') and not m.scope_closed('select-10:capture:0:ace')


def test_transient_unreadable_inlet_after_a_chunk_stop_gets_one_reread_then_continues(rig):
    """I5 (review F8): after the chunk's confirmed stop, an unreadable inlet gets ONE bounded re-read;
    a reading that recovers lets the load continue, and nothing moved while it was None."""
    c, u, p, clock = rig['coord'], rig['unit'], rig['printer'], rig['clock']
    u.filament_reaches_head_at_mm[0] = 10_000                      # needs several chunks
    real = p.read_presence
    state = {}

    def read(head):
        edge = [o for k, _s, o in u.calls if k == 'feed' and ':edge:' in o]
        if head == 'h0' and len(edge) >= 2 and not u.snapshot().slots[0].moving:
            p.set_sensor('h0', True)                                 # arrives during the second chunk
        if head == 'h0' and edge:
            if 'start' not in state:
                state['start'] = clock.now()
                state['calls'] = len(u.calls)
            if clock.now() < state['start'] + .2:
                state['none_reads'] = state.get('none_reads', 0) + 1
                return None
        return real(head)
    p.read_presence = read
    out = c.select_tool(0)
    assert out.ok, out
    assert state.get('none_reads') == 1, state                    # exactly one unreadable reading
    # no motion command was issued between the first feed's stop and the re-read
    after = [kind for kind, _s, _o in u.calls[state['calls']:] if kind in MOTION]
    assert after and after[0] == 'feed'
    feeds = [op for kind, _s, op in u.calls if kind == 'feed' and ':edge:' in op]
    assert len(feeds) >= 2, u.calls
