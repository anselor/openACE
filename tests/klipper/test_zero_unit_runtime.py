"""Actual printer-runtime composition with four manual heads and no attached ACE.

Only device discovery and external publication ports are replaced. In particular, the
factory never constructs a coordinator or routing service on the host's behalf.
"""
from tests.klipper.klipper_helpers import remembered
import json
from dataclasses import dataclass

import pytest

from openace.drivers.runtime import AceRuntime
from openace.model.topology import Destination
from tests.binding.test_publisher import MemTransport
from tests.klipper.fake_klippy import (
    FakeCommandError, FakeFilamentSwitchSensor, FakeGCodeMacro, FakeHall, make_printer,
)
from tests.klipper.loader import load_extra
from tests.klipper.test_full_extra import CFG


@dataclass
class ManualPrinter:
    printer: object
    obj: object
    gcode: object
    unit_calls: list
    discovery_calls: list
    closed: bool = False

    def run(self, command):
        return self.gcode.run(command)

    def prepare_heads(self, confirm=True):
        """Declare four hand-fed sources using the same public commands as a screen."""
        for index in range(4):
            self.run("OPENACE_MAP_TOOL TOOL=%d HEAD=h%d" % (index, index))
            self.run("OPENACE_SET_FILAMENT HEAD=h%d MATERIAL=PLA TEMP=%d COLOR=112233"
                     % (index, 210 + index))
            if confirm:
                remembered(self.obj, "h%d" % index)
                self.run("OPENACE_RECOVER HEAD=h%d" % index)

    def close(self):
        if not self.closed:
            self.closed = True
            self.printer.send_event("klippy:disconnect")

    def install_print(self):
        """Install native print-state ports behind the host's real lifecycle wrappers."""
        from tests.klipper.test_start_boundary import FakePauseResume
        native = FakePauseResume(self.printer)
        self.printer.add_object("pause_resume", native)
        starts = []

        def start(command):
            starts.append(dict(command.get_command_parameters()))
            sd = self.printer.lookup_object("virtual_sdcard")
            sd.select(command.get("FILENAME"))
            stats = self.printer.lookup_object("print_stats")
            stats.set_current_file(command.get("FILENAME"))
            stats.note_start()
            sd.do_resume()

        self.gcode.register_command("SDCARD_PRINT_FILE", None)
        self.gcode.register_command("SDCARD_PRINT_FILE", self.obj.lifecycle._make_start_wrapper(
            "SDCARD_PRINT_FILE", start))
        pause = FakeGCodeMacro("PAUSE")
        pause.on_call = lambda command: self.gcode.run_script_from_command(
            "SAVE_GCODE_STATE NAME=PAUSE\nG1 Z10 F900\nSAVE_GCODE_STATE NAME=PAUSEPARK")
        self.printer.add_object("gcode_macro PAUSE", pause)
        self.gcode.register_command("PAUSE", None)
        self.gcode.register_command("PAUSE", pause.cmd)
        self.obj.lifecycle._install_pause_entries()
        self.gcode.register_command("RESUME", None)
        self.gcode.register_command("RESUME", lambda command: self.obj.resume_transaction.run(
            command, native.cmd_RESUME))
        return native, starts


@pytest.fixture
def manual_printer(tmp_path, monkeypatch):
    """Factory reusable by manual readiness/action tests; all boots disconnect on exit.

    ``registered=True`` exercises a configured but unbound unit, distinctly from an
    empty inventory. Both use the real binding resolver against mocked empty discovery.
    Restarting with the same state path reads the real FakeSaveVariables file.
    """
    made, unit_calls, discovery_calls = [], [], []

    def forbidden(name):
        def called(*args, **kwargs):
            unit_calls.append(name)
            raise AssertionError("manual runtime attempted unit I/O: " + name)
        return called

    for name in ("feed", "retract", "assist", "stop"):
        monkeypatch.setattr(AceRuntime, name, forbidden(name))

    def boot(registered=False, state_path=None, own="true", unit_section=None):
        state_path = state_path or tmp_path / "manual-vars.cfg"
        text = CFG.split("[openace_unit", 1)[0].format(sv=state_path, extra="")
        text = text.replace("max_virtual_tools: 8", "max_virtual_tools: 32")
        text = text.replace("own_tool_commands: false", "own_tool_commands: " + own)
        if own == "auto":
            for index in range(4):
                text += ("\n[gcode_macro T%d]\ngcode: _CHANGE_TOOL T=%d\n" % (index, index))
        for index in (2, 3):
            text += ("\n[openace_head h%d]\nextruder: extruder%d\n"
                     "toolhead_sensor: filament_switch_sensor filament%d\n"
                     "dock_sensor: filament_switch_sensor docked%d\n"
                     % (index, index, index, index))
        if registered:
            text += ("\n[openace_unit ace0]\ngeneration: ace2\n"
                     "usb_serial: MANUAL_TEST_ABSENT\n")
        if unit_section is not None:
            text += "\n[openace_unit ace0]\n" + unit_section
        printer, config = make_printer(
            text, extruders=("extruder", "extruder1", "extruder2", "extruder3"))
        for index in range(4):
            printer.add_object("filament_switch_sensor filament%d" % index,
                               FakeFilamentSwitchSensor(True))
            printer.add_object("filament_switch_sensor docked%d" % index,
                               FakeFilamentSwitchSensor(index != 0))
        printer.add_object("custom_hall", FakeHall(4000))
        gcode = printer.lookup_object("gcode")

        def mount(command):
            index = command.get_int("T")
            extruder = "extruder" + (str(index) if index else "")
            printer.lookup_object("toolhead").set_extruder(extruder)
            for other in range(4):
                printer.lookup_object("filament_switch_sensor docked%d" % other).set(other != index)

        printer.lookup_object("gcode_macro _CHANGE_TOOL").on_call = mount
        printer.lookup_object("gcode_macro _OPENACE_ZRU_PARK").on_call = (
            lambda command: gcode.run("G0 X-13 Y285 F6000"))
        module = load_extra()
        transport = MemTransport()
        monkeypatch.setattr(module.OpenACE, "_make_transport", lambda host: transport)
        monkeypatch.setattr(module.OpenACE, "_make_runner", lambda host: lambda fn: fn())

        def discover(*args, **kwargs):
            discovery_calls.append(True)
            return []

        monkeypatch.setattr(module.runtime, "discover", discover)
        monkeypatch.setattr(module.runtime.UnitRuntime, "open", forbidden("UnitRuntime.open"))
        monkeypatch.setattr(module.runtime.SerialSession, "connect", forbidden("SerialSession.connect"))
        monkeypatch.setattr(module.runtime, "open_port", forbidden("open_port"))
        host = module.load_config(config)
        printer.add_object("openace", host)
        result = ManualPrinter(printer, host, gcode, unit_calls, discovery_calls)
        made.append(result)
        printer.send_event("klippy:ready")
        printer.get_reactor().advance(.01)
        return result

    yield boot
    for result in reversed(made):
        result.close()
    assert unit_calls == [], "manual tests must not open or command a unit"


def test_zero_units_compose_printer_services_without_unit_retry_timer(manual_printer):
    r = manual_printer()
    assert r.obj.coordinator is not None, "a printer coordinator must not require an ACE driver"
    assert r.obj.routing is not None
    assert r.obj.units == {} and r.obj.coordinator.units == {}
    assert getattr(r.obj, "_hotplug_timer", None) is None
    r.printer.get_reactor().advance(10)
    # Owner, 2026-11-27: a newly plugged-in ACE must show up on its own, and with no units added that
    # is exactly when it matters. The listing reads sysfs only; it never opens or commands a port.
    assert r.unit_calls == [] and r.discovery_calls


def test_registered_absent_unit_keeps_manual_services_and_retry(manual_printer, monkeypatch):
    r = manual_printer(registered=True)
    assert r.obj.units["ace0"].status == "unbound"
    assert r.obj.units["ace0"].driver is None
    assert r.obj.coordinator is not None, "an absent ACE must not disable manual heads"
    assert r.obj.routing is not None and r.obj.coordinator.units == {}
    assert getattr(r.obj, "_hotplug_timer", None) is not None
    # REL-04 F4: the retry tick binds from the hot-plug scan's cached list, and sysfs is walked again
    # only when the USB inventory changes.
    binds, fingerprint = [], [0]
    real = r.obj.runtime.UnitRuntime.bind
    monkeypatch.setattr(r.obj.runtime.UnitRuntime, "bind",
                        lambda rt, claimed=None, candidates=None: (binds.append(candidates is not None),
                                                                   real(rt, claimed, candidates))[1])
    monkeypatch.setattr(r.obj.runtime, "inventory_fingerprint", lambda root="/": fingerprint[0])
    r.printer.get_reactor().advance(25)                         # the scan settles on this inventory
    assert binds and binds[-1], "registered absent units still need binding retries"
    before = len(r.discovery_calls)
    r.printer.get_reactor().advance(20)
    assert len(r.discovery_calls) == before                     # nothing was plugged in: no walk
    fingerprint[0] += 1
    r.printer.get_reactor().advance(10)
    assert len(r.discovery_calls) > before, "a changed USB inventory is walked"
    r.prepare_heads()
    for index in range(4):
        r.run("T%d" % index)
        assert r.obj.store.loaded.get("h%d" % index).verified
    assert r.unit_calls == []


def test_public_manual_selection_alias_limits_status_and_shutdown(manual_printer):
    r = manual_printer()
    r.prepare_heads()
    for index in range(4):
        r.run("T%d" % index)
        load = r.obj.store.loaded.get("h%d" % index)
        assert load.verified and load.destination == Destination("h%d" % index)
        assert r.printer.lookup_object("toolhead").get_status(0)["extruder"] == (
            "extruder" + (str(index) if index else ""))
    r.run("OPENACE_SELECT TOOL=0")
    r.run("OPENACE_MAP_TOOL TOOL=31 HEAD=h3")
    r.run("T31")
    with pytest.raises(FakeCommandError, match="32|range|tool"):
        r.run("OPENACE_MAP_TOOL TOOL=32 HEAD=h3")
    status = r.obj.get_status(0)
    json.dumps(status)
    assert len(status["heads"]) == 4 and status["units"] == []
    assert status["blocked_tools"] == {} and status["blocked_slots"] == []
    assert r.unit_calls == []
    r.printer.send_event("klippy:shutdown")
    json.dumps(r.obj.get_status(0))


def test_direct_temperature_and_identity_map_persist_across_restart(manual_printer):
    first = manual_printer()
    first.prepare_heads(confirm=False)
    first.run("SET_COLOR LANE=openace_tool_2 COLOR=ABCDEF")
    first.run("SET_MATERIAL LANE=T2 MATERIAL=PETG")
    first.run("M104 T2 S230")
    first.run("M109 T3 S220")
    assert first.printer.lookup_object("heaters").heater("extruder2").target == 230
    assert first.printer.lookup_object("heaters").heater("extruder3").target == 220
    first.close()
    restored = manual_printer()
    assert len(restored.obj.store.default_map.assigned()) == 4
    for index in range(4):
        assert restored.obj.store.default_map.get(index) == Destination("h%d" % index)
        assert restored.obj.store.identities["h%d" % index].nozzle_temp == 210 + index
    assert restored.obj.store.identities["h2"].material == "PETG"
    assert restored.obj.store.identities["h2"].color == "#ABCDEF"
    assert restored.obj.units == {} and restored.unit_calls == []


def test_zero_unit_default_auto_takes_over_four_recognized_vendor_tools(manual_printer):
    r = manual_printer(own="auto")
    assert r.obj.config.own_tool_commands == "auto"
    assert r.obj.ownership.own, r.obj.ownership.reason
    r.prepare_heads()
    for index in (2, 3):
        r.run("T%d" % index)
        assert r.obj.store.loaded.get("h%d" % index).destination == Destination("h%d" % index)
        assert r.printer.lookup_object("toolhead").get_status(0)["extruder"] == "extruder%d" % index
        assert r.printer.lookup_object("gcode_macro T%d" % index).calls == []
    assert r.obj.units == {} and r.unit_calls == []


@pytest.mark.parametrize("missing", ["material", "temperature", "clear", "unreadable"])
def test_manual_submission_refuses_then_accepts_public_correction(manual_printer, tmp_path, missing):
    r = manual_printer()
    r.run("OPENACE_MAP_TOOL TOOL=2 HEAD=h2")
    if missing != "material":
        r.run("OPENACE_SET_FILAMENT HEAD=h2 MATERIAL=PLA TEMP=%d" % (
            0 if missing == "temperature" else 212))
    if missing == "temperature":
        # A confirmed manual source still needs its material's print temperature.
        remembered(r.obj, 'h2')
        r.run('OPENACE_RECOVER HEAD=h2')
    sensor = r.printer.lookup_object("filament_switch_sensor filament2")
    if missing in ("clear", "unreadable"):
        sensor.set(False if missing == "clear" else None)
    native, starts = r.install_print()
    path = tmp_path / "manual.gcode"
    path.write_text("T0\nG1 X7 Y8\n")
    command = 'SDCARD_PRINT_FILE FILENAME="%s" OPENACE_MAP="[[0,2]]"' % path
    before = list(r.printer.lookup_object("gcode_move").log)
    expected = "material|identity" if missing == "material" else (
        "temperature|TEMP" if missing == "temperature" else "sensor|inlet")
    with pytest.raises(FakeCommandError, match=expected):
        r.run(command)
    assert starts == [] and not r.obj.job_active
    assert r.printer.lookup_object("gcode_move").log == before
    assert r.printer.lookup_object("print_stats").get_status(0)["state"] != "printing"
    if missing in ("material", "temperature"):
        r.run("OPENACE_SET_FILAMENT HEAD=h2 MATERIAL=PLA TEMP=212")
    else:
        sensor.set(True)
    r.run(command)
    assert len(starts) == 1 and r.obj.job_active
    assert r.obj.get_status(0)["job"]["pairs"] == [[0, 2]]
    r.printer.lookup_object("virtual_sdcard").run_sd_line(r.gcode, "T0")
    assert r.obj.store.loaded.get("h2").destination == Destination("h2")
    assert r.obj.store.loaded.get("h2").verified and not native.is_paused
    assert r.unit_calls == []


def test_registered_absent_unit_does_not_block_manual_pause_resume(manual_printer, tmp_path):
    r = manual_printer(registered=True)
    r.prepare_heads()
    native, starts = r.install_print()
    path = tmp_path / "manual-resume.gcode"
    path.write_text("T0\nG1 X7 Y8\n")
    r.run('SDCARD_PRINT_FILE FILENAME="%s" OPENACE_MAP="[[0,0]]"' % path)
    sd = r.printer.lookup_object("virtual_sdcard")
    sd.run_sd_line(r.gcode, "T0")
    before = r.obj.store.loaded.get("h0")
    # Let the modeled SD worker consume native suspension at its command boundary.
    sd.run_sd_line(r.gcode, "PAUSE")
    assert native.is_paused and not sd.is_active()
    assert r.obj.resume_transaction.pending.required_tool == 0
    assert r.obj.units["ace0"].status == "unbound" and r.obj.units["ace0"].driver is None
    r.run("RESUME")
    assert not native.is_paused and sd.is_active()
    assert r.obj.resume_transaction.pending is None
    assert r.obj.store.loaded.get("h0") == before
    sd.run_sd_line(r.gcode, "G1 X7 Y8")
    assert r.printer.lookup_object("gcode_move").gcode_position[:2] == [7., 8.]
    assert len(starts) == 1 and r.unit_calls == []


def test_public_manual_prepare_refused_mount_does_not_park_or_heat_and_can_be_corrected(
        manual_printer, monkeypatch):
    r = manual_printer()
    r.prepare_heads()
    change = r.printer.lookup_object("gcode_macro _CHANGE_TOOL")
    original = change.on_call
    monkeypatch.setattr(change, "on_call", lambda command: None)
    park = r.printer.lookup_object("gcode_macro _OPENACE_ZRU_PARK")
    with pytest.raises(FakeCommandError, match="selection failed|select_head"):
        r.run("OPENACE_LOAD_DIRECT HEAD=h2 TEMP=215")
    assert park.calls == []
    assert r.printer.lookup_object("heaters").heater("extruder2").target == 0
    assert not any("h2 is parked and at" in line for line in r.gcode.responses)
    assert r.obj.operation is None and not r.obj.coordinator.has_aborting_operations()
    monkeypatch.setattr(change, "on_call", original)
    remembered(r.obj, 'h2')
    r.run('OPENACE_RECOVER HEAD=h2')
    r.run("OPENACE_LOAD_DIRECT HEAD=h2 TEMP=215")
    assert park.calls and r.printer.lookup_object("heaters").heater("extruder2").target == 215
    assert r.obj.coordinator.operation_manager.statuses() == () and r.unit_calls == []


def test_public_manual_prepare_abort_after_park_waits_for_barrier_without_heating(
        manual_printer, monkeypatch):
    r = manual_printer()
    r.prepare_heads()
    park = r.printer.lookup_object("gcode_macro _OPENACE_ZRU_PARK")
    original = park.on_call
    responses = []

    def aborted(command):
        original(command)
        responses.append(r.printer.lookup_object("webhooks").call(
            "openace/abort", {"reason": "operator stopped manual preparation"}))

    monkeypatch.setattr(park, "on_call", aborted)
    waits = r.printer.lookup_object("toolhead").waits
    with pytest.raises(FakeCommandError, match="park|aborted"):
        r.run("OPENACE_LOAD_DIRECT HEAD=h2 TEMP=215")
    assert responses and responses[0]["aborting"]
    assert r.printer.lookup_object("toolhead").waits > waits
    assert r.printer.lookup_object("heaters").heater("extruder2").target == 0
    assert not any("h2 is parked and at" in line for line in r.gcode.responses)
    assert r.obj.operation is None and not r.obj.coordinator.has_aborting_operations()
    monkeypatch.setattr(park, "on_call", original)
    remembered(r.obj, 'h2')
    r.run('OPENACE_RECOVER HEAD=h2')
    r.run("OPENACE_LOAD_DIRECT HEAD=h2 TEMP=215")
    assert r.printer.lookup_object("heaters").heater("extruder2").target == 215
    assert r.obj.coordinator.operation_manager.statuses() == () and r.unit_calls == []


def test_public_manual_prime_abort_does_not_credit_steps_or_leave_an_active_operation(
        manual_printer, monkeypatch):
    r = manual_printer()
    r.prepare_heads()
    r.run("OPENACE_LOAD_DIRECT HEAD=h2 TEMP=215")
    extrude = r.printer.lookup_object("gcode_macro _OPENACE_ZRU_EXTRUDE")
    responses = []

    def abort_after_submission(command):
        r.gcode.run("G1 E%d F100" % command.get_int("MM"))
        responses.append(r.printer.lookup_object("webhooks").call(
            "openace/abort", {"reason": "operator stopped manual prime"}))

    monkeypatch.setattr(extrude, "on_call", abort_after_submission)
    waits = r.printer.lookup_object("toolhead").waits
    with pytest.raises(FakeCommandError, match="aborted"):
        r.run("OPENACE_LOAD_DIRECT HEAD=h2 DONE=1 PRIME=25")
    assert len(extrude.calls) == 1 and responses[0]["aborting"]
    assert r.printer.lookup_object("toolhead").waits > waits
    assert not any("primed 25mm" in line for line in r.gcode.responses)
    assert r.obj.store.loaded.get("h2").state == "loaded"   # an aborted prime does not erase the hand load
    assert r.obj.operation is None and not r.obj.coordinator.has_aborting_operations()
    assert not any(row.state == "active" for row in r.obj.coordinator.operation_manager.statuses())
    assert r.unit_calls == []


def test_public_manual_prime_preserves_native_exception_and_balances_cleanup(manual_printer, monkeypatch):
    r = manual_printer()
    r.prepare_heads()
    r.run("OPENACE_LOAD_DIRECT HEAD=h2 TEMP=215")
    extrude = r.printer.lookup_object("gcode_macro _OPENACE_ZRU_EXTRUDE")
    error = FakeCommandError("native manual-prime safety error")
    submitted = []

    def fail(command):
        submitted.append(command.get_int("MM"))
        r.gcode.run("G1 E%d F100" % command.get_int("MM"))
        raise error

    monkeypatch.setattr(extrude, "on_call", fail)
    waits = r.printer.lookup_object("toolhead").waits
    with pytest.raises(FakeCommandError) as raised:
        r.run("OPENACE_LOAD_DIRECT HEAD=h2 DONE=1 PRIME=25")
    assert raised.value is error
    assert submitted == [10] and r.printer.lookup_object("toolhead").waits > waits
    assert not any("primed 25mm" in line for line in r.gcode.responses)
    assert r.obj.operation is None and not r.obj.coordinator.has_aborting_operations()
    assert not any(row.state == "active" for row in r.obj.coordinator.operation_manager.statuses())
    assert r.unit_calls == []


def test_public_manual_prime_missing_terminal_receipt_keeps_unknown_and_motion_hold(
        manual_printer, monkeypatch):
    from openace.interfaces.types import OpResult
    r = manual_printer()
    r.prepare_heads(confirm=False)
    r.run("OPENACE_LOAD_DIRECT HEAD=h2 TEMP=215")
    submitted = []

    def accepted_without_receipt(head, mm, operation):
        submitted.append(mm)
        return OpResult(True, operation)

    monkeypatch.setattr(r.obj.printer_actions, "extrude", accepted_without_receipt)
    with pytest.raises(FakeCommandError, match="unconfirmed|timeout|receipt"):
        r.run("OPENACE_LOAD_DIRECT HEAD=h2 DONE=1 PRIME=25")
    assert submitted == [10]
    assert r.obj.store.loaded.get("h2").state == "unknown"
    assert r.obj.coordinator.operation_manager.motion_holds()
    assert r.obj.operation is None and not r.obj.coordinator.has_aborting_operations()
    assert not any(row.state == "active" for row in r.obj.coordinator.operation_manager.statuses())
    assert r.unit_calls == []


def test_unloaded_direct_records_empty_only_when_the_sensor_reads_clear(manual_printer):
    r = manual_printer()
    r.prepare_heads()
    r.run("OPENACE_LOAD_DIRECT HEAD=h2 TEMP=215")
    r.run("OPENACE_LOAD_DIRECT HEAD=h2 DONE=1 PRIME=0")
    assert r.obj.store.loaded.get("h2").state == "loaded"
    with pytest.raises(FakeCommandError, match="still reads filament"):
        r.run("OPENACE_UNLOADED_DIRECT HEAD=h2")
    assert r.obj.store.loaded.get("h2").state == "loaded"
    r.printer.lookup_object("filament_switch_sensor filament2").set(False)
    r.run("OPENACE_UNLOADED_DIRECT HEAD=h2")
    assert r.obj.store.loaded.get("h2").state == "empty"


def test_loaded_direct_records_a_hand_load_without_moving_or_heating(manual_printer):
    """WM+, 2026-11-28: its own load procedure does the physical work and owns the heat; openACE only
    needs to be told. The sensor decides, as it does for the unload report."""
    r = manual_printer()
    r.prepare_heads()
    sensor = r.printer.lookup_object("filament_switch_sensor filament2")
    sensor.set(False)
    r.run("OPENACE_UNLOADED_DIRECT HEAD=h2")
    assert r.obj.store.loaded.get("h2").state == "empty"
    with pytest.raises(FakeCommandError, match="reads no filament"):
        r.run("OPENACE_LOADED_DIRECT HEAD=h2")
    sensor.set(True)
    heater = r.printer.lookup_object("extruder2").get_heater()
    before = (heater.target_temp if hasattr(heater, "target_temp") else None)
    r.run("OPENACE_LOADED_DIRECT HEAD=h2")
    load = r.obj.store.loaded.get("h2")
    assert load.state == "loaded" and load.destination.is_direct
    assert r.obj.store.loaded.last_through("h2") is not None          # PURGE-02 §D
    assert (heater.target_temp if hasattr(heater, "target_temp") else None) == before
    assert not any(row.state == "active" for row in r.obj.coordinator.operation_manager.statuses())


def test_jog_moves_the_mounted_head_and_puts_the_e_position_back(manual_printer, monkeypatch):
    """Owner, 2026-11-28: Extrude/Retract must work from the screen while a head is being cleared,
    idle or paused. A hand-fed head needs no ACE; the parser state is saved and restored so a paused
    print resumes where it stopped."""
    r = manual_printer()
    r.prepare_heads()
    sent = []
    gcode = r.printer.lookup_object("gcode")
    monkeypatch.setattr(gcode, "run_script_from_command", sent.append)
    monkeypatch.setattr(r.obj.heater, "active_head", lambda: "h2")
    r.run("OPENACE_JOG HEAD=h2 MM=20")
    r.run("OPENACE_JOG HEAD=h2 MM=-50 SPEED=5")
    assert sent == ["SAVE_GCODE_STATE NAME=openace_jog", "M83\nG1 E20.000 F180\nM400",
                    "RESTORE_GCODE_STATE NAME=openace_jog",
                    "SAVE_GCODE_STATE NAME=openace_jog", "M83\nG1 E-50.000 F300\nM400",
                    "RESTORE_GCODE_STATE NAME=openace_jog"]
    del sent[:]

    def cold(script):
        sent.append(script)
        if script.startswith("M83"):
            raise FakeCommandError("Extrude below minimum temp")
    monkeypatch.setattr(gcode, "run_script_from_command", cold)
    with pytest.raises(FakeCommandError, match="minimum temp"):
        r.run("OPENACE_JOG HEAD=h2 MM=5")
    assert sent[-1] == "RESTORE_GCODE_STATE NAME=openace_jog" and r.obj.operation is None
    del sent[:]
    monkeypatch.setattr(gcode, "run_script_from_command", sent.append)
    r.printer.lookup_object("gcode_move").get_status = lambda now: {"extrude_factor": 0.5}
    r.run("OPENACE_JOG HEAD=h2 MM=10")                       # 10 mm of filament at a 50% flow override
    assert "G1 E20.000" in sent[1]
    r.printer.lookup_object("gcode_move").get_status = lambda now: {"extrude_factor": 1.0}
    del sent[:]
    assert r.obj.operation is None
    with pytest.raises(FakeCommandError, match="up to 50 mm"):
        r.run("OPENACE_JOG HEAD=h2 MM=51")
    with pytest.raises(FakeCommandError, match="not the mounted, active head"):
        r.run("OPENACE_JOG HEAD=h1 MM=5")
    assert sent == []
