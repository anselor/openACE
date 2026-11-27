"""Retired session contract: retired worker gates command and timer opens until exit."""
import pytest
from tests.klipper.test_zero_unit_runtime import manual_printer
from openace.transport.discovery import PortCandidate


@pytest.mark.parametrize('replace', ('set', 'remove_add'))
def test_retirement_release_admits_exactly_one_later_open(manual_printer, monkeypatch, replace):
    r = manual_printer()
    r.run('OPENACE_UNIT_ADD UNIT=ace0 USB_SERIAL=SN')
    old = r.obj.units['ace0']
    port = PortCandidate('/dev/tty-test', '1209', '0001', 'ace2', serial_number='SN')
    old.candidate = port
    state = {'alive': True}
    class Session:
        def pending_termination(self):
            return 'review: old worker alive' if state['alive'] else ''
    old.session = Session()
    monkeypatch.setattr(old, 'await_termination', old.session.pending_termination)
    monkeypatch.setattr(r.obj.runtime, 'discover', lambda *args: [port])
    opened = []
    monkeypatch.setattr(r.obj.runtime.UnitRuntime, 'open',
                        lambda runtime, *args, **kwargs: opened.append(runtime))
    if replace == 'set':
        r.run('OPENACE_UNIT_SET UNIT=ace0 FEED_SPEED=49')
    else:
        r.run('OPENACE_UNIT_REMOVE UNIT=ace0')
        r.run('OPENACE_UNIT_ADD UNIT=ace0 USB_SERIAL=SN')
    replacement = r.obj.units['ace0']
    assert replacement is not old and not opened
    assert old in r.obj._retiring_units
    r.obj._retry_unbound_units_once(0)
    assert not opened
    state['alive'] = False
    r.obj._retry_unbound_units_once(0)
    assert opened == [replacement]
    assert old not in r.obj._retiring_units
    r.obj._retry_unbound_units_once(0)
    assert opened == [replacement]
    if replace == 'set':
        assert replacement.ids is old.ids


def test_reset_with_partial_config_refuses_as_public_command_error(manual_printer, tmp_path):
    from tests.klipper.fake_klippy import FakeCommandError
    state = tmp_path / 'partial-reset.cfg'
    r = manual_printer(state_path=state)
    r.run('OPENACE_UNIT_ADD UNIT=ace0 USB_SERIAL=ABSENT_DEVICE')
    restored = manual_printer(state_path=state, unit_section='feed_speed: 41\n')
    before = restored.obj.store.config_revision
    with pytest.raises(FakeCommandError):
        restored.run('OPENACE_RESET_STATE FORCE=1')
    assert restored.obj.store.config_revision == before
    assert 'ace0' in restored.obj.units
