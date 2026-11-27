"""Two-source measurement through the real extra/driver/codec; synthetic sensor positions."""
import pytest

from tests.klipper.fake_klippy import FakeCommandError
from openace.protocol import v2
from tests.klipper.test_full_extra import rig, Rig  # noqa: F401
from tests.klipper.test_qualify import booted, refused, qstatus

BEGIN = ('OPENACE_QUALIFY STAGE=measure_begin UNIT=ace0 SLOT=0 '
         'PROBE_UNIT=ace0 PROBE_SLOT=1 CONFIRM=1 ACE_LIMIT=200 '
         'PROBE_LIMIT=20 GRANULARITY=5 MARGIN=10')


def ready(rig, extra_tokens="", **kwargs):
    r = booted(rig, verified=Rig.VERIFIED + ',stop_race:ace0,probe_arrival:ace0:0:h0:50,'
                                             'probe_arrival:ace0:1:h0:50' + extra_tokens, **kwargs)
    r.device.insert(1)
    assert r.wait(lambda:r.obj.units['ace0'].driver.snapshot().slots[1].present is True)
    r.run('OPENACE_SET_FILAMENT HEAD=h0 UNIT=ace0 SLOT=1 MATERIAL=PLA TEMP=210')
    r.obj.store.loaded.mark_unknown('h0')
    r.run('_OPENACE_ZRU_PARK')
    r.probe_arrives = True
    sensor = r.printer.lookup_object('filament_switch_sensor filament0')
    def start(fields):
        reply = type(r.device)._start_move(r.device, fields)
        index = int(v2._fval(fields,1,0)); mode = int(v2._fval(fields,4,0))
        if mode == v2.FEED_MODE_FEED:
            sensor.set(index == 0 or r.probe_arrives)
        elif mode == v2.FEED_MODE_ROLLBACK:
            sensor.set(False)
        return reply
    r.device._start_move = start
    return r


@pytest.mark.parametrize('suffix', [' HEAD=h0', ' TRIAL=1', ' TEMP=220', ' FOO=1'])
def test_entry_rejects_extra_parameters_before_motion(rig,suffix):
    r=ready(rig)
    refused(r,BEGIN+suffix,'does not accept')
    assert not r.device.moves
    assert r.obj.coordinator.current_trial() is None


def test_literal_confirmation_and_motion_lifecycle_gates(rig):
    r=ready(rig)
    refused(r,BEGIN.replace('CONFIRM=1','CONFIRM=2'),'literal CONFIRM=1')
    r.printer.lookup_object('print_stats').note_start()
    refused(r,BEGIN,'job mapping not established')
    assert not r.device.moves


def test_binding_freezes_both_sources_and_reports_measurement_without_heating(rig):
    r=ready(rig)
    before = r.obj.store.config_revision
    r.run(BEGIN)
    trial=r.obj.coordinator.current_trial()
    assert trial.unit=='ace0' and trial.slot==0
    assert r.obj.operation=='qualify #1'
    held=r.obj.coordinator.operation_manager.reservations.all()
    assert 'unit:ace0' in held and 'head:h0' in held and 'printer:motion' in held
    refused(r,'OPENACE_SET_FILAMENT HEAD=h0 UNIT=ace0 SLOT=1 MATERIAL=PLA TEMP=210','qualification trial')
    assert r.obj.store.config_revision==before
    assert not r.device.moves
    assert qstatus(r)['mode']=='measure'
    r.run('OPENACE_QUALIFY STAGE=abort TRIAL=1')
    assert r.obj.coordinator.current_trial().state=='aborted'


def test_reference_probe_withdraw_and_candidate_over_real_protocol(rig):
    r=ready(rig)
    r.run(BEGIN)
    r.run('OPENACE_QUALIFY STAGE=measure_reference TRIAL=1 CONFIRM=1')
    assert any(m[0]==0 and m[2]==v2.FEED_MODE_FEED for m in r.device.moves)
    assert any(m[0]==0 and m[2]==v2.FEED_MODE_ROLLBACK for m in r.device.moves)
    r.run('OPENACE_QUALIFY STAGE=measure_retract TRIAL=1 MM=50 CONFIRM=1')
    r.run('OPENACE_QUALIFY STAGE=measure_probe MODE=feed TRIAL=1 CONFIRM=1')
    r.run('OPENACE_QUALIFY STAGE=measure_withdraw TRIAL=1 MM=1')
    refused(r,'OPENACE_QUALIFY STAGE=measure_confirm_withdraw TRIAL=1 CONFIRM=1 RESULT=blocked','arrival')
    r.run('OPENACE_QUALIFY STAGE=measure_confirm_withdraw TRIAL=1 CONFIRM=1 RESULT=arrived')
    revision=r.obj.store.config_revision
    r.run('OPENACE_QUALIFY STAGE=measure_result TRIAL=1 CONFIRM=1')
    assert r.obj.store.config_revision==revision
    assert r.obj.store.loaded.get('h0').state=='unknown'
    assert r.obj.operation=='qualify #1'


def test_measurement_cannot_use_capture_stages_to_bypass_its_budgets(rig):
    r = ready(rig)
    r.run(BEGIN)
    before = list(r.device.moves)
    refused(r, 'OPENACE_QUALIFY STAGE=advance TRIAL=1 MM=5', 'measurement')
    refused(r, 'OPENACE_QUALIFY STAGE=cleanup TRIAL=1 CONFIRM=1', 'measurement')
    assert r.device.moves == before


@pytest.mark.parametrize('decoder', [0, 1, 80883])
def test_live_nonadvancing_or_torn_probe_halts_before_continuation_and_withdrawal(rig, decoder):
    r = ready(rig)
    r.run(BEGIN.replace('PROBE_LIMIT=20', 'PROBE_LIMIT=450').replace('ACE_LIMIT=200', 'ACE_LIMIT=1000'))
    r.run('OPENACE_QUALIFY STAGE=measure_reference TRIAL=1 CONFIRM=1')
    r.run('OPENACE_QUALIFY STAGE=measure_retract TRIAL=1 MM=50 CONFIRM=1')
    r.probe_arrives = False
    r.device.slots[1].telemetry_override = (605, 49, decoder)
    before = len(r.device.moves)
    with pytest.raises(FakeCommandError, match='telemetry|not advancing'):
        r.run('OPENACE_QUALIFY STAGE=measure_probe MODE=feed TRIAL=1 CONFIRM=1')
    assert len(r.device.moves) == before + 1  # no D18 continuation after bad first segment
    attempted = len(r.device.moves)
    refused(r, 'OPENACE_QUALIFY STAGE=measure_withdraw TRIAL=1 MM=200', 'stopped')
    refused(r, 'OPENACE_QUALIFY STAGE=measure_probe MODE=feed TRIAL=1 CONFIRM=1', 'stopped')
    assert len(r.device.moves) == attempted
    assert qstatus(r)['stage'] == 'stopped'
    assert not qstatus(r)['bracket_valid']
    assert r.obj.coordinator.operation_manager.reservations.holder('unit:ace0')


def test_reference_limit_binding_is_independent_and_frozen(rig):
    r = ready(rig)
    r.run(BEGIN + ' REFERENCE_LIMIT=1200')
    r.run('OPENACE_QUALIFY STAGE=measure_reference TRIAL=1 CONFIRM=1')
    feeds = [m for m in r.device.moves if m[2] == v2.FEED_MODE_FEED]
    assert feeds[0][1] > 20
    assert qstatus(r)['budgets']['a_remaining_mm'] == 200
    refused(r, 'OPENACE_QUALIFY STAGE=measure_reference TRIAL=1 CONFIRM=1', 'cannot be reset')


def test_probe_withdrawal_credit_is_cumulative_and_overspend_sends_nothing(rig):
    r = ready(rig)
    r.run(BEGIN)
    r.run('OPENACE_QUALIFY STAGE=measure_reference TRIAL=1 CONFIRM=1')
    r.run('OPENACE_QUALIFY STAGE=measure_retract TRIAL=1 MM=5 CONFIRM=1')
    r.run('OPENACE_QUALIFY STAGE=measure_probe MODE=feed TRIAL=1 CONFIRM=1')
    # Synthetic 10mm feed -> 7mm credit; a 4mm reverse charges 4+3mm.
    before = len(r.device.moves)
    refused(r, 'OPENACE_QUALIFY STAGE=measure_withdraw TRIAL=1 MM=8', 'credit')
    assert len(r.device.moves) == before
    r.run('OPENACE_QUALIFY STAGE=measure_withdraw TRIAL=1 MM=4')
    before = len(r.device.moves)
    refused(r, 'OPENACE_QUALIFY STAGE=measure_withdraw TRIAL=1 MM=1', 'credit')
    assert len(r.device.moves) == before


def test_invalid_second_probe_segment_invalidates_earlier_credit(rig):
    r = ready(rig)
    r.run(BEGIN.replace('PROBE_LIMIT=20', 'PROBE_LIMIT=450'))
    r.run('OPENACE_QUALIFY STAGE=measure_reference TRIAL=1 CONFIRM=1')
    r.run('OPENACE_QUALIFY STAGE=measure_retract TRIAL=1 MM=5 CONFIRM=1')
    r.probe_arrives = False
    original = r.device._start_move
    segments = []
    def start(fields):
        response = original(fields)
        slot = int(v2._fval(fields, 1, 0))
        mode = int(v2._fval(fields, 4, 0))
        length = int(v2._fval(fields, 3, 0))
        if slot == 1 and mode == v2.FEED_MODE_FEED:
            segments.append(length)
            assert length == 50
            r.device.slots[1].telemetry_override = (605, 49, 49 if len(segments) == 1 else 80883)
        return response
    r.device._start_move = start
    before = len(r.device.moves)
    refused(r, 'OPENACE_QUALIFY STAGE=measure_probe MODE=feed TRIAL=1 CONFIRM=1', 'telemetry')
    assert len(r.device.moves) == before + 2
    refused(r, 'OPENACE_QUALIFY STAGE=measure_withdraw TRIAL=1 MM=1', 'stopped')
    assert len(r.device.moves) == before + 2


@pytest.mark.parametrize('limit', ['0', '1201', 'oops'])
def test_reference_limit_invalid_refuses_before_trial(rig, limit):
    r = ready(rig)
    refused(r, BEGIN + ' REFERENCE_LIMIT=' + limit, 'REFERENCE_LIMIT')
    assert not r.device.moves and r.obj.coordinator.current_trial() is None


def assist_ready(rig, qualified=True, counters=True, arrives=True, decoder=10, synchronous=False):
    tokens = (',probe_assist_arrival:ace0:1:h0' if qualified else '')
    tokens += ',probe_assist_telemetry:ace0:1' if counters else ''
    r = ready(rig, extra_tokens=tokens)
    r.run(BEGIN.replace('PROBE_LIMIT=20', 'PROBE_LIMIT=200'))
    r.run('OPENACE_QUALIFY STAGE=measure_reference TRIAL=1 CONFIRM=1')
    r.run('OPENACE_QUALIFY STAGE=measure_retract TRIAL=1 MM=5 CONFIRM=1')
    original = r.device._start_move
    sensor = r.printer.lookup_object('filament_switch_sensor filament0')
    def start(fields):
        response = original(fields)
        if int(v2._fval(fields, 1, 0)) == 1 and int(v2._fval(fields, 4, 0)) == v2.FEED_MODE_ASSIST:
            # Explicit synthetic telemetry, not a simulation of buffer physics.
            r.device.slots[1].telemetry_override = (129, 10, decoder)
        return response
    r.device._start_move = start
    if arrives and synchronous:
        # Device._start_move runs on the emulated serial reader's thread. An
        # MCU button callback runs on Klipper's reactor, not concurrently inside
        # driver bookkeeping. Inject on that thread after submission, before the
        # coordinator gets the result or pumps the queued acknowledgement.
        driver = r.obj.units['ace0'].driver
        assist = driver.assist
        def submit(slot, on, op_id, *args, **kwargs):
            result = assist(slot, on, op_id, *args, **kwargs)
            if slot == 1 and on and result.ok:
                assert not driver._moves[slot].acked
                sensor.set(True)
            return result
        driver.assist = submit
    if arrives and not synchronous:
        from openace.interfaces.types import EventKind
        def acknowledged(event):
            if event.kind == EventKind.ASSIST_READY and event.data.get('slot') == 1:
                c = r.obj.coordinator
                c.clock.schedule(c.clock.now() + .05, lambda: sensor.set(True))
        r.obj.units['ace0'].driver.subscribe(acknowledged)
    return r


PROBE_ASSIST = 'OPENACE_QUALIFY STAGE=measure_probe TRIAL=1 CONFIRM=1 PROBE_TIME_S=1'


def test_assist_probe_default_uses_only_mode2_and_confirmed_off(rig):
    r = assist_ready(rig)
    before = len(r.device.moves)
    r.run(PROBE_ASSIST)
    assert [m[2] for m in r.device.moves[before:]] == [v2.FEED_MODE_ASSIST]
    assert not r.device.slots[1].assist
    assert not r.obj.coordinator.buffer_owners
    assert r.obj.coordinator.current_trial().probe_arrived is True
    assert qstatus(r)['probe_withdrawal']['initial_credit_mm'] == 7
    r.device.slots[1].telemetry_override = None
    r.run('OPENACE_QUALIFY STAGE=measure_withdraw TRIAL=1 MM=1')


@pytest.mark.parametrize('tail', [' MODE=oops', ' PROBE_TIME_S=nan', ' PROBE_TIME_S=0',
    ' PROBE_TIME_S=61', ' MODE=feed PROBE_TIME_S=1'])
def test_assist_probe_invalid_arguments_never_start(rig, tail):
    r = assist_ready(rig)
    before = list(r.device.moves)
    with pytest.raises(FakeCommandError):
        r.run('OPENACE_QUALIFY STAGE=measure_probe TRIAL=1 CONFIRM=1' + tail)
    assert r.device.moves == before


@pytest.mark.parametrize('decoder', [0, 1, 80883])
def test_bad_assist_observation_cannot_authorize_withdrawal(rig, decoder):
    r = assist_ready(rig, decoder=decoder)
    with pytest.raises(FakeCommandError, match='telemetry|advancing'):
        r.run(PROBE_ASSIST)
    assert not r.device.slots[1].assist
    assert not r.obj.coordinator.buffer_owners
    assert qstatus(r)['probe_withdrawal']['remaining_credit_mm'] == 0
    refused(r, 'OPENACE_QUALIFY STAGE=measure_withdraw TRIAL=1 MM=1', 'stopped')


def test_assist_timeout_is_no_arrival_not_automatic_obstruction(rig):
    r = assist_ready(rig, arrives=False)
    before = len(r.device.moves)
    r.run(PROBE_ASSIST)
    assert len(r.device.moves) == before + 1
    assert not r.device.slots[1].assist
    assert r.obj.coordinator.current_trial().probe_arrived is False
    assert qstatus(r)['observations'] == []
    assert qstatus(r)['candidate'] is None
    assert qstatus(r)['assist_probe']['observation']['outcome'] == 'no_inlet_arrival'


@pytest.mark.parametrize('event', ['abort', 'disconnect', 'shutdown'])
def test_assist_probe_interruption_cannot_leave_an_enabled_owner(rig, event):
    r = assist_ready(rig, arrives=False)
    c = r.obj.coordinator
    clock = c.clock
    if event == 'abort':
        action = lambda: c.request_abort('operator abort')
    elif event == 'disconnect':
        action = lambda: r.obj.units['ace0'].driver.close('test cable lost')
    else:
        action = lambda: r.printer.send_event('klippy:shutdown')
    original = r.device._start_move
    def start(fields):
        response = original(fields)
        if int(v2._fval(fields, 4, 0)) == v2.FEED_MODE_ASSIST:
            clock.schedule(clock.now() + .1, action)
        return response
    r.device._start_move = start
    with pytest.raises(FakeCommandError):
        r.run(PROBE_ASSIST)
    assert c.current_trial().state == 'stopped'
    assert c.operation_manager.reservations.holder('unit:ace0')
    assert all(o['state'] != 'enabled' for o in c.buffer_owners.values())
    if event == 'abort':
        assert not r.device.slots[1].assist
    else:
        assert c.stop_pending['ace0']


def test_assist_arrival_qualification_does_not_require_b_feed_token(rig):
    r = assist_ready(rig, qualified=False, counters=False)
    # Configuration stays unchanged; emulate a machine whose token list never contained this one.
    c = r.obj.coordinator
    r.run(PROBE_ASSIST)
    assert qstatus(r)['assist_probe']['observation']['outcome'] == 'inlet_arrival'
    assert not r.device.slots[1].assist


def test_inlet_during_assist_submission_stops_without_waiting_for_ack(rig):
    r = assist_ready(rig, qualified=False, counters=False, synchronous=True)
    with pytest.raises(FakeCommandError, match='telemetry|counter|acknowledg'):
        r.run(PROBE_ASSIST)
    obs = qstatus(r)['assist_probe']['observation']
    assert obs['outcome'] == 'inlet_arrival'
    assert obs['stop_reason'] == 'inlet_arrival'
    assert obs['stop_requested_after_s'] < 1
    assert obs['confirmed_off']
    assert not r.device.slots[1].assist
    assert qstatus(r)['probe_withdrawal']['remaining_credit_mm'] == 0


def test_valid_assist_96mm_credits_capped_withdrawal(rig):
    r = assist_ready(rig, counters=False, arrives=False, decoder=96)
    r.device.slots[1].telemetry_override = (1191, 96, 96)
    # Set after the fixture's synthetic start assignment, preserving a real codec path.
    original = r.device._start_move
    def start(fields):
        result = original(fields)
        if int(v2._fval(fields, 4, 0)) == v2.FEED_MODE_ASSIST:
            r.device.slots[1].telemetry_override = (1191, 96, 96)
        return result
    r.device._start_move = start
    r.run(PROBE_ASSIST)
    assert qstatus(r)['stage'] == 'measure_probed'
    credit = qstatus(r)['probe_withdrawal']
    assert credit['remaining_credit_mm'] == 93           # valid, attributed telemetry is the evidence
    before = list(r.device.moves)
    refused(r, 'OPENACE_QUALIFY STAGE=measure_withdraw TRIAL=1 MM=94 CONFIRM=1', 'credit')
    assert r.device.moves == before
    r.device.slots[1].telemetry_override = None
    r.run('OPENACE_QUALIFY STAGE=measure_withdraw TRIAL=1 MM=50 CONFIRM=1')
    assert qstatus(r)['probe_withdrawal']['remaining_credit_mm'] == 40
    before = list(r.device.moves)
    refused(r, 'OPENACE_QUALIFY STAGE=measure_withdraw TRIAL=1 MM=41 CONFIRM=1', 'credit')
    assert r.device.moves == before
    assert qstatus(r)['probe_withdrawal']['remaining_credit_mm'] == 40   # a refused withdrawal debits nothing


@pytest.mark.parametrize('literal', ['0', '2', 'true'])
def test_d25_withdraw_confirmation_is_literal_one(rig, literal):
    r = assist_ready(rig, counters=False, arrives=False)
    r.run(PROBE_ASSIST)
    before = list(r.device.moves)
    refused(r, 'OPENACE_QUALIFY STAGE=measure_withdraw TRIAL=1 MM=1 CONFIRM=' + literal, 'literal')
    assert r.device.moves == before
