"""Zero-config registration is saved, effective, and does not disturb manual services."""
import pytest

from tests.klipper.fake_klippy import FakeCommandError
from tests.klipper.test_zero_unit_runtime import manual_printer


def test_first_registration_restart_route_and_last_removal_keep_manual_services(manual_printer, tmp_path):
    state = tmp_path / 'registered.cfg'
    r = manual_printer(state_path=state)
    coordinator, routing = r.obj.coordinator, r.obj.routing
    r.run('OPENACE_UNIT_SCAN')
    assert r.unit_calls == []
    r.run('OPENACE_UNIT_ADD UNIT=ace0 GENERATION=ace2 USB_SERIAL=ABSENT_DEVICE')
    assert r.obj.coordinator is coordinator and r.obj.routing is routing
    assert r.obj.units['ace0'].status == 'unbound'
    assert coordinator.units == {} and r.unit_calls == []
    r.run('OPENACE_MAP_TOOL TOOL=5 HEAD=h0 UNIT=ace0 SLOT=3')
    r.run('OPENACE_SOURCE_SET UNIT=ace0 SLOT=3 PATH_CLEAR_MM=900 UNLOAD_MODE=rollback_assist FEEDER_HOLD_MM=50 FEEDER_TO_INLET_MM=1100')
    assert coordinator.config.path_clear_mm['ace0:3'] == 900
    assert coordinator.config.unload_modes['ace0:3'] == 'rollback_assist'
    restored = manual_printer(state_path=state)
    assert restored.obj.store.default_map.get(5).unit == 'ace0'
    assert restored.obj.store.topology.units['ace0'].binding == 'usb_serial:ABSENT_DEVICE'
    assert restored.obj.coordinator.config.path_clear_mm['ace0:3'] == 900
    with pytest.raises(FakeCommandError, match='T5'):
        restored.run('OPENACE_UNIT_REMOVE UNIT=ace0')
    restored.run('OPENACE_UNMAP_TOOL TOOL=5')
    services = restored.obj.coordinator, restored.obj.routing
    restored.run('OPENACE_UNIT_REMOVE UNIT=ace0')
    assert restored.obj.units == {} and restored.obj.coordinator.units == {}
    assert (restored.obj.coordinator, restored.obj.routing) == services
    assert restored.obj.store.topology.units == {} and restored.unit_calls == []


def test_unit_settings_reach_driver_constructor_and_source_reset_is_selective(manual_printer):
    r = manual_printer()
    r.run('OPENACE_UNIT_ADD UNIT=ace0 USB_SERIAL=ABSENT_DEVICE FEED_SPEED=45')
    r.run('OPENACE_UNIT_SET UNIT=ace0 RETRACT_SPEED=35 ASSIST_MODE=disabled')
    effective = r.obj._driver_config(r.obj.store.topology.units['ace0'])
    assert effective.feed_speed == 45 and effective.retract_speed == 35
    assert effective.assist_mode == 'disabled'
    assert r.obj.units['ace0'].driver_config.feed_speed == 45
    r.run('OPENACE_SOURCE_SET UNIT=ace0 SLOT=0 PATH_CLEAR_MM=800 FEEDER_HOLD_MM=40 FEEDER_TO_INLET_MM=1050')
    r.run('OPENACE_SOURCE_RESET UNIT=ace0 SLOT=0 FIELDS=PATH_CLEAR_MM')
    assert 'ace0:0' not in r.obj.coordinator.config.path_clear_mm
    assert r.obj.store.effective_source_settings('ace0:0')['feeder_to_inlet_mm'] == 1050
    st = r.obj.get_status(0)
    assert st['unit_settings']['ace0']['origins']['feed_speed'] == 'persisted'
    assert r.unit_calls == []


def test_failed_registration_save_never_starts_a_runtime(manual_printer, monkeypatch):
    r = manual_printer()
    sv = r.printer.lookup_object('save_variables')
    def fail(command):
        raise OSError('disk full')
    monkeypatch.setattr(sv, 'cmd_SAVE_VARIABLE', fail)
    # The fake registers a bound handler; replace it too, as the live command is the port.
    r.gcode.register_command('SAVE_VARIABLE', None)
    r.gcode.register_command('SAVE_VARIABLE', fail)
    with pytest.raises(FakeCommandError, match='disk full'):
        r.run('OPENACE_UNIT_ADD UNIT=ace0 USB_SERIAL=ABSENT_DEVICE')
    assert not r.obj.store.topology.units and not r.obj.units and r.unit_calls == []


def test_scan_reports_real_candidate_fields_without_opening_port(manual_printer, monkeypatch):
    from openace.transport.discovery import PortCandidate
    r = manual_printer()
    candidate = PortCandidate('/dev/ttyACM0', '1209', '0001', 'ace2',
                              by_path='/dev/serial/by-path/usb-test', serial_number='SN')
    monkeypatch.setattr(r.obj.runtime, 'discover', lambda *args: [candidate])
    r.run('OPENACE_UNIT_SCAN')
    assert any('SN' in line and 'usb-test' in line for line in r.gcode.responses)
    assert r.obj.units == {} and not r.unit_calls


def test_conflicting_binding_arguments_refuse_without_saved_registration(manual_printer):
    r = manual_printer()
    with pytest.raises(FakeCommandError, match='choose USB_SERIAL or USB_PATH'):
        r.run('OPENACE_UNIT_ADD UNIT=ace0 USB_SERIAL=SN USB_PATH=/dev/serial/by-path/port')
    assert not r.obj.store.registrations and not r.obj.units and not r.unit_calls


def test_explicit_state_reset_does_not_resurrect_command_registered_units(manual_printer):
    r = manual_printer()
    r.run('OPENACE_UNIT_ADD UNIT=ace0 USB_SERIAL=ABSENT_DEVICE')
    services = r.obj.coordinator, r.obj.routing
    r.run('OPENACE_RESET_STATE FORCE=1')
    assert r.obj.units == {} and r.obj.store.topology.units == {}
    assert r.obj.store.registrations == {} and r.obj.store.source_settings == {}
    assert (r.obj.coordinator, r.obj.routing) == services and not r.unit_calls


def test_removed_unit_callbacks_cannot_change_same_id_replacement(manual_printer, monkeypatch):
    from openace.interfaces.types import EventKind, UnitCapabilities
    from openace.transport.discovery import PortCandidate
    from tests.emulator.clock import FakeClock
    from tests.emulator.unit_sim import UnitSim
    r = manual_printer()
    runtime = r.obj.runtime
    candidate = PortCandidate('/dev/tty-test', '1209', '0001', 'ace2', serial_number='SN')
    monkeypatch.setattr(runtime, 'discover', lambda *args: [candidate])
    pending, drivers = [], []
    def open_unit(rt, on_done, **kwargs):
        # Even the first opening sees the successfully persisted registration.
        assert 'ace0' in r.printer.lookup_object('save_variables').allVariables['openace_state']['registrations']
        caps = UnitCapabilities(False, False, 1500, 60., False, False)
        driver = UnitSim('ace0', FakeClock(), caps)
        driver.close = lambda reason: driver.disconnect()
        driver.service_stops = lambda: None
        rt.driver, rt.status = driver, 'opening'
        pending.append(on_done)
        drivers.append(driver)
    monkeypatch.setattr(runtime.UnitRuntime, 'open', open_unit)
    r.run('OPENACE_UNIT_ADD UNIT=ace0 USB_SERIAL=SN')
    old_runtime, old_driver = r.obj.units['ace0'], drivers[0]
    r.obj._watch_unit_for_publication(old_driver)
    r.run('OPENACE_UNIT_REMOVE UNIT=ace0')
    assert not r.obj.coordinator.operation_manager.statuses()
    r.run('OPENACE_UNIT_ADD UNIT=ace0 USB_SERIAL=SN')
    replacement = r.obj.units['ace0']
    assert replacement is not old_runtime
    previous_error = r.obj.last_error
    pending[0](False, 'stale identity failure')
    old_driver._emit(EventKind.MOTION_FAULT, None, {'slot': 0, 'unexpected_motion': True})
    r.printer.get_reactor().advance(.02)
    assert r.obj.units['ace0'] is replacement
    assert r.obj.coordinator.units['ace0'].driver is drivers[1]
    assert r.obj.last_error == previous_error
    assert not r.obj.coordinator.operation_manager.statuses()
    assert old_runtime.epoch > 0


def test_parser_defaults_do_not_mask_saved_fields_on_config_registered_unit(manual_printer):
    r = manual_printer(registered=True)
    r.run('OPENACE_UNIT_SET UNIT=ace0 FEED_SPEED=42')
    assert r.obj.units['ace0'].driver_config.feed_speed == 42
    assert r.obj._unit_settings_status()['ace0']['origins']['feed_speed'] == 'persisted'
    assert r.obj._unit_settings_status()['ace0']['origins']['usb_serial'] == 'config'


def test_alias_of_claimed_endpoint_is_refused_before_save(manual_printer, monkeypatch):
    from openace.transport.discovery import PortCandidate
    r = manual_printer()
    r.run('OPENACE_UNIT_ADD UNIT=ace0 USB_SERIAL=SN')
    before = r.obj.store.config_revision
    candidate = PortCandidate('/dev/tty-test', '1209', '0001', 'ace2',
                              by_path='/dev/serial/by-path/usb-test', serial_number='SN')
    monkeypatch.setattr(r.obj.runtime, 'discover', lambda *args: [candidate])
    with pytest.raises(FakeCommandError, match='same endpoint'):
        r.run('OPENACE_UNIT_ADD UNIT=ace1 USB_PATH=/dev/serial/by-path/usb-test')
    assert r.obj.store.config_revision == before and set(r.obj.units) == {'ace0'}
    assert r.unit_calls == []


def test_partial_config_override_merges_after_registration_restore(manual_printer, tmp_path):
    state = tmp_path / 'partial-override.cfg'
    r = manual_printer(state_path=state)
    r.run('OPENACE_UNIT_ADD UNIT=ace0 USB_SERIAL=ABSENT_DEVICE RETRACT_SPEED=33')
    restored = manual_printer(state_path=state, unit_section='feed_speed: 41\n')
    cfg = restored.obj.units['ace0'].driver_config
    assert cfg.feed_speed == 41 and cfg.retract_speed == 33
    assert restored.obj.store.topology.units['ace0'].binding == 'usb_serial:ABSENT_DEVICE'
    assert restored.obj._unit_settings_status()['ace0']['origins']['feed_speed'] == 'config'


def test_setting_change_and_remove_readd_wait_for_old_port_termination(manual_printer, monkeypatch):
    from openace.transport.discovery import PortCandidate
    r = manual_printer()
    r.run('OPENACE_UNIT_ADD UNIT=ace0 USB_SERIAL=SN')
    old = r.obj.units['ace0']
    candidate = PortCandidate('/dev/tty-test', '1209', '0001', 'ace2', serial_number='SN')
    old.candidate = candidate
    events = []
    class ClosingSession:
        def pending_termination(self):
            return 'old port worker still running'
    old.session = ClosingSession()
    monkeypatch.setattr(old, 'await_termination', lambda: (events.append('wait-old') or 'old port worker still running'))
    monkeypatch.setattr(r.obj.runtime, 'discover', lambda *args: [candidate])
    def opened(rt, *args, **kwargs):
        events.append('open-new')
        raise AssertionError('opened while old port worker was still running')
    monkeypatch.setattr(r.obj.runtime.UnitRuntime, 'open', opened)
    r.run('OPENACE_UNIT_REMOVE UNIT=ace0')
    r.run('OPENACE_UNIT_ADD UNIT=ace0 USB_SERIAL=SN')
    assert events == ['wait-old']
    assert r.obj.units['ace0'].status == 'unbound'
    assert 'old port worker' in r.obj.units['ace0'].error
    r.obj._retry_unbound_units_once(r.printer.get_reactor().monotonic())
    assert events == ['wait-old'], 'background retry must not yield or open over retiring worker'


def test_a_newly_plugged_unit_appears_without_a_scan_command(manual_printer, tmp_path):
    """Owner, 2026-11-27: "don't we search for new ace units getting plugged in already?" A timer
    lists the attached devices; the screen's candidates change with nothing pressed."""
    from collections import namedtuple
    r = manual_printer(state_path=tmp_path / 'scan.cfg')
    host = r.obj
    Candidate = namedtuple('Candidate', 'device generation serial_number by_path')
    found = []
    host.runtime.discover = lambda framings: list(found)
    published = []
    real = host._publish
    host._publish = lambda *a, **k: (published.append(1), real(*a, **k))[1]
    assert host._scan_candidates(0.0) > 0 and host.unit_candidates == [] and published == []
    assert host._ui_content()["unclaimed_candidates"] == 0
    found.append(Candidate('/dev/ttyACM7', 'ace2', 'NEW123', 'usb-1.4'))
    host._scan_candidates(0.0)
    assert [row['usb_serial'] for row in host.unit_candidates] == ['NEW123'] and len(published) == 1
    assert host._editor_content()['candidates'][0]['device'] == '/dev/ttyACM7'
    assert host._ui_content()["unclaimed_candidates"] == 1
    host._scan_candidates(0.0)
    assert len(published) == 1                        # unchanged: nothing republished
    del found[:]
    host._scan_candidates(0.0)
    assert host.unit_candidates == [] and len(published) == 2
    assert host._ui_content()["unclaimed_candidates"] == 0


def test_unit_remove_with_unmap_is_one_command_and_names_a_head_that_still_holds_its_filament(manual_printer):
    """WM+ 2026-11-28: the screen removes a unit without dealing in tool numbers. Slots are unassigned
    first; the only refusal is physical (a head still holding that unit's filament)."""
    from openace.model.loaded import Evidence, HeadLoad
    from openace.model.topology import Destination
    r = manual_printer()
    r.run('OPENACE_UNIT_ADD UNIT=ace0 GENERATION=ace2 USB_SERIAL=ABSENT_DEVICE')
    r.run('OPENACE_MAP_TOOL TOOL=5 HEAD=h0 UNIT=ace0 SLOT=3')
    r.run('OPENACE_MAP_TOOL TOOL=6 HEAD=h1 UNIT=ace0 SLOT=1')
    r.run('OPENACE_MAP_TOOL TOOL=7 HEAD=h2')                     # a hand-fed tool: not this unit's
    with pytest.raises(FakeCommandError, match='T5'):
        r.run('OPENACE_UNIT_REMOVE UNIT=ace0')                    # unchanged without UNMAP
    d = Destination('h0', 'ace0', 3)
    identity = r.obj.store.loaded.get('h0').identity
    r.obj.store.loaded.set('h0', HeadLoad.loaded(d, identity, Evidence.TOOLHEAD_SENSOR))
    with pytest.raises(FakeCommandError, match='Head 1 still holds filament from ACE A; unload it first'):
        r.run('OPENACE_UNIT_REMOVE UNIT=ace0 UNMAP=1')
    assert r.obj.store.default_map.get(5) is not None
    r.obj.store.loaded.set('h0', HeadLoad.empty(Evidence.TOOLHEAD_SENSOR))
    r.run('OPENACE_UNIT_REMOVE UNIT=ace0 UNMAP=1')
    assert r.obj.units == {} and r.obj.store.topology.units == {}
    assigned = r.obj.store.default_map.assigned()
    assert 5 not in assigned and 6 not in assigned and assigned[7].is_direct


def test_unit_add_saves_the_detected_generation_when_none_is_given(manual_printer, monkeypatch):
    """A screen adopts a unit with only its USB key. Without the generation saved, an ACE 1 read back
    as the default ACE 2 and would never bind."""
    from openace.transport.discovery import PortCandidate
    r = manual_printer()
    found = [PortCandidate('/dev/tty-one', '28e9', '018a', 'ace', serial_number='ONE')]
    monkeypatch.setattr(r.obj.runtime, 'discover', lambda *args: list(found))
    monkeypatch.setattr(r.obj.runtime.UnitRuntime, 'open', lambda rt, on_done, **kw: None)
    r.run('OPENACE_UNIT_ADD UNIT=ace0 USB_SERIAL=ONE')
    assert r.obj.store.registrations['ace0']['generation'] == 'ace'
    assert r.obj.store.topology.units['ace0'].generation == 'ace'
    r.run('OPENACE_UNIT_ADD UNIT=ace1 USB_SERIAL=NOT_ATTACHED')       # unplugged: nothing to detect
    assert 'generation' not in r.obj.store.registrations['ace1']
    r.run('OPENACE_UNIT_ADD UNIT=ace2 GENERATION=ace2 USB_SERIAL=OTHER')   # an explicit value wins
    assert r.obj.store.registrations['ace2']['generation'] == 'ace2'
