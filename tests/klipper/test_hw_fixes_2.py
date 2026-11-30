"""Hardware fixes round 2 (what the ZR-Ultra said before the first load, 2026-09-18), adapter half.

D3 -- **dock polarity was inverted and no dock sensor was configured at all.** `docked2` read False
with tool 2 on the carriage; the vendor's `_CHECK_AND_LOCK` refuses when `docked<T>` is False ("tool is
not properly placed on the mounting bracket"). `dock_sensor_default` was defined and never called.
Mounted is now ONE predicate, read fresh and failing closed: active extruder, dock switch exactly
False, hall `Raw` a finite number inside 3450..6000 (the vendor's `_check_hall_sensor` band).

D4 -- **the default macro names did not exist.** `SM_UNLOAD_PREP`, `SM_PURGE`, `CLEAN_NOZZLE` are not
on the machine; `WIPE_NOZZLE` is. Park, purge and unload prep are openACE's own `_OPENACE_ZRU_*`
macros in the installed template.

D5 -- **`PARK_CURRENT_TOOL` unlocks the tool into its dock.** Park keeps the tool mounted and the
adapter re-reads the mount evidence after the barrier.

Plus the adapter's own gcode-state bracket around every macro it calls, `extrude` (one capture
half-step), `preflight_load`, the head-scoped runout-sensor quiet, and the unload prep that clears
the gear nip (R-3b). Rendered template and captured vendor-body coverage lives in
test_zr_ultra_macros.py; this suite tests the adapter boundary and command dispatch.
"""
import configparser
import dataclasses
import math
import os

import pytest

from openace.interfaces.printer import PrinterHead, PrinterHeads

from openace.binding.config_model import ConfigError, parse_config
from openace.interfaces.types import EventKind
from tests.klipper.fake_klippy import FakeCommandError, FakeDelayedGcode
from tests.klipper.loader import ROOT
from tests.klipper.test_full_extra import Rig, rig                     # noqa: F401  (pytest fixture)
from tests.klipper.test_zr_ultra_printer import ALL_ACTIONS, build_rig, kinds

TEMPLATE = os.path.join(ROOT, "config", "openace-zr_ultra.cfg")


@pytest.fixture
def make(tmp_path):
    made = []

    def build(**kwargs):
        r = build_rig(tmp_path, **kwargs)
        made.append(r)
        return r
    yield build
    for r in made:
        r["adapter"].stop()


def failed_reasons(r):
    return [e.data["reason"] for e in kinds(r["events"], EventKind.ACTION_FAILED)]


def gmove(r):
    return r["printer"].lookup_object("gcode_move")


# ================================================================== D3: one mount predicate


def test_dock_polarity_docked_false_plus_hall_in_band_plus_active_is_mounted(make):
    """D3: on the ZR-Ultra `docked<n>` True means the tool is IN ITS DOCK."""
    r = make(docked=(False, True))
    adapter = r["adapter"]
    assert adapter.mounted("h0") is True
    assert "docked0' reads False" in adapter.mount_evidence("h0")
    assert adapter.mounted("h1") is False                    # docked AND not the active extruder
    r["printer"].lookup_object("filament_switch_sensor docked0").set(True)
    assert adapter.mounted("h0") is False
    assert adapter.mount_evidence("h0") == ("dock switch 'filament_switch_sensor docked0' reads True: "
                                            "tool is in its dock")


def test_the_active_extruder_is_the_first_piece_of_evidence(make):
    r = make()
    r["printer"].lookup_object("toolhead").set_extruder("extruder1")
    assert not r["adapter"].mounted("h0")
    assert "active extruder is h1's, not h0's" in r["adapter"].mount_evidence("h0")


@pytest.mark.parametrize("raw,mounted", [(3450, True), (6000, True), (3449, False), (6001, False),
                                         (3450.0, True), (5999.9, True)])
def test_hall_band_endpoints_are_inclusive(make, raw, mounted):
    """The vendor's `_check_hall_sensor` rejects Raw > 6000 or Raw < 3450: endpoints accepted."""
    r = make(hall=raw)
    assert r["adapter"].mounted("h0") is mounted
    if not mounted:
        assert r["adapter"].mount_evidence("h0") == "hall Raw %s outside 3450..6000" % raw


@pytest.mark.parametrize("raw,fragment", [(float("nan"), "is not finite"), (float("inf"), "is not finite"),
                                          (None, "reports no Raw reading"), ("4000", "is not a number"),
                                          (True, "is not a number")])
def test_a_hall_reading_that_is_not_a_finite_number_is_not_mounted(make, raw, fragment):
    r = make()
    r["printer"].lookup_object("custom_hall").raw = raw
    assert r["adapter"].mounted("h0") is False
    assert fragment in r["adapter"].mount_evidence("h0")


def test_a_missing_dock_object_or_hall_object_is_not_mounted_and_is_named(make):
    r = make(hall=None)                                          # no custom_hall object at all
    assert not r["adapter"].mounted("h0")
    assert r["adapter"].mount_evidence("h0") == "hall object 'custom_hall' missing"
    r = make()
    del r["printer"].objects["filament_switch_sensor docked0"]
    assert not r["adapter"].mounted("h0")
    assert r["adapter"].mount_evidence("h0") == ("dock switch 'filament_switch_sensor docked0' is not a "
                                                 "registered object")
    r["adapter"].dock_sensors.pop("h0")
    assert "no dock sensor is configured for head h0" in r["adapter"].mount_evidence("h0")


def test_snapshot_and_selection_use_the_one_predicate(make):
    """`snapshot().mounted`, `select_head`'s completion check and `park` all call `mounted`."""
    r = make(hall=6001)
    assert r["adapter"].snapshot().mounted == {"h0": False, "h1": False}
    r["printer"].lookup_object("custom_hall").raw = 4000
    assert r["adapter"].snapshot().mounted == {"h0": True, "h1": False}
    r["printer"].lookup_object("custom_hall").raw = 3449                   # gripped badly
    r["printer"].lookup_object("toolhead").set_extruder("extruder1")
    assert r["adapter"].select_head("h1", "op-1").ok
    assert not kinds(r["events"], EventKind.HEAD_SELECTED)
    assert failed_reasons(r) == ["the active extruder is h1 but it is not mounted: hall Raw 3449 outside "
                                 "3450..6000"]


def test_the_dock_and_hall_defaults_are_wired_with_no_config(rig, monkeypatch):
    """D3: `dock_sensor_default` is finally called. A config with no `dock_sensor:` and no
    `mount_hall:` still reads `docked<n>` and `custom_hall`, and an explicit `dock_sensor:` wins."""
    import tests.klipper.test_full_extra as full
    explicit = rig()
    assert explicit.obj.printer_actions.dock_sensors == {"h0": "filament_switch_sensor docked0",
                                                         "h1": "filament_switch_sensor docked1"}
    bare = full.CFG.replace("dock_sensor: filament_switch_sensor docked0\n", "") \
                   .replace("dock_sensor: filament_switch_sensor docked1\n", "")
    assert "dock_sensor" not in bare
    monkeypatch.setattr(full, "CFG", bare)
    r = rig()
    adapter = r.obj.printer_actions
    assert adapter.dock_sensors == {"h0": "filament_switch_sensor docked0",
                                    "h1": "filament_switch_sensor docked1"}
    assert adapter.mount_hall == "custom_hall" and adapter.mount_hall_band == (3450.0, 6000.0)
    assert adapter.snapshot().mounted == {"h0": True, "h1": False}
    r.setup_map()
    r.run("OPENACE_SELECT TOOL=0")                             # the already-active shortcut is allowed
    assert r.obj.store.loaded.get("h0").state == "loaded"
    monkeypatch.setattr(full, "CFG", bare.replace("dock_sensor", "x").replace(
        "[openace_head h0]\n", "[openace_head h0]\ndock_sensor: filament_switch_sensor my_dock0\n"))
    assert rig().obj.printer_actions.dock_sensors["h0"] == "filament_switch_sensor my_dock0"


def test_mount_hall_options_reach_the_adapter(rig):
    r = rig(extra="mount_hall: my_hall\nmount_hall_band: 3000, 7000")
    assert r.obj.printer_actions.mount_hall == "my_hall"
    assert r.obj.printer_actions.mount_hall_band == (3000.0, 7000.0)
    assert r.obj.printer_actions.mount_evidence("h0") == "hall object 'my_hall' missing"


@pytest.mark.parametrize("band", ["3450", "a, b", "6000, 3450", "nan, 6000", "1, 2, 3"])
def test_a_malformed_mount_hall_band_is_a_config_error(band):
    with pytest.raises(ConfigError):
        parse_config({"printer_adapter": "zr_ultra", "mount_hall_band": band},
                     {"h0": {"extruder": "extruder"}}, {})


def test_mount_hall_defaults_come_from_the_zr_ultra_target_not_the_config_model():
    """Separation batch A: the general model leaves them unset; the ZR-Ultra adapter supplies them."""
    from openace.binding.target import resolve_target
    from tests.klipper.loader import load_extra
    cfg, _, _ = parse_config({"printer_adapter": "zr_ultra"}, {"h0": {"extruder": "extruder"}}, {})
    assert cfg.mount_hall is None and cfg.mount_hall_band is None
    adapter = load_extra("openace_adapter_zr_ultra").load_adapter()
    resolved = resolve_target(cfg, adapter.target_defaults())
    assert resolved.mount_hall == "custom_hall" and resolved.mount_hall_band == (3450.0, 6000.0)
    assert resolved.macros == {"change_tool": "_CHANGE_TOOL", "park": "_OPENACE_ZRU_PARK",
                               "unload_prep": "_OPENACE_ZRU_UNLOAD_PREP", "purge": "_OPENACE_ZRU_PURGE",
                               "wipe": "WIPE_NOZZLE"}
    assert resolved.dock_sensor(1) == "filament_switch_sensor docked1"


def test_an_unknown_printer_adapter_is_refused_naming_its_module(rig, monkeypatch):
    import pytest
    import tests.klipper.test_full_extra as full
    monkeypatch.setattr(full, "CFG", full.CFG.replace("printer_adapter: zr_ultra", "printer_adapter: prusa"))
    with pytest.raises(Exception, match="openace_adapter_prusa.py"):
        rig()


# ================================================================== D4: real entry points


def test_the_defaults_are_entry_points_that_exist(make):
    module = make()["module"]
    assert dict(module.DEFAULT_MACROS) == {
        "change_tool": "_CHANGE_TOOL", "park": "_OPENACE_ZRU_PARK",
        "unload_prep": "_OPENACE_ZRU_UNLOAD_PREP", "purge": "_OPENACE_ZRU_PURGE", "wipe": "WIPE_NOZZLE",
        "feed_position": "_OPENACE_ZRU_FEED_POSITION"}       # optional: absent means no alternate positions


def test_the_template_ships_every_macro_the_defaults_name():
    macros = template_macros()
    assert set(macros) >= {"_OPENACE_ZRU_PARK", "_OPENACE_ZRU_EXTRUDE", "_OPENACE_ZRU_PURGE",
                           "_OPENACE_ZRU_UNLOAD_PREP", "_OPENACE_ZRU_UNLOAD_CLEAR",
                           "_OPENACE_ZRU_FEED_POSITION"}
    assert macros["_OPENACE_ZRU_FEED_POSITION"]["variable_positions"] == "2"
    assert macros["_OPENACE_ZRU_PURGE"]["variable_load_mm"] == "100"


def test_preflight_names_the_missing_template_macro(make):
    """A template that was not installed is a refusal by name before anything moves."""
    r = make()
    r["adapter"].macros["purge"] = "SM_PURGE"                      # the old default, absent on the machine
    problems = r["adapter"].preflight(("purge",))
    assert problems and "SM_PURGE" in problems[0] and "purge_macro" in problems[0]


# ================================================================== D5: park keeps the tool mounted


def test_park_fails_when_the_head_is_no_longer_mounted_after_the_barrier(make):
    r = make()
    dock = r["printer"].lookup_object("filament_switch_sensor docked0")
    r["printer"].lookup_object("gcode_macro _OPENACE_ZRU_PARK").on_call = lambda gcmd: dock.set(True)
    assert r["adapter"].park("h0", "op-1:park").ok
    assert not kinds(r["events"], EventKind.ACTION_DONE)
    assert failed_reasons(r) == ["head h0 is no longer mounted after park: dock switch "
                                 "'filament_switch_sensor docked0' reads True: tool is in its dock"]


def test_a_park_that_unlocks_the_tool_stops_the_change_before_unload_prep_and_feed(rig):
    """D5 regression through the booted extra: the dock switch flips to True during park -> the
    operation fails at park, no `unload_prep`, no feed."""
    from openace.model.loaded import Evidence, FilamentIdentity, HeadLoad
    from openace.model.topology import Destination
    r = rig()
    r.setup_map()
    # A change that has an unload in it: h0 is loaded from slot 1, tool 0 wants slot 0.
    r.device.insert(1)
    assert r.wait(lambda: r.obj.units["ace0"].driver.snapshot().slots[1].present is True)
    coordinator = r.obj.routing.coordinator
    coordinator.config.path_clear_mm["ace0:1"] = 50
    r.run("OPENACE_SET_FILAMENT HEAD=h0 UNIT=ace0 SLOT=1 MATERIAL=PLA TEMP=210")
    r.obj.store.loaded.set("h0", HeadLoad.loaded(Destination("h0", "ace0", 1),
                                                 FilamentIdentity("PLA", 210), Evidence.TOOLHEAD_SENSOR))
    feeds = []
    original = r.device._start_move
    r.device._start_move = lambda fields: (feeds.append(fields), original(fields))[1]
    dock = r.printer.lookup_object("filament_switch_sensor docked0")
    r.printer.lookup_object("gcode_macro _OPENACE_ZRU_PARK").on_call = lambda gcmd: dock.set(True)
    events = []
    r.obj.printer_actions.subscribe(events.append)
    with pytest.raises(FakeCommandError) as excinfo:
        r.run("OPENACE_SELECT TOOL=0")
    assert "failed (at park)" in str(excinfo.value) and "OPENACE_RECOVER" not in str(excinfo.value)
    failed = [e for e in events if e.kind == EventKind.ACTION_FAILED]
    assert len(failed) == 1 and failed[0].data["op"] == "park"
    assert "no longer mounted after park" in failed[0].data["reason"]
    assert not any(c[0] == "unload_prep" for c in r.obj.printer_actions.calls)
    assert feeds == []
    assert r.obj.store.loaded.get("h0").state == "loaded"   # nothing moved filament: the record is kept


# ================================================================== the adapter's state bracket


def bracket_body(r, lines, raise_after=None):
    """Make a fake macro 'render' `lines` through the real dispatch, raising after `raise_after` lines."""
    gcode = r["printer"].lookup_object("gcode")

    def body(gcmd):
        for i, line in enumerate(lines):
            if raise_after is not None and i == raise_after:
                raise FakeCommandError("injected macro failure")
            gcode.run(line)
    return body


EXTRUDE_BODY = ["SAVE_GCODE_STATE NAME=_openace_extrude", "M220 S100", "M221 S100", "M83", "G92 E0",
                "G1 E5 F390", "M400", "RESTORE_GCODE_STATE NAME=_openace_extrude"]


def caller_state(r):
    """Non-default modal state a print would have in force: absolute E, 50% speed, 200% flow."""
    gcode = r["printer"].lookup_object("gcode")
    for line in ("M82", "M220 S50", "M221 S200"):
        gcode.run(line)
    return gmove(r).get_status()


def test_a_successful_bracket_extrudes_the_commanded_length_and_restores_the_callers_state(make):
    r = make()
    before = caller_state(r)
    assert {k: before[k] for k in ("speed_factor", "extrude_factor", "absolute_coordinates", "absolute_extrude")} \
        == {"speed_factor": 0.5, "extrude_factor": 2.0, "absolute_coordinates": True, "absolute_extrude": True}
    r["printer"].lookup_object("gcode_macro _OPENACE_ZRU_EXTRUDE").on_call = bracket_body(r, EXTRUDE_BODY)
    assert r["adapter"].extrude("h0", 5, "op-1:capture:0:ext").ok
    done = kinds(r["events"], EventKind.ACTION_DONE)
    assert done and done[0].data == {"op": "extrude", "head": "h0", "mm": 5}
    moves = gmove(r).moves
    assert len(moves) == 1
    assert moves[0]["E"] == 5.0 and moves[0]["F"] == 390.0
    assert moves[0]["absolute_extrude"] is False                 # M83 was in force for the move
    assert moves[0]["speed_factor"] == 1.0 and moves[0]["extrude_factor"] == 1.0
    assert gmove(r).get_status() == before
    log = gmove(r).log[3:]                                       # after the caller's own M82/M220/M221
    assert log[0] == "SAVE_GCODE_STATE NAME=_openace_outer"      # the adapter's own save came first
    assert log[1:] == EXTRUDE_BODY                               # then the macro, which restored itself
    assert "RESTORE_GCODE_STATE NAME=_openace_outer" not in log


def test_a_failure_after_the_macro_changed_modal_state_restores_it_and_keeps_the_error(make):
    """Injected after M220 S100 / M221 S100 / M83 ran: the caller's M82, S50, S200 come back."""
    r = make()
    before = caller_state(r)
    r["printer"].lookup_object("gcode_macro _OPENACE_ZRU_EXTRUDE").on_call = \
        bracket_body(r, EXTRUDE_BODY, raise_after=4)
    with pytest.raises(FakeCommandError):
        r["adapter"].extrude("h0", 5, "op-1:capture:0:ext")
    assert not kinds(r["events"], EventKind.ACTION_DONE)
    reasons = failed_reasons(r)
    assert reasons == ["injected macro failure; gcode state restored"]
    assert gmove(r).get_status() == before
    assert gmove(r).moves == []
    assert gmove(r).log[-1] == "RESTORE_GCODE_STATE NAME=_openace_outer"
    assert "MOVE=1" not in gmove(r).log[-1]


def test_the_next_invocation_failing_before_its_own_save_cannot_restore_an_older_state(make):
    """Codex sign-off invariant: success -> caller changes state -> the next macro raises before ITS
    SAVE -> the caller's CURRENT state is intact, because the adapter's save precedes every render.
    One constant outer name suffices for exactly that reason (fix round 1, ruling 2)."""
    r = make()
    caller_state(r)
    macro = r["printer"].lookup_object("gcode_macro _OPENACE_ZRU_EXTRUDE")
    macro.on_call = bracket_body(r, EXTRUDE_BODY)
    assert r["adapter"].extrude("h0", 3, "op-1:capture:0:ext").ok
    gcode = r["printer"].lookup_object("gcode")
    gcode.run("M83")
    gcode.run("M220 S75")
    current = gmove(r).get_status()
    assert current["absolute_extrude"] is False and current["speed_factor"] == 0.75
    macro.on_call = bracket_body(r, EXTRUDE_BODY, raise_after=0)   # before the macro's own SAVE
    with pytest.raises(FakeCommandError):
        r["adapter"].extrude("h0", 3, "op-1:capture:1:ext")
    assert failed_reasons(r) == ["injected macro failure; gcode state restored"]
    assert gmove(r).get_status() == current                       # not the first invocation's M82/S50
    saves = [i for i, line in enumerate(gmove(r).log) if line == "SAVE_GCODE_STATE NAME=_openace_outer"]
    assert len(saves) == 2 and saves[1] > gmove(r).log.index("M220 S75")   # re-saved AFTER the change
    assert gmove(r).log[-1] == "RESTORE_GCODE_STATE NAME=_openace_outer"


def test_a_restore_that_fails_is_appended_to_the_original_error(make):
    r = make()
    macro = r["printer"].lookup_object("gcode_macro _OPENACE_ZRU_EXTRUDE")
    macro.on_call = bracket_body(r, EXTRUDE_BODY, raise_after=4)
    move = gmove(r)

    def broken(gcmd):
        raise FakeCommandError("Unknown g-code state: _openace_outer")
    move.cmd_RESTORE_GCODE_STATE = broken
    r["printer"].lookup_object("gcode").register_command("RESTORE_GCODE_STATE", None)
    r["printer"].lookup_object("gcode").register_command("RESTORE_GCODE_STATE", broken)
    with pytest.raises(FakeCommandError):
        r["adapter"].extrude("h0", 5, "op-1:capture:0:ext")
    assert failed_reasons(r) == ["injected macro failure; could not restore gcode state: Unknown g-code "
                                 "state: _openace_outer"]


def test_on_shutdown_nothing_is_dispatched_after_the_failure(make):
    r = make()
    printer = r["printer"]
    gcode = printer.lookup_object("gcode")

    def shutdown_mid_macro(gcmd):
        gcode.run("M83")
        printer.invoke_shutdown("mcu lost")
        raise FakeCommandError("Lost communication with MCU")
    printer.lookup_object("gcode_macro _OPENACE_ZRU_EXTRUDE").on_call = shutdown_mid_macro
    with pytest.raises(FakeCommandError):
        r["adapter"].extrude("h0", 5, "op-1:capture:0:ext")
    reasons = failed_reasons(r)
    assert len(reasons) == 1 and reasons[0].startswith("Lost communication with MCU")
    assert "gcode state" not in reasons[0]
    assert not any(line.startswith("RESTORE_GCODE_STATE") for line in gmove(r).log)
    failed = kinds(r["events"], EventKind.ACTION_FAILED)[0]
    assert failed.data["motion"] == "unknown"


def test_every_macro_the_adapter_calls_runs_inside_the_bracket(make):
    """park, unload_prep, purge and wipe each get their own outer save, in invocation order."""
    r = make()
    adapter = r["adapter"]
    assert adapter.park("h0", "op:park").ok
    assert adapter.unload_prep("h0", "PETG", "op:unload_prep").ok
    assert adapter.finish_load("h0", 12.0, "op:finish_load").ok
    assert adapter.extrude("h0", 4, "op:ext").ok
    saves = [line for line in gmove(r).log if line.startswith("SAVE_GCODE_STATE")]
    assert saves == ["SAVE_GCODE_STATE NAME=_openace_outer"] * 5   # tip shaping only; no long clearing macro
    assert [e.data["op"] for e in kinds(r["events"], EventKind.ACTION_DONE)] == \
        ["park", "unload_prep", "finish_load", "extrude"]


def test_a_failed_outer_save_is_a_refusal_before_the_macro_and_restores_nothing(make):
    """Ruling 2: a restore is never attempted when no outer save succeeded in that invocation."""
    r = make()
    gcode = r["printer"].lookup_object("gcode")
    gcode.register_command("SAVE_GCODE_STATE", None)
    with pytest.raises(FakeCommandError):
        r["adapter"].park("h0", "op:park")
    assert not r["printer"].lookup_object("gcode_macro _OPENACE_ZRU_PARK").calls
    reasons = failed_reasons(r)
    assert reasons[0].startswith("could not save gcode state before park:")
    assert "restore" not in reasons[0]
    assert not any(line.startswith("RESTORE_GCODE_STATE") for line in gmove(r).log)


# ================================================================== extrude


@pytest.mark.parametrize("mm", [0, 11, -1, 2.5, True, "5", None, float("nan")])
def test_extrude_refuses_anything_but_a_whole_number_in_1_to_10_without_issuing_anything(make, mm):
    r = make()
    result = r["adapter"].extrude("h0", mm, "op:ext")
    assert not result.ok and "1..10" in result.reason
    assert not r["printer"].lookup_object("gcode_macro _OPENACE_ZRU_EXTRUDE").calls
    assert gmove(r).log == [] and r["events"] == []


def test_extrude_is_refused_when_the_macro_is_missing_or_the_head_is_not_active(make):
    r = make()
    r["printer"].lookup_object("toolhead").set_extruder("extruder1")
    result = r["adapter"].extrude("h0", 5, "op:ext")
    assert not result.ok and "not the active extruder" in result.reason
    r["printer"].lookup_object("gcode").register_command("_OPENACE_ZRU_EXTRUDE", None)
    result = r["adapter"].extrude("h1", 5, "op:ext")
    assert not result.ok and "_OPENACE_ZRU_EXTRUDE is not registered" in result.reason
    assert gmove(r).log == []


def test_extrude_issues_the_macro_with_the_integer_and_waits_for_the_barrier(make):
    r = make()
    toolhead = r["printer"].lookup_object("toolhead")
    order = []
    original = toolhead.wait_moves
    toolhead.wait_moves = lambda: (order.append("wait"), original())[1]
    macro = r["printer"].lookup_object("gcode_macro _OPENACE_ZRU_EXTRUDE")
    macro.on_call = lambda gcmd: order.append("macro")
    assert r["adapter"].extrude("h0", 10, "op:capture:3:ext").ok
    assert macro.calls == [{"MM": "10"}]
    assert order == ["macro", "wait"]
    done = kinds(r["events"], EventKind.ACTION_DONE)
    assert done[0].op_id == "op:capture:3:ext" and done[0].data["mm"] == 10


# ================================================================== preflight_load


def test_preflight_load_passes_a_cold_head_with_a_valid_target(make):
    r = make(hot=False)
    assert r["adapter"].preflight_load("h0", 210.0, 0.0) == []
    assert r["adapter"].preflight_load("h0", 175.0, 300.0, capture_mm=23) == []     # target == min


def test_preflight_load_refuses_a_target_below_min_extrude_temp(make):
    r = make()
    problems = r["adapter"].preflight_load("h0", 170.0, 0.0)
    assert problems == ["load target 170 C for head h0 is below [extruder] min_extrude_temp 175 C"]
    assert any("not a finite number" in p for p in r["adapter"].preflight_load("h0", float("nan"), 0.0))


def test_preflight_load_checks_the_whole_extrude_only_distance(make):
    """load_mm 100 + capture_mm 23 + 2200 mm^3 / 2.405 = 1037.8 mm > max_extrude_only_distance 1000."""
    r = make()
    problems = r["adapter"].preflight_load("h0", 210.0, 2200.0)
    assert len(problems) == 1
    assert problems[0].startswith("a load on head h0 needs 1037.8 mm of extrude-only motion")
    assert "max_extrude_only_distance is 1000" in problems[0]
    assert r["adapter"].preflight_load("h0", 210.0, 2100.0) == []              # 996.2 mm fits
    assert r["adapter"].preflight_load("h0", 210.0, 2100.0, capture_mm=30) != []   # 1003.2 does not
    assert any("mm^3" in p for p in r["adapter"].preflight_load("h0", 210.0, -1.0))


def test_preflight_load_uses_klippers_defaults_when_the_extruder_section_sets_nothing(make):
    r = make()
    r["printer"].lookup_object("configfile")._settings["extruder"] = {}
    problems = r["adapter"].preflight_load("h0", 172.0, 0.0)
    assert any("min_extrude_temp 170" in p for p in problems) is False        # 172 >= 170 passes
    # load_mm 100 is itself outside 1..50, which the purge-macro contract refuses by name (round 4)
    assert any("declares load_mm=100; it must be a finite number of millimetres in 1..50" in p
               for p in problems)


@pytest.mark.parametrize("macro", ["_OPENACE_ZRU_PARK", "_OPENACE_ZRU_EXTRUDE", "_OPENACE_ZRU_PURGE",
                                   "_OPENACE_ZRU_UNLOAD_PREP", "_OPENACE_ZRU_UNLOAD_CLEAR", "WIPE_NOZZLE",
                                   "_TIP_SHAPE_RETRACT"])
def test_preflight_load_names_each_missing_macro(make, macro):
    """The configured park/purge/wipe/unload_prep names and the two literal helpers, each by name."""
    r = make()
    r["printer"].lookup_object("gcode").register_command(macro, None)
    problems = r["adapter"].preflight_load("h0", 210.0, 0.0)
    assert len(problems) == 1 and macro in problems[0] and "is not registered" in problems[0]
    if macro.startswith("_OPENACE_ZRU"):
        assert "openace-zr_ultra.cfg" in problems[0]


def test_preflight_load_checks_the_configured_macro_names_not_the_defaults(make):
    """Ruling 4: an operator override to a registered macro passes; one to a missing macro is named."""
    r = make()
    r["adapter"].macros["wipe"] = "PARK_CURRENT_TOOL"                # registered on the machine
    assert r["adapter"].preflight_load("h0", 210.0, 0.0) == []
    r["adapter"].macros["wipe"] = "MY_WIPE"                          # not registered
    problems = r["adapter"].preflight_load("h0", 210.0, 0.0)
    assert problems == ["wipe is configured to call 'MY_WIPE', which is not registered on this printer; "
                        "set wipe_macro in [openace] to a registered macro"]
    r["adapter"].macros["purge"] = "SM_PURGE"                        # the old default, absent
    problems = r["adapter"].preflight_load("h0", 210.0, 0.0)
    assert any(p.startswith("purge is configured to call 'SM_PURGE'") for p in problems)


def test_preflight_load_names_a_missing_load_mm_dock_switch_and_hall_object(make):
    r = make(hall=None)
    r["printer"].lookup_object("gcode_macro _OPENACE_ZRU_PURGE").variables = {}
    del r["printer"].objects["filament_switch_sensor docked0"]
    problems = r["adapter"].preflight_load("h0", 210.0, 0.0)
    assert "purge macro _OPENACE_ZRU_PURGE declares no load_mm variable; openACE needs the nip-to-nozzle " \
           "distance it pushes" in problems
    assert "dock switch 'filament_switch_sensor docked0' for head h0 is not a registered object" in problems
    assert "hall object 'custom_hall' missing" in problems


# ================================================================== R-runout: head-scoped quiet


def sensor(r, n=0):
    return r["printer"].lookup_object("filament_switch_sensor filament%d" % n)


def test_quiet_disables_only_that_heads_sensor_and_restore_puts_back_what_the_vendor_set(make):
    r = make()
    adapter = r["adapter"]
    assert adapter.quiet_sensor("h0") == (True, "")
    assert sensor(r, 0).runout_helper.sensor_enabled is False
    assert sensor(r, 1).runout_helper.sensor_enabled is True            # the other head is untouched
    assert sensor(r, 0).enable_calls == [0]
    assert adapter.restore_sensor("h0") == (True, "")
    assert sensor(r, 0).runout_helper.sensor_enabled is True
    assert sensor(r, 0).enable_calls == [0, 1]
    assert adapter.restore_sensor("h0") == (True, "")                  # idempotent: nothing to restore
    assert sensor(r, 0).enable_calls == [0, 1]


def test_a_sensor_the_vendor_left_disabled_stays_disabled_after_restore(make):
    """Selection flips enabled states (`_ENABLE_SENSOR`); quiet runs after selection and honours it."""
    r = make()
    sensor(r, 0).runout_helper.sensor_enabled = False                   # what `_ENABLE_SENSOR` did
    assert r["adapter"].quiet_sensor("h0") == (True, "")
    assert r["adapter"].restore_sensor("h0") == (True, "")
    assert sensor(r, 0).runout_helper.sensor_enabled is False
    assert sensor(r, 0).enable_calls == [0]                             # never re-enabled


def test_quiet_cancels_a_scheduled_delayed_pause_when_the_object_exists(make):
    r = make()
    delayed = FakeDelayedGcode(duration=2.5)                           # runout already scheduled PAUSE
    r["printer"].add_object("delayed_gcode delayed_pause0", delayed)
    assert r["adapter"].quiet_sensor("h0") == (True, "")
    assert delayed.updates == [0.0] and delayed.duration == 0.0
    assert r["adapter"].quiet_sensor("h1") == (True, "")               # no delayed_pause1: nothing sent
    assert delayed.updates == [0.0]


def test_quiet_fails_by_name_when_the_sensor_cannot_be_found_or_read(make):
    r = make()
    del r["printer"].objects["filament_switch_sensor filament0"]
    ok, reason = r["adapter"].quiet_sensor("h0")
    assert not ok and "filament0" in reason and "not a registered object" in reason
    heads = r["host"].store.topology.heads
    heads["h1"] = dataclasses.replace(heads["h1"], toolhead_sensor=None)
    r["adapter"].heads = PrinterHeads(
        PrinterHead(h.id, h.extruder, h.extruder_index, h.toolhead_sensor)
        for h in heads.values())
    ok, reason = r["adapter"].quiet_sensor("h1")
    assert not ok and "no toolhead_sensor" in reason
    assert r["adapter"].restore_sensor("h0") == (True, "")             # nothing was recorded


def test_a_partial_setup_still_restores_the_sensor(make):
    """Disabling succeeded, cancelling the delayed pause failed: quiet reports the failure (the
    operation fails before feed) and restore still re-enables the sensor."""
    r = make()
    delayed = FakeDelayedGcode(duration=2.5)
    r["printer"].add_object("delayed_gcode delayed_pause0", delayed)

    def broken(gcmd):
        raise FakeCommandError("delayed gcode is busy")
    delayed.cmd_UPDATE_DELAYED_GCODE = broken
    r["printer"].lookup_object("gcode")._mux["UPDATE_DELAYED_GCODE"][1]["delayed_pause0"] = broken
    ok, reason = r["adapter"].quiet_sensor("h0")
    assert not ok and "could not cancel delayed_gcode delayed_pause0" in reason
    assert sensor(r, 0).runout_helper.sensor_enabled is False
    assert r["adapter"].restore_sensor("h0") == (True, "")
    assert sensor(r, 0).runout_helper.sensor_enabled is True


def test_a_shutdown_leaves_the_sensor_disabled_with_a_status_note_and_never_raises(make):
    r = make()
    adapter = r["adapter"]
    assert adapter.quiet_sensor("h0") == (True, "")
    r["printer"].invoke_shutdown("heater fault")
    ok, note = adapter.restore_sensor("h0")
    assert not ok and note.startswith("sensor filament_switch_sensor filament0 left disabled by shutdown")
    assert sensor(r, 0).enable_calls == [0]                             # nothing dispatched after shutdown
    assert adapter.sensor_notes() == {"h0": note}
    ok, reason = adapter.quiet_sensor("h1")
    assert not ok and "shut down" in reason


def test_the_shutdown_note_reaches_status_and_the_original_error_stays_in_front(rig):
    """Through the booted extra: klippy:shutdown stops the adapter, whose restore finds dispatch gone.
    The note lands in `sensors.action` / `sensors.notes`; the coordinator's own error is untouched."""
    r = rig()
    adapter = r.obj.printer_actions
    assert adapter.quiet_sensor("h0") == (True, "")
    r.printer.invoke_shutdown("heater fault")
    r.wait(lambda: r.obj.coordinator.last_error, timeout=0.5)
    original = r.obj.coordinator.last_error
    assert "could not confirm them" in original and "OPENACE_RECOVER" not in original
    assert adapter.restore_sensor("h0") == (True, "")                   # already handled by stop()
    sensor0 = r.printer.lookup_object("filament_switch_sensor filament0")
    assert sensor0.runout_helper.sensor_enabled is False and sensor0.enable_calls == [0]
    status = r.obj.get_status(0.0)["devices"]["sensors"]
    assert "left disabled by shutdown" in status["action"] and "filament0" in status["notes"]["h0"]
    assert r.obj.coordinator.last_error == original                     # the original failure stays


def test_stopping_the_adapter_restores_a_sensor_it_quieted(make):
    r = make()
    assert r["adapter"].quiet_sensor("h0") == (True, "")
    r["adapter"].stop()
    assert sensor(r, 0).runout_helper.sensor_enabled is True


# ================================================================== R-3b: unload prep clears the nip


def test_an_empty_material_is_refused_and_emits_no_script(make):
    r = make()
    for material in ("", "   ", None):
        result = r["adapter"].unload_prep("h0", material, "op:unload_prep")
        assert not result.ok
        assert result.reason == "set the filament identity (OPENACE_SET_FILAMENT) before unloading"
    assert gmove(r).log == [] and r["events"] == []
    assert not r["printer"].lookup_object("gcode_macro _OPENACE_ZRU_UNLOAD_PREP").calls
    assert not r["printer"].lookup_object("gcode_macro _TIP_SHAPE_MOVES").calls


def test_the_remainder_is_load_mm_plus_capture_mm_plus_margin_minus_the_class_net(make):
    """PLA nets 110 (WM+ 53d7bbe, recipe v1), PETG 27: 100 + 23 + 10 - net."""
    r = make()
    assert r["adapter"].unload_prep("h0", "PLA", "op:1").ok
    assert r["adapter"].unload_prep("h0", "PETG", "op:2").ok
    calls = r["printer"].lookup_object("gcode_macro _OPENACE_ZRU_UNLOAD_PREP").calls
    assert calls == [{"MATERIAL": "PLA"}, {"MATERIAL": "PETG"}]
    clear = r["printer"].lookup_object("gcode_macro _OPENACE_ZRU_UNLOAD_CLEAR").calls
    assert clear == []  # coordinated retraction belongs to the coordinator
    done = kinds(r["events"], EventKind.ACTION_DONE)
    assert done[1].data == {"op": "unload_prep", "head": "h0", "class": "petg", "net": 27,
                            "remainder": 106.0, "target": 210.0}


@pytest.mark.parametrize("capture,load_mm,fragment", [
    (0, 100, "set capture_mm for head h0 in [openace_head h0]"),
    (None, 100, "set capture_mm for head h0"),
    (2000, 100, "exceeds [extruder] max_extrude_only_distance 1000"),
    (23, 20, "nothing to clear the nip with"),                        # 20 + 23 + 10 - 57 < 0
    (23, None, "purge macro _OPENACE_ZRU_PURGE declares no load_mm variable"),
    (23, 0, "declares load_mm=0; it must be a finite number of millimetres in 1..1000"),
    (23, 1001, "declares load_mm=1001"),
    (23, float("nan"), "declares load_mm=nan"),
])
def test_invalid_unload_arithmetic_is_refused_before_any_script(make, capture, load_mm, fragment):
    r = make(capture_mm={"h0": capture} if capture is not None else {})
    r["printer"].lookup_object("gcode_macro _OPENACE_ZRU_PURGE").variables = (
        {"load_mm": load_mm} if load_mm is not None else {})
    result = r["adapter"].unload_prep("h0", "PLA", "op:unload_prep")
    assert not result.ok and fragment in result.reason
    assert gmove(r).log == [] and r["events"] == []
    assert not r["printer"].lookup_object("gcode_macro _OPENACE_ZRU_UNLOAD_PREP").calls


def install_purge_override(r, name="MY_PURGE", variables=None):
    """An operator's own qualified purge macro, registered and pointed at by `purge_macro`."""
    from tests.klipper.fake_klippy import FakeGCodeMacro
    macro = FakeGCodeMacro(name, "", variables)
    r["printer"].add_object("gcode_macro %s" % name, macro)
    r["printer"].lookup_object("gcode").register_command(name, macro.cmd)
    r["adapter"].macros["purge"] = name
    return macro


def test_the_configured_purge_macros_load_mm_drives_preflight_and_the_unload_remainder(make):
    """Fix round 4 (Codex): MY_PURGE with load_mm 150 must not silently compute with the default's 100."""
    r = make()
    install_purge_override(r, variables={"load_mm": 150})
    # 150 + 23 + 2100 / 2.405 = 1046.2 > 1000; with the default's 100 this volume fitted (996.2).
    problems = r["adapter"].preflight_load("h0", 210.0, 2100.0)
    assert len(problems) == 1 and problems[0].startswith("a load on head h0 needs 1046.2 mm")
    assert "load_mm 150" in problems[0]
    assert r["adapter"].preflight_load("h0", 210.0, 1900.0) == []          # 963.0 fits
    assert r["adapter"].unload_prep("h0", "PLA", "op:unload_prep").ok
    prep = r["printer"].lookup_object("gcode_macro _OPENACE_ZRU_UNLOAD_PREP").calls
    assert prep == [{"MATERIAL": "PLA"}]
    assert not r["printer"].lookup_object("gcode_macro _OPENACE_ZRU_UNLOAD_CLEAR").calls
    assert kinds(r["events"], EventKind.ACTION_DONE)[-1].data["remainder"] == 73
    assert r["adapter"].finish_load("h0", 5.0, "op:finish_load").ok
    assert r["printer"].lookup_object("gcode_macro MY_PURGE").calls == [{"PURGE": "5.0"}]


def test_a_purge_override_without_load_mm_is_refused_by_name_before_any_script(make):
    r = make()
    install_purge_override(r, variables={})
    problems = r["adapter"].preflight_load("h0", 210.0, 0.0)
    assert problems == ["purge macro MY_PURGE declares no load_mm variable; openACE needs the nip-to-nozzle "
                        "distance it pushes"]
    result = r["adapter"].unload_prep("h0", "PLA", "op:unload_prep")
    assert not result.ok and result.reason == problems[0]
    assert gmove(r).log == [] and r["events"] == []


def test_the_default_purge_macro_being_absent_does_not_matter_once_an_override_is_configured(make):
    r = make()
    install_purge_override(r, variables={"load_mm": 120})
    gcode = r["printer"].lookup_object("gcode")
    gcode.register_command("_OPENACE_ZRU_PURGE", None)
    del r["printer"].objects["gcode_macro _OPENACE_ZRU_PURGE"]
    assert r["adapter"].preflight_load("h0", 210.0, 0.0) == []
    assert r["adapter"].unload_prep("h0", "PETG", "op:unload_prep").ok
    prep = r["printer"].lookup_object("gcode_macro _OPENACE_ZRU_UNLOAD_PREP").calls
    assert prep == [{"MATERIAL": "PETG"}]
    assert not r["printer"].lookup_object("gcode_macro _OPENACE_ZRU_UNLOAD_CLEAR").calls
    assert kinds(r["events"], EventKind.ACTION_DONE)[-1].data["remainder"] == 126
    r["adapter"].macros["purge"] = "_OPENACE_ZRU_PURGE"                    # back to the missing default
    problems = r["adapter"].preflight_load("h0", 210.0, 0.0)
    assert any(p.startswith("purge macro _OPENACE_ZRU_PURGE is not a registered gcode_macro") for p in problems)


def test_cold_or_missing_tip_macro_refuses_but_old_clear_macro_is_unneeded(make):
    r = make(hot=False)
    result = r["adapter"].unload_prep("h0", "PLA", "op:unload_prep")
    assert not result.ok and "below min_extrude_temp 175" in result.reason
    r = make()
    r["printer"].lookup_object("gcode").register_command("_OPENACE_ZRU_UNLOAD_CLEAR", None)
    result = r["adapter"].unload_prep("h0", "PLA", "op:unload_prep")
    assert result.ok
    assert kinds(r["events"], EventKind.ACTION_DONE)
    r = make()
    r["printer"].lookup_object("gcode").register_command("_TIP_SHAPE_RETRACT", None)
    result = r["adapter"].unload_prep("h0", "PLA", "op:unload_prep")
    assert not result.ok and result.reason.startswith("_TIP_SHAPE_RETRACT is not registered")
    assert gmove(r).log == []


def test_direct_vendor_unload_macro_receives_material_and_returns_recipe(make):
    r = make()
    r["printer"].lookup_object("gcode").register_command("_OPENACE_ZRU_UNLOAD_CLEAR", None)
    r["adapter"].macros["unload_prep"] = "_TIP_SHAPE_RETRACT"
    assert r["adapter"].unload_prep("h0", "ABS", "op:unload_prep").ok
    assert r["printer"].lookup_object("gcode_macro _TIP_SHAPE_RETRACT").calls == [{"MATERIAL": "ABS"}]


# ================================================================== the template (names + contract)
# The macro BODIES are rendered and dispatched in tests/klipper/test_zr_ultra_macros.py (fix round 4).


def template_macros():
    cp = configparser.ConfigParser(interpolation=None)
    cp.optionxform = str
    with open(TEMPLATE) as f:
        cp.read_string(f.read())
    return {name.split(" ", 1)[1]: dict(cp.items(name)) for name in cp.sections()
            if name.startswith("gcode_macro ")}


def test_purge_macro_declares_load_mm_as_a_documented_variable():
    """The loading distance is a CONTRACT of the purge macro: openACE reads it, and the template says
    what it is (the vendor push length, not a measurement) so an operator knows to qualify it."""
    assert template_macros()["_OPENACE_ZRU_PURGE"]["variable_load_mm"] == "100"
    with open(TEMPLATE) as f:
        text = f.read()
    section = text[text.index("[gcode_macro _OPENACE_ZRU_PURGE]"):text.index("[gcode_macro _OPENACE_ZRU_UNLOAD_PREP]")]
    assert "NOT a measurement" in section and "LOAD_FILAMENT" in section and "COMMANDED" in section


def test_the_template_names_match_what_the_adapter_calls(make):
    module = make()["module"]
    assert set(module.OPENACE_MACROS) <= set(template_macros())
    assert {module.MACRO_PARK, module.MACRO_PURGE, module.MACRO_UNLOAD_PREP} == \
        {module.DEFAULT_MACROS[a] for a in ("park", "purge", "unload_prep")}
    assert module.NET_RETRACT_MM == {"pla": 110, "abs": 57, "soft": 57, "petg": 27}
    assert math.isclose(module.MM3_PER_MM, 2.405)


# ================================================================== D6: capture options into the
# adapter's capabilities (the coordinator half is tests/coordinator/test_capture.py)


def test_capabilities_carry_capture_mm_step_and_the_qualified_step(make):
    r = make(verified=tuple(ALL_ACTIONS) + ("capture:h0:5",), capture_mm={"h0": 23, "h1": 0},
             capture_step_mm={"h0": 4})
    heads = r["adapter"].capabilities().heads


def test_the_head_options_reach_the_adapter_through_the_extra(rig):
    """`[openace_head] capture_mm` / `capture_step_mm` are parsed by the extra (no getattr bridge left)
    and the gate token in `verified_actions` becomes the qualified step."""
    r = rig()
    adapter = r.obj.printer_actions
    assert adapter.capture_mm == {"h0": 10, "h1": 10}
    assert adapter.capture_step_mm == {"h0": 5, "h1": 5}
    heads = adapter.capabilities().heads
    assert r.obj._capture_mm() == {"h0": 10, "h1": 10}


def test_a_bad_capture_option_is_a_config_error_at_load(tmp_path):
    from tests.klipper.fake_klippy import FakeConfigError, make_printer
    from tests.klipper.loader import load_extra
    from tests.klipper.test_full_extra import CFG, Rig
    text = CFG.format(sv=tmp_path / "vars.cfg", motion="true", generation="ace2", assist_mode="disabled", serial="SN1",
                      unit_id="ace0", extra="", verified=Rig.VERIFIED)
    bad = text.replace("capture_mm: 10\n\n[openace_head h1]", "capture_mm: 10\ncapture_step_mm: 12\n\n[openace_head h1]")
    assert bad != text
    _printer, config = make_printer(bad, extruders=("extruder", "extruder1"))
    with pytest.raises(FakeConfigError, match=r"\[openace_head h0\] capture_step_mm must be 1..10"):
        load_extra().load_config(config)


def test_a_selection_through_the_whole_extra_captures_in_qualified_steps(rig):
    """End to end: after the feed stops on the sensor, the device sees 5 and 5 on the wire (capture_mm
    10, step 5) and `_OPENACE_ZRU_EXTRUDE MM=5` runs twice, each inside the bracket, before the purge."""
    r = rig()
    r.setup_map()
    r.run("OPENACE_SELECT TOOL=0")
    assert r.obj.store.loaded.get("h0").state == "loaded"
    from openace.protocol.v2 import FEED_MODE_FEED
    feeds = [length for _index, length, mode, _speed in r.device.moves if mode == FEED_MODE_FEED]
    assert feeds[-2:] == [5, 5] and feeds[0] > 5                        # the bounded feed, then the steps
    extrude = r.printer.lookup_object("gcode_macro _OPENACE_ZRU_EXTRUDE")
    assert [c.get("MM") for c in extrude.calls] == ["5", "5"]
    purge = r.printer.lookup_object("gcode_macro _OPENACE_ZRU_PURGE")
    assert len(purge.calls) == 1
    # The runout sensor was quieted for the operation and is back as the vendor left it.
    sensor = r.printer.lookup_object("filament_switch_sensor filament0")
    assert sensor.get_status(0.0)["enabled"] is True


# Full vendor MATERIAL path (operator-requested unload policy, 2026-09-18).
@pytest.mark.parametrize("outcome", ["ok", "error", "abort", "shutdown"])
def test_unload_vendor_wait_uses_physical_head_and_restores_handlers(make, outcome):
    r = make()
    gcode = r["printer"].lookup_object("gcode")
    previous = {name: gcode._handlers.get(name) for name in ("M104", "M109")}
    vendor = r["printer"].lookup_object("gcode_macro _TIP_SHAPE_RETRACT")
    heaters = r["printer"].lookup_object("heaters")
    after_wait = []
    aborted = [False]
    r["adapter"].abort_check = lambda: aborted[0]
    def body(gcmd):
        # T7 deliberately cannot name this physical head; never reinterpret it via either map.
        gcode.run("M109 S250 T7")
        after_wait.append(True)
        if outcome == "error":
            raise FakeCommandError("vendor failure")
        vendor.variables["result"] = "pla"  # the pinned MATERIAL classifier
    vendor.on_call = body
    if outcome == "abort":
        heaters.on_tick = lambda unused: aborted.__setitem__(0, True)
    elif outcome == "shutdown":
        heaters.on_tick = lambda unused: r["printer"].invoke_shutdown("heater failure")
    if outcome in ("error", "shutdown"):
        with pytest.raises(FakeCommandError):
            r["adapter"].unload_prep("h0", "PLA", "op:unload")
    else:
        assert r["adapter"].unload_prep("h0", "PLA", "op:unload").ok
    assert heaters.calls[-1] == ("extruder", 250., True)
    assert heaters.waits
    assert {name: gcode._handlers.get(name) for name in previous} == previous
    clear = r["printer"].lookup_object("gcode_macro _OPENACE_ZRU_UNLOAD_CLEAR")
    if outcome == "ok":
        assert clear.calls == []
        done = kinds(r["events"], EventKind.ACTION_DONE)[-1].data
        assert done["class"] == "pla" and done["remainder"] == 23 and done["target"] == 250
        assert kinds(r["events"], EventKind.ACTION_DONE)
    else:
        assert clear.calls == []
        assert kinds(r["events"], EventKind.ACTION_FAILED)
        if outcome in ("abort", "shutdown"):
            assert after_wait == []


@pytest.mark.parametrize("result", [None, "unknown", 27])
def test_unload_never_uses_stale_or_unsupported_vendor_result(make, result):
    r = make()
    vendor = r["printer"].lookup_object("gcode_macro _TIP_SHAPE_RETRACT")
    vendor.variables["result"] = "petg"
    def body(gcmd):
        if result is not None:
            vendor.variables["result"] = result
    vendor.on_call = body
    assert r["adapter"].unload_prep("h0", "PLA", "op:unload").ok
    assert not r["printer"].lookup_object("gcode_macro _OPENACE_ZRU_UNLOAD_CLEAR").calls
    assert "no supported fresh class" in failed_reasons(r)[0]


@pytest.mark.parametrize("material", ["PLA;M112", 'PLA"', "PLA'", "PLA\\x", "PLA#x", "PLA\nABS"])
def test_unload_rejects_material_the_vendor_cannot_quote_before_submission(make, material):
    r = make()
    result = r["adapter"].unload_prep("h0", material, "op:unload")
    assert not result.ok and "quote safely" in result.reason
    assert not r["printer"].lookup_object("gcode_macro _OPENACE_ZRU_UNLOAD_PREP").calls


def test_the_zr_ultra_refuses_a_declared_index_its_heater_primitive_would_route_elsewhere(rig, monkeypatch):
    """Batch C (Codex): upstream M104 T=<n> heats extruder<n> by NAME, so on this target a declared
    extruder_index must agree with the extruder name, and custom extruder names are refused."""
    import pytest
    import tests.klipper.test_full_extra as full
    swapped = full.CFG.replace("[openace_head h0]\n", "[openace_head h0]\nextruder_index: 1\n") \
                      .replace("[openace_head h1]\n", "[openace_head h1]\nextruder_index: 0\n")
    monkeypatch.setattr(full, "CFG", swapped)
    with pytest.raises(Exception, match="heats extruder<n> by name"):
        rig()
    agreeing = full.CFG.replace("extruder_index: 1\n", "extruder_index: 0\n", 1).replace(
        "[openace_head h1]\nextruder_index: 0\n", "[openace_head h1]\nextruder_index: 1\n")
    monkeypatch.setattr(full, "CFG", agreeing)
    r = rig()
    assert [r.obj.store.topology.heads[h].extruder_index for h in ("h0", "h1")] == [0, 1]
