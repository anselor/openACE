"""TIP-01 through the booted extra: openACE shapes its own tips, with or without the screen's macros
(T9, T10), refuses a recipe shape that does not fit a head at start-up (section 2.7), and stops a
running tip shape at the checkpoint between moves (T8, checkpoint part)."""
import pytest

from openace.protocol.v2 import FEED_MODE_FEED, FEED_MODE_ROLLBACK
from tests.klipper.fake_klippy import FakeCommandError
from tests.klipper.klipper_helpers import booted
from tests.klipper.test_full_extra import rig  # noqa: F401
from tests.klipper.test_next_round import assist_arrival
import tests.klipper.test_full_extra as full


def swap(r, before_second=None):
    """T0 (slot 1) then T1 (slot 2) on h0: the second selection unloads slot 1 first."""
    r.device.insert(1, material='PLA')
    assert r.wait(lambda: r.obj.coordinator.units['ace0'].snapshot().slots[1].present is True)
    r.run('OPENACE_SET_FILAMENT HEAD=h0 UNIT=ace0 SLOT=1 MATERIAL=PLA TEMP=210')
    r.obj.coordinator.config.print_active = lambda: True
    sensor = r.printer.lookup_object('filament_switch_sensor filament0')
    assist_arrival(r, sensor)
    original = r.device._start_move
    def motion(fields):
        out = original(fields)
        if r.device.slots[0].state == 'rollback':
            sensor.set(False)
        if r.device.slots[1].state == 'feeding':
            sensor.set(True)
        return out
    r.device._start_move = motion
    r.run('OPENACE_SELECT TOOL=0')
    count = len(r.device.moves)
    if before_second is not None:
        before_second()
    r.run('OPENACE_SELECT TOOL=1')
    return r.device.moves[count:]


def test_t9_the_screens_tip_macro_is_never_called(rig):
    r = booted(rig, extra='[openace_path ace0:0]\npath_clear_mm: 75\n')
    moves = swap(r)
    assert r.printer.lookup_object('gcode_macro _TIP_SHAPE_RETRACT').calls == []
    calls = [c[0] for c in r.obj.printer_actions.calls]
    assert 'tip_heat' in calls and calls.count('tip_segment') == 2       # PLA: two segments
    assert any(x[0] == 1 and x[2] == FEED_MODE_FEED for x in moves)
    assert r.obj.coordinator.loaded.get('h0').destination.slot == 1
    last = r.obj.coordinator.tip_last
    assert last['result'] == 'done' and last['profile'] == 'recipe:pla' and last['net_mm'] == 110


def stock_homing(r):
    """The stock G28 (through the vendor's [homing_override]) homes the axis it is given, and
    `_OPENACE_ZRU_HOME AXIS=<a>` runs it (its rendered body is tested in test_zr_ultra_macros)."""
    toolhead = r.printer.lookup_object("toolhead")
    toolhead.homed_axes = ""
    homes = []
    gcode = r.printer.lookup_object("gcode")
    def g28(gcmd):
        homes.append(gcmd.get_commandline())
        axes = [a.lower() for a in "XYZ" if a in gcmd.get_command_parameters()]
        toolhead.homed_axes = "".join(sorted(set(toolhead.homed_axes) | set(axes)))
    gcode.register_command("G28", g28)
    gcode.register_command("_OPENACE_ZRU_HOME",
                           lambda gcmd: gcode.run("G28 %s" % " ".join(gcmd.get("AXIS"))))
    return homes


def test_t10_a_printer_without_the_screens_macros_unloads_and_swaps(rig, monkeypatch):
    text = full.CFG
    for section in ("[gcode_macro _TIP_SHAPE_RETRACT]", "[gcode_macro _TIP_SHAPE_MOVES]"):
        start = text.index(section)
        end = text.index("[", start + 1)
        text = text[:start] + text[end:]
    assert "_TIP_SHAPE" not in text and "_WMP_" not in text and "wmp_recovery" not in text
    monkeypatch.setattr(full, "CFG", text)
    r = booted(rig, extra='[openace_path ace0:0]\npath_clear_mm: 75\n')
    assert r.obj.printer_actions._load_entry_point_problems('h0') == []
    assert r.obj.printer_actions.preflight_load('h0', 210.0, 0.0) == []
    homes = stock_homing(r)                    # owner, 2026-12-01: an unhomed park homes, stock routine
    moves = swap(r)
    assert homes == ["G28 X Y"]                # once for both axes, never a bare G28
    assert [m[1] for m in moves if m[2] == FEED_MODE_ROLLBACK][-1] == 75
    assert r.obj.coordinator.loaded.get('h0').destination.slot == 1


def test_a_recipe_shape_that_does_not_fit_a_head_is_refused_there_at_start_up(rig, monkeypatch):
    assert "[extruder1]\nmin_extrude_temp: 175\nmax_extrude_only_distance: 1000" in full.CFG
    monkeypatch.setattr(full, "CFG", full.CFG.replace(
        "[extruder1]\nmin_extrude_temp: 175\nmax_extrude_only_distance: 1000",
        "[extruder1]\nmin_extrude_temp: 175\nmax_extrude_only_distance: 1000\n"
        "max_extrude_only_velocity: 50"))
    r = rig()
    refused = r.obj.tip_book.refused
    assert refused[("recipe:pla", "h1")] == ("PLA tip shape not usable on Head 2: move 7 (55 mm/s) is faster "
                                             "than max_extrude_only_velocity 50")
    assert ("recipe:petg", "h1") in refused and ("recipe:abs", "h1") in refused
    assert ("recipe:pla", "h0") not in refused and ("recipe:soft", "h1") not in refused
    assert r.obj.coordinator.tip_book is r.obj.tip_book


def test_t8_the_checkpoint_raises_an_owned_stop_only_while_a_stop_is_pending(rig):
    r = rig()
    c = r.obj.coordinator
    r.run('_OPENACE_TIP_CHECKPOINT')                         # nothing running: nothing happens
    c.tip_stop_pending = lambda: "stopped by the operator"
    with pytest.raises(FakeCommandError, match="openace: stopped") as excinfo:
        r.run('_OPENACE_TIP_CHECKPOINT')
    exc = excinfo.value
    assert isinstance(exc, r.obj.FilamentActionInterrupted)
    assert r.obj.printer_actions.owned_action_fault(exc)    # a stop, never an unowned fault


def test_t13_a_whole_swap_leaves_an_m82_prints_state_as_it_was(rig):
    """Tip shape + unload + load on h0 with the print in absolute E at M221 S95 and M220 S90."""
    r = booted(rig, extra='[openace_path ace0:0]\npath_clear_mm: 75\n')
    move = r.printer.lookup_object('gcode_move')
    seen = {}
    def print_state():
        for line in ("M82", "M221 S95", "M220 S90", "G92 E100", "G1 E105 F1800"):
            r.run(line)
        seen['before'] = move.get_status()
    swap(r, print_state)
    after = move.get_status()
    for key in ("absolute_extrude", "speed_factor", "extrude_factor", "e_gcode"):
        assert after[key] == seen['before'][key], key
    assert r.obj.coordinator.tip_last['result'] == 'done'
