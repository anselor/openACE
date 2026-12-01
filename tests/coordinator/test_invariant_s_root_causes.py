"""RB-28 T-R: every root cause that used to drop a head's source keeps it (Invariant S).

R-a..R-f (assist faults and unconfirmed stops, a purge whose motion did not settle, a failed hand
prime, a buffer reservation that failed before anything moved, a maintenance move), R-h (unit
replaced) and an unexpected motion on a unit: the head record keeps the destination it had, as
IN_TRANSIT when that filament may have moved or PERSISTED history when nothing moved.
"""
import pytest

from openace.interfaces.types import ASSIST_BUFFER, AssistCaps, OpResult
from openace.model.loaded import Evidence, HeadLoad
from openace.model.topology import Destination

D0 = Destination('h0', 'ace0', 0)


@pytest.fixture
def buffer(rig):
    rig['unit'].declare(assist=AssistCaps(kind=ASSIST_BUFFER, required_while_loading=True))
    return rig


def loaded(r):
    assert r['coord'].select_tool(0).ok
    load = r['loaded'].get('h0')
    assert load.verified and load.destination == D0
    return load


def maintenance_ready(r, slot):
    from tests.coordinator.rig_helpers import observed_unit
    observed_unit(r['unit'], r['clock'])
    r['unit'].observed_reverse = [{'decoder_mm': -10, 'motor_length_mm': 10, 'motor_steps': 123}]
    r['coord'].stop_buffers('idle')                      # a maintenance move needs the slot idle


def assert_kept(r, moved, identity=None):
    load = r['loaded'].get('h0')
    assert load.destination == D0, load
    assert load.evidence == (Evidence.IN_TRANSIT if moved else Evidence.PERSISTED), load
    if identity is not None:
        assert load.identity == identity


def test_ra_an_assist_fault_keeps_the_source(buffer):
    r = buffer; before = loaded(r)
    c = r['coord']
    c._buffer_fault(c.buffer_owners['h0'], 'assist fault: motor stalled')
    assert_kept(r, moved=False, identity=before.identity)


def test_rb_an_unconfirmed_assist_stop_keeps_the_source(buffer):
    r = buffer; before = loaded(r)
    c = r['coord']
    c.config.stop_confirm_s = 0.2
    r['unit'].assist = lambda slot, on, op, **_kw: OpResult(True, op)     # acknowledged, never confirmed
    c.stop_buffers('print ended (complete)')
    assert_kept(r, moved=False, identity=before.identity)


def test_rb_an_uncertain_stop_at_shutdown_keeps_the_source(buffer):
    r = buffer; loaded(r)
    r['coord'].stop_buffers('shutdown', uncertain=True)
    assert_kept(r, moved=False)


def test_rc_a_purge_whose_motion_did_not_settle_keeps_the_source(buffer):
    r = buffer; loaded(r)
    c = r['coord']
    r['printer'].settle_motion = lambda: (False, 'barrier timed out')
    assert 'did not settle' in c.run_with_assist(D0, lambda: None)
    assert_kept(r, moved=False)


def test_re_a_failed_buffer_reservation_writes_nothing(buffer, monkeypatch):
    r = buffer; before = loaded(r)
    c = r['coord']
    monkeypatch.setattr(c, '_prepare_buffer_selection', lambda *a, **k: 'resources busy')
    out = c.select_tool(1)
    assert not out.ok and out.stage == 'reserve'
    assert r['loaded'].get('h0') == before


def test_rb_an_assist_cut_short_during_a_load_leaves_that_source_in_transit(buffer):
    r = buffer
    c = r['coord']
    d = Destination('h0', 'ace0', 1)
    r['loaded'].set('h0', HeadLoad.empty(Evidence.TOOLHEAD_SENSOR))
    c._assist_uncertain('h0', d)
    load = r['loaded'].get('h0')
    assert load.destination == d and load.evidence == Evidence.IN_TRANSIT


def test_rf_a_maintenance_move_of_the_loaded_slot_keeps_it_in_transit(buffer):
    r = buffer; before = loaded(r)
    c = r['coord']
    maintenance_ready(r, 0)
    out = c.ace_retract('ace0', 0, 10, confirm=True)
    assert out['ok'], out
    assert_kept(r, moved=True, identity=before.identity)


def test_rf_a_maintenance_move_of_another_slot_parks_it_and_keeps_the_occupant(buffer):
    r = buffer; before = loaded(r)
    c = r['coord']
    maintenance_ready(r, 1)
    before = r['loaded'].get('h0')
    out = c.ace_retract('ace0', 1, 10, confirm=True)
    assert out['ok'], out
    assert r['loaded'].get('h0') == before
    parked = r['loaded'].parked(Destination('h0', 'ace0', 1))
    assert parked is not None, 'the moved slot is out of rest; its next use localizes it'


def test_an_unexpected_motion_keeps_the_heads_source(buffer):
    from openace.interfaces.types import Event, EventKind
    r = buffer; before = loaded(r)
    c = r['coord']
    unit = r['unit']
    c.on_unit_event(Event(EventKind.MOTION_FAULT, 'ace0', unit.snapshot().session, 999, 'previous-stop',
                          {'slot': 0, 'unexpected_motion': True, 'reason': 'motion after a confirmed stop'}))
    assert_kept(r, moved=True, identity=before.identity)


def refill(r, slot=0):
    from openace.interfaces.types import Event, EventKind
    unit = r['unit']
    r['coord'].on_unit_event(Event(EventKind.SLOT_INSERTED, 'ace0', unit.snapshot().session, 1000, None,
                                   {'slot': slot}))


def test_b5_an_idle_refill_with_the_head_sensor_clear_records_the_head_empty(buffer):
    r = buffer; loaded(r)
    r['coord'].stop_buffers('idle')                      # nothing pulls; the old spool ran out
    r['printer'].set_sensor('h0', False)
    refill(r)
    load = r['loaded'].get('h0')
    assert load.state == 'empty' and load.verified_empty


def test_b5_an_idle_refill_with_the_old_tail_in_the_head_keeps_the_record(buffer):
    r = buffer; before = loaded(r)
    r['printer'].set_sensor('h0', True)
    refill(r)
    assert r['loaded'].get('h0') == before                # the next change's pull-back finds it (P2)


def test_b5_a_refill_during_a_print_is_left_to_the_runout_chain(buffer):
    r = buffer; before = loaded(r)
    r['coord'].config.job_active = lambda: True
    r['printer'].set_sensor('h0', False)
    refill(r)
    assert r['loaded'].get('h0') == before
