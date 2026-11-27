from openace.interfaces.types import ASSIST_BUFFER, AssistCaps
"""D14: explicit persistent assist stop preserves filament knowledge and unrelated holds."""
from types import SimpleNamespace

import pytest

from openace.interfaces.types import OpResult


@pytest.fixture
def assisted(rig):
    rig['unit'].declare(assist=AssistCaps(kind=ASSIST_BUFFER, required_while_loading=True))
    outcome = rig['coord'].select_tool(0)
    assert outcome.ok, outcome
    return rig


def test_confirmed_assist_off_releases_owner_preserves_loaded_and_allows_edit(assisted):
    c = assisted['coord']
    before = assisted['loaded'].get('h0')
    owner = c.buffer_owners['h0']['id']
    assert 'ace0' in c.busy_resources()['units']
    assert c.assist_off('h0') == ''
    assert assisted['loaded'].get('h0') == before
    assert not c.buffer_owners
    assert not c.operation_manager.reservations.held_by(owner)
    assert 'ace0' not in c.busy_resources()['units']
    calls = list(assisted['unit'].calls)
    assert c.assist_off('h0') == ''
    assert assisted['unit'].calls == calls


def test_same_loaded_selection_restarts_assist_without_filament_feed(assisted):
    c = assisted['coord']
    assert c.assist_off('h0') == ''
    before = list(assisted['unit'].calls)
    outcome = c.select_tool(0)
    assert outcome.ok, outcome
    after = assisted['unit'].calls[len(before):]
    assert len([x for x in after if x[0] == 'assist_on']) == 1
    assert not any(x[0] in ('feed', 'retract') for x in after)
    assert c.buffer_owners['h0']['state'] == 'enabled'


@pytest.mark.parametrize('kind', ['reject', 'silent', 'raise', 'disconnected'])
def test_unconfirmed_assist_off_retains_owner_obligations_and_reservation(assisted, kind):
    c = assisted['coord']
    owner = c.buffer_owners['h0']['id']
    if kind == 'disconnected':
        assisted['unit'].disconnect()
    else:
        def stop(slot, enabled, op, **_kw):
            if kind == 'raise':
                raise RuntimeError('write uncertain')
            return OpResult(kind == 'silent', op, 'refused')
        assisted['unit'].assist = stop
    assert 'OPENACE_RECOVER' in c.assist_off('h0')
    assert c.buffer_owners['h0']['state'] == 'uncertain'
    assert c.stop_pending['ace0']
    obligation = next(x for x in c.operation_manager.recovery_obligations()
                      if x.op_id == owner)
    assert set(obligation.unresolved_units) == {'ace0'}
    assert c.operation_manager.reservations.holder('unit:ace0') == owner


def test_success_does_not_release_unrelated_reservation_or_stop(assisted):
    c = assisted['coord']
    assert c.operation_manager.reservations.acquire(['head:h2', 'printer:motion'], 'other')
    c.operation_manager.add_unresolved('other', 'ace0')
    c._mark_stop_pending('ace0')
    assert c.assist_off('h0') == ''
    assert c.operation_manager.reservations.held_by('other') == ['head:h2', 'printer:motion']
    obligation = next(x for x in c.operation_manager.recovery_obligations()
                      if x.op_id == 'other')
    assert set(obligation.unresolved_units) == {'ace0'}
    assert c.stop_pending['ace0']
    assert 'OPENACE_RECOVER' in c.assist_off('h0')


@pytest.mark.parametrize('busy', ['operation', 'preparing', 'trial'])
def test_no_interruption_of_another_operation_or_qualification(assisted, busy):
    c = assisted['coord']
    if busy == 'operation':
        c.operation_manager.ensure('other', 'h2')
    elif busy == 'preparing':
        c._preparing_select = 'other'
    else:
        c.current_trial = lambda: object()
    before = list(assisted['unit'].calls)
    assert 'in progress' in c.assist_off('h0')
    assert assisted['unit'].calls == before
    assert c.buffer_owners['h0']['state'] == 'enabled'


def test_stop_does_not_need_heater_mount_or_printer_motion(assisted):
    c = assisted['coord']
    assisted['printer'].snapshot = lambda: pytest.fail('stop must not read printer state')
    assert c.assist_off('h0') == ''


def test_unknown_head_refuses_without_stopping_existing_owner(assisted):
    c = assisted['coord']
    before = list(assisted['unit'].calls)
    assert 'not configured' in c.assist_off('missing')
    assert assisted['unit'].calls == before
