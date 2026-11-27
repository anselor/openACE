from openace.interfaces.types import ASSIST_BUFFER, AssistCaps
"""Persistent assist is device-regulated, never a fabricated length/disconnect bound."""
from types import SimpleNamespace
from dataclasses import replace
import pytest
from openace.interfaces.types import EventKind, OpResult, Event
from openace.model.loaded import HeadLoad, Evidence


@pytest.fixture
def buffer(rig):
    rig['unit'].declare(assist=AssistCaps(kind=ASSIST_BUFFER, required_while_loading=True))
    return rig


def load(r):
    result = r['coord'].select_tool(0)
    assert result.ok, result
    return result


def paired(r):
    c = r['coord']
    assert c.qualify('begin', unit='ace0', slot=0).ok
    assert c.qualify('advance', trial=1, mm=5).ok
    assert c.qualify('pair', trial=1, mm=5).ok


def test_ack_precedes_finish_and_owner_survives_time_and_selection(buffer):
    r = buffer
    original = r['printer'].finish_load
    def finish(*args):
        assert r['coord'].buffer_owners['h0']['state'] == 'enabled'
        return original(*args)
    r['printer'].finish_load = finish
    load(r)
    owner = dict(r['coord'].buffer_owners['h0'])
    r['clock'].advance(1000)
    assert dict(r['coord'].buffer_owners['h0']) == owner
    assert r['coord'].operation_manager.reservations.holder('unit:ace0') == owner['id']
    assert r['coord'].operation_manager.reservations.holder('printer:motion') is None
    starts = [x for x in r['unit'].calls if x[0] == 'assist_on']
    load(r)
    assert [x for x in r['unit'].calls if x[0] == 'assist_on'] == starts


@pytest.mark.parametrize('kind', ['reject', 'silent', 'exception'])
def test_no_finish_or_loaded_without_assist_ack(buffer, kind):
    r = buffer
    real = r['unit'].assist
    def assist(slot, on, op, **kwargs):
        if not on:
            return real(slot, on, op, **kwargs)
        if kind == 'exception':
            raise RuntimeError('after submission')
        return OpResult(kind != 'reject', op, 'NAK')
    r['unit'].assist = assist
    r['printer'].finish_load = lambda *a: pytest.fail('finish before ACK')
    if kind == 'exception':
        with pytest.raises(RuntimeError): r['coord'].select_tool(0)
    else:
        assert not r['coord'].select_tool(0).ok
    assert r['loaded'].get('h0').state == 'unknown'


def test_stop_before_select_away_and_restart_on_return(buffer):
    r = buffer
    r['coord'].config.print_active = lambda: True   # persistent assist is a printing behaviour
    load(r)
    original = r['printer'].select_head
    def select(head, op):
        assert not r['coord'].buffer_owners
        return original(head, op)
    r['printer'].select_head = select
    assert r['coord'].select_tool(2).ok
    assert r['coord'].select_tool(0).ok
    assert list(r['coord'].buffer_owners) == ['h0']
    assert len([x for x in r['unit'].calls if x[0] == 'assist_on']) == 3


def test_failed_stop_keeps_owner_and_refuses_motion_and_edits(buffer):
    r = buffer
    load(r)
    r['unit'].assist = lambda slot, on, op, **_kw: OpResult(False, op, 'stop rejected')
    r['printer'].select_head = lambda *a: pytest.fail('selected before stopped')
    assert not r['coord'].select_tool(2).ok
    assert r['coord'].buffer_owners['h0']['state'] == 'uncertain'
    assert r['coord'].stop_pending['ace0']
    assert 'ace0' in r['coord'].busy_resources()['units']


def test_forget_never_reconfirms_sensor_or_erases_unresolved_stop(buffer):
    r = buffer
    load(r)
    r['unit'].assist = lambda slot, on, op, **_kw: OpResult(False, op, 'offline')
    assert 'unconfirmed' in r['coord'].forget_head('h0')
    assert r['loaded'].get('h0').state == 'unknown'
    assert r['coord'].stop_pending['ace0']
    assert r['coord'].buffer_owners


def test_disconnect_keeps_a_historical_load_until_recovery_without_auto_restart(buffer):
    """Operator (2026-09-20): a lost link moves nothing -- the head keeps its destination as a
    historical (persisted) record for recovery to corroborate by the sensor; assist stays
    uncertain, nothing restarts on its own."""
    r = buffer
    load(r)
    r['unit'].disconnect()
    load_after = r['loaded'].get('h0')
    assert load_after.state == 'loaded' and load_after.evidence.value == 'persisted'
    assert load_after.destination.slot == 0
    assert r['coord'].buffer_owners['h0']['state'] == 'uncertain'
    starts = len([x for x in r['unit'].calls if x[0] == 'assist_on'])
    r['unit'].reconnect()
    r['coord'].recover()
    assert not r['coord'].buffer_owners
    assert not r['coord'].stop_pending['ace0']
    assert starts == len([x for x in r['unit'].calls if x[0] == 'assist_on'])


def test_assist_trial_needs_no_production_token_and_never_capture_cleanup(buffer):
    r = buffer
    paired(r)
    assert r['coord'].qualify('assist_begin', trial=1).ok
    r['clock'].advance(60)
    assert r['coord'].qualify('assist_pull', trial=1, mm=100).ok
    t = r['coord'].current_trial()
    assert t.assist_pull_mm == 100 and t.extruder_mm == 5
    assert r['coord'].qualify('assist_end', trial=1).ok
    assert not r['coord'].qualify('cleanup', trial=1, confirm=True).ok
    assert r['loaded'].get('h0').state == 'unknown'
    assert r['coord'].qualify('abort', trial=1).ok
    r['coord'].recover()
    assert r['coord'].current_trial() is None


def test_clear_unknown_present_uses_exact_retract_and_requires_assessment(buffer):
    r = buffer
    r['printer']._active = 'h0'
    r['printer'].set_sensor('h0', True)
    r['printer'].set_temp('h0', 210, 'heat')
    r['clock'].advance(5)
    r['loaded'].mark_unknown('h0')
    c = r['coord']
    assert not c.qualify('clear', unit='ace0', slot=0, mm=40).ok
    result = c.qualify('clear', unit='ace0', slot=0, mm=40, confirm=True)
    assert result.ok, result
    assert c.current_trial().state == 'cleaned'
    assert r['loaded'].get('h0').state == 'unknown'
    attempts = c.current_trial().attempted
    assert [(a['motor'], a['mm'], a['kind']) for a in attempts] == [('ext', 40, 'retract'), ('ace', 900, 'retract')]
    r['printer'].set_sensor('h0', False)
    assert c.qualify('resolve', trial=1, confirm=True, result='clear').ok
    assert r['loaded'].get('h0').evidence == Evidence.USER_CONFIRMED


@pytest.mark.parametrize('problem', ['cold', 'park', 'mount', 'barrier'])
def test_clear_bad_prerequisite_never_retracts(buffer, problem):
    r = buffer
    r['printer']._active = 'h0'
    r['printer'].set_sensor('h0', True)
    r['loaded'].mark_unknown('h0')
    if problem != 'cold':
        r['printer'].set_temp('h0', 210, 'heat'); r['clock'].advance(5)
    if problem == 'park': r['printer'].at_park_result = (False, 'not parked')
    if problem == 'mount': r['printer'].mounted_override['h0'] = False
    if problem == 'barrier': r['printer'].settle_motion = lambda: (False, 'moving')
    r['printer'].retract = lambda *a: pytest.fail('retracted with invalid prerequisite')
    assert not r['coord'].qualify('clear', unit='ace0', slot=0, mm=40, confirm=True).ok
    assert r['coord'].current_trial().state == 'stopped'


def test_a_disconnected_unit_or_empty_slot_refuses_before_any_printer_motion(buffer):
    """Operator 2026-09-22: no qualification tokens; the live facts decide. A disconnected unit, an
    empty slot and a unit without buffer assist all refuse before the printer moves."""
    r = buffer
    r['unit'].disconnect()
    assert 'not connected' in r['coord'].select_tool(0).reason
    assert r['printer'].calls == []
    r['unit'].reconnect()
    r['unit'].remove(0)
    assert 'no filament' in r['coord'].select_tool(0).reason
    assert r['printer'].calls == []
    r['unit'].declare(assist=AssistCaps(required_while_loading=True))
def test_assist_pull_rejection_drops_account_but_failure_holds_motion(buffer):
    r = buffer; c = r['coord']
    paired(r)
    assert c.qualify('assist_begin', trial=1).ok
    r['printer'].assist_pull = lambda h, mm, op: OpResult(False, op, 'unregistered')
    assert not c.qualify('assist_pull', trial=1, mm=100).ok
    assert c.current_trial().assist_pull_mm == 0
    assert not c.operation_manager.motion_hold_reasons()


def test_assist_pull_timeout_holds_printer_and_counts_attempt(buffer):
    r = buffer; c = r['coord']
    paired(r)
    assert c.qualify('assist_begin', trial=1).ok
    r['printer'].assist_pull = lambda h, mm, op: OpResult(True, op)
    assert not c.qualify('assist_pull', trial=1, mm=100).ok
    assert c.current_trial().assist_pull_mm == 100
    assert c.operation_manager.motion_hold_reasons() and c.operation_manager.reservations.holder('printer:motion')
    assert not c.buffer_owners


def test_fault_during_finish_never_records_a_loaded_head(buffer):
    r = buffer; c = r['coord']
    original = r['printer'].finish_load
    def finish(*args):
        r['clock'].schedule(r['clock'].now() + .1, r['unit'].disconnect)
        return original(*args)
    r['printer'].finish_load = finish
    assert not c.select_tool(0).ok
    assert r['loaded'].get('h0').state == 'unknown'
    assert c.stop_pending['ace0']


def test_stale_start_fault_does_not_demote_a_new_owner(buffer):
    r = buffer; c = r['coord']
    load(r)
    owner = c.buffer_owners['h0']
    c._on_buffer_event(Event(EventKind.MOTION_FAULT, 'ace0', owner['session'] - 1, 1000,
                            owner['id'] + ':start', {'reason': 'old'}))
    assert owner['state'] == 'enabled'
    assert r['loaded'].get('h0').state == 'loaded'


def test_clear_rejects_wrong_state_and_unavailable_presence_without_motion(buffer):
    r = buffer; c = r['coord']
    r['printer'].set_sensor('h0', True)
    assert not c.qualify('clear', unit='ace0', slot=0, mm=40, confirm=True).ok
    r['loaded'].mark_unknown('h0')
    r['printer'].set_sensor('h0', None)
    assert not c.qualify('clear', unit='ace0', slot=0, mm=40, confirm=True).ok
    assert not r['unit'].calls and not r['printer'].retracts


def test_clear_extruder_failure_holds_trial_and_printer_until_recovery(buffer):
    r = buffer; c = r['coord']
    r['printer']._active = 'h0'
    r['printer'].set_sensor('h0', True)
    r['printer'].set_temp('h0', 210, 'heat'); r['clock'].advance(5)
    r['loaded'].mark_unknown('h0')
    r['printer'].retract = lambda h, mm, op: OpResult(True, op)
    assert not c.qualify('clear', unit='ace0', slot=0, mm=40, confirm=True).ok
    assert c.current_trial().state == 'stopped'
    assert c.operation_manager.motion_hold_reasons() and c.operation_manager.reservations.holder('printer:motion')
    assert c.current_trial().attempted[0]['outcome'] == 'uncertain'
    assert not any(call[0] == 'retract' for call in r['unit'].calls)


def test_forget_success_does_not_erase_an_unrelated_motion_obligation(buffer):
    r = buffer; c = r['coord']
    r['loaded'].mark_unknown('h0')
    c.operation_manager.hold_motion('old', '', 'printer barrier failed')
    c.operation_manager.reservations.acquire(['printer:motion'], 'old')
    assert c.forget_head('h0') == ''
    assert c.operation_manager.motion_hold_reasons()['old'] and c.operation_manager.reservations.holder('printer:motion') == 'old'


def test_recovery_finishes_owner_after_first_assist_off_rejected(buffer):
    r = buffer; c = r['coord']; load(r)
    c._buffer_fault(c.buffer_owners['h0'], 'test fault')
    original = r['unit'].assist
    first = [True]
    def assist(slot, on, op, **kwargs):
        if not on and first[0]:
            first[0] = False
            return OpResult(False, op, 'one stop rejected')
        return original(slot, on, op, **kwargs)
    r['unit'].assist = assist
    c.recover()
    assert not c.buffer_owners and not c.stop_pending['ace0']
    assert c.operation_manager.reservations.holder('unit:ace0') is None


def test_assist_fault_does_not_leave_an_abort_flag_after_terminal_failure(buffer):
    r = buffer; c = r['coord']
    original = r['printer'].finish_load
    def finish(*args):
        r['clock'].schedule(r['clock'].now() + .1, r['unit'].disconnect)
        return original(*args)
    r['printer'].finish_load = finish
    assert not c.select_tool(0).ok
    assert not c.has_aborting_operations() and not c.operation_manager.abort_reason()
    r['unit'].reconnect()
    c.recover()
    assert not c.buffer_owners


def test_shutdown_invalidates_unsent_assist_start_by_its_owner_parent(buffer):
    r = buffer; c = r['coord']; load(r)
    owner = c.buffer_owners['h0']
    cancelled = []
    r['unit'].cancel_pending = cancelled.append
    c.stop_buffers('shutdown', uncertain=True)
    assert cancelled == [owner['id']]
    assert owner['state'] == 'uncertain' and c.stop_pending['ace0']
    assert c.operation_manager.reservations.holder('unit:ace0') == owner['id']



def test_assist_is_switched_off_after_a_load_outside_a_print(buffer):
    """Live incident 2026-09-19: ACE 2 feed assist fed without bound after a swap while nothing pulled
    the filament. Outside an active print the persistent owner is stopped right after the load."""
    r = buffer
    r['coord'].config.print_active = lambda: False
    load(r)
    assert not r['coord'].buffer_owners
    assert any(x[0] == 'assist_off' for x in r['unit'].calls)
    assert r['loaded'].get('h0').state == 'loaded'


def test_print_end_keeps_the_loaded_record_when_assist_off_confirms(buffer):
    """Live 2026-09-20: a completed print marked its loaded head unknown at job clear although the
    assist stop confirmed; the filament had not moved. Only an unconfirmed stop makes it uncertain."""
    r = buffer; c = r['coord']; load(r)
    assert c.loaded.get('h0').verified
    c.stop_buffers('print ended (complete)')
    assert not c.buffer_owners
    load_after = c.loaded.get('h0')
    assert load_after.state == 'loaded' and load_after.verified


def test_print_end_marks_unknown_only_when_assist_off_is_unconfirmed(buffer):
    from openace.interfaces.types import OpResult
    r = buffer; c = r['coord']; load(r)
    c.config.stop_confirm_s = 0.2
    r['unit'].assist = lambda slot, on, op, **_kw: OpResult(True, op)     # acknowledged, never confirmed
    c.stop_buffers('print ended (complete)')
    assert c.loaded.get('h0').state == 'unknown'


def test_run_with_assist_validates_the_owner_and_settles_motion(buffer):
    """Codex (2026-09-20): an existing UNCERTAIN owner must not authorise a purge; a settle failure
    leaves the head uncertain."""
    from openace.model.topology import Destination
    r = buffer; c = r['coord']; load(r)
    d = Destination('h0', 'ace0', 0)
    c.buffer_owners['h0']['state'] = 'uncertain'
    assert 'run OPENACE_RECOVER' in c.run_with_assist(d, lambda: None)
    c.buffer_owners['h0']['state'] = 'enabled'
    ran = []
    assert c.run_with_assist(d, lambda: ran.append(True)) == ''
    assert ran == [True] and c.loaded.get('h0').state == 'loaded'
    r['printer'].settle_motion = lambda: (False, 'barrier timed out')
    why = c.run_with_assist(d, lambda: None)
    assert 'did not settle' in why and c.loaded.get('h0').state == 'unknown'


def test_run_with_assist_stops_the_assist_it_started_even_when_the_barrier_fails(buffer):
    """Codex (2026-09-20): a failed barrier must not leave the assist it started running, and the
    printer stays reserved until recovery re-runs the barrier."""
    from openace.model.topology import Destination
    r = buffer; c = r['coord']; load(r)
    d = Destination('h0', 'ace0', 0)
    assert c._stop_buffer('h0') and not c.buffer_owners        # start from assist off
    r['printer'].settle_result = (False, 'barrier timed out')
    why = c.run_with_assist(d, lambda: None)
    assert 'did not settle' in why
    assert not c.buffer_owners and r['unit'].snapshot().slots[0].motion != 'assisting'
    held = c.operation_manager.reservations.holder('printer:motion')
    assert held and held.startswith('purge')
    r['printer'].settle_result = (True, '')
    r['printer'].verify_motion_stopped = lambda: (True, '')
    report = c.recover('h0')                              # the head itself is unknown: a question, not a halt
    assert any('released reservations of purge' in line for line in report.applied)
    assert c.operation_manager.reservations.holder('printer:motion') is None


def test_run_with_assist_holds_the_printer_motion_reservation(buffer):
    from openace.model.topology import Destination
    r = buffer; c = r['coord']; load(r)
    d = Destination('h0', 'ace0', 0)
    assert c.operation_manager.reservations.acquire(['printer:motion'], 'someone-else')
    assert 'resources busy' in c.run_with_assist(d, lambda: None)
    c.operation_manager.reservations.release('someone-else')
    seen = []
    assert c.run_with_assist(d, lambda: seen.append(c.operation_manager.reservations.holder('printer:motion'))) == ''
    assert seen and seen[0].startswith('purge')
    assert c.operation_manager.reservations.holder('printer:motion') is None


def test_run_with_assist_rejects_a_rollback_or_stale_session_owner(buffer):
    from openace.model.topology import Destination
    r = buffer; c = r['coord']; load(r)
    d = Destination('h0', 'ace0', 0)
    c.buffer_owners['h0']['direction'] = 'rollback'
    assert 'rollback' in c.run_with_assist(d, lambda: None)
    c.buffer_owners['h0']['direction'] = 'feed'
    c.buffer_owners['h0']['session'] -= 1
    assert 'run OPENACE_RECOVER' in c.run_with_assist(d, lambda: None)


def test_unknown_slot_presence_refuses_the_assist_preflight(buffer):
    """Codex (2026-09-22): unknown is not present. A slot the unit has not described (or reports with an
    unreadable word) refuses before the printer moves, naming the unknown."""
    from dataclasses import replace
    r = buffer
    snap = r['unit'].snapshot()
    slots = list(snap.slots); slots[0] = replace(slots[0], present=None)
    r['unit'].snapshot = lambda s=replace(snap, slots=slots): s
    out = r['coord'].select_tool(0)
    assert 'not available' in out.reason and 'positive presence' in out.reason and r['printer'].calls == []
