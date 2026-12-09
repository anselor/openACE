"""User text names heads by number, never by id (owner 2026-11-28: "Head 2", never h1).

int-23 (2026-12-09, the owner's hand-fed test on Head 1): the console read "openace: h0 recorded empty (sensor reads
clear)" and "openace: h0 recorded loaded by hand (sensor reads filament)". Every console line a command of openACE's
says, and every line said outside a command, uses labels; a command argument (`HEAD=h2`) keeps the id a person types.
"""
import re

import pytest

from openace.model.topology import Destination
from tests.klipper.test_full_extra import rig  # noqa: F401  (fixture)
from tests.klipper.test_zero_unit_runtime import manual_printer  # noqa: F401  (fixture)

RAW_HEAD = re.compile(r"(?<![=\w])h[0-3](?![\w=])")


def said(r, start=0):
    return [str(m) for m in r.gcode.responses[start:]]


def no_raw_head(lines):
    bad = [line for line in lines if RAW_HEAD.search(line)]
    assert not bad, bad


def test_unloaded_direct_says_head_3_recorded_empty(manual_printer):  # noqa: F811
    r = manual_printer()
    r.prepare_heads()
    r.printer.lookup_object("filament_switch_sensor filament2").set(False)
    start = len(r.gcode.responses)
    r.run("OPENACE_UNLOADED_DIRECT HEAD=h2")
    lines = said(r, start)
    assert "openace: Head 3 recorded empty (sensor reads clear)" in lines, lines
    no_raw_head(lines)


def test_loaded_direct_says_head_3_recorded_loaded_by_hand(manual_printer):  # noqa: F811
    r = manual_printer()
    r.prepare_heads()
    sensor = r.printer.lookup_object("filament_switch_sensor filament2")
    sensor.set(False)
    r.run("OPENACE_UNLOADED_DIRECT HEAD=h2")
    sensor.set(True)
    start = len(r.gcode.responses)
    r.run("OPENACE_LOADED_DIRECT HEAD=h2")
    lines = said(r, start)
    assert "openace: Head 3 recorded loaded by hand (sensor reads filament)" in lines, lines
    no_raw_head(lines)


def test_load_direct_says_the_head_number_and_keeps_the_command_argument(manual_printer):  # noqa: F811
    """OPENACE_LOAD_DIRECT: "Head 3 is parked ... OPENACE_LOAD_DIRECT HEAD=h2 DONE=1", then "Head 3 is loaded ...
    OPENACE_SET_FILAMENT HEAD=h2": the head by number, the command argument as typed."""
    r = manual_printer()
    r.prepare_heads()
    start = len(r.gcode.responses)
    r.run("OPENACE_LOAD_DIRECT HEAD=h2 TEMP=215")
    r.run("OPENACE_LOAD_DIRECT HEAD=h2 DONE=1 PRIME=0")
    lines = said(r, start)
    text = "\n".join(lines)
    assert "openace: Head 3 is parked" in text and "OPENACE_LOAD_DIRECT HEAD=h2 DONE=1" in text, lines
    assert "openace: Head 3 is loaded" in text and "OPENACE_SET_FILAMENT HEAD=h2" in text, lines
    no_raw_head(lines)


def test_a_command_error_names_the_head_by_number(manual_printer):  # noqa: F811
    """(as before: an OPENACE_ command's error is relabelled) "head h2 reads no filament" reads "Head 3"."""
    from tests.klipper.fake_klippy import FakeCommandError
    r = manual_printer()
    r.prepare_heads()
    r.printer.lookup_object("filament_switch_sensor filament2").set(False)
    with pytest.raises(FakeCommandError) as info:
        r.run("OPENACE_LOADED_DIRECT HEAD=h2")
    assert "Head 3" in str(info.value) and not RAW_HEAD.search(str(info.value)), str(info.value)


def test_a_spent_spool_names_the_head_by_number(manual_printer):  # noqa: F811
    """note_spool_spent (said outside any command): "... when it reaches Head 1", never "head h0"."""
    r = manual_printer()
    r.prepare_heads()
    start = len(r.gcode.responses)
    r.obj.note_spool_spent("h0", Destination("h0", "ace0", 0))
    lines = said(r, start)
    assert any("reaches Head 1" in line for line in lines), lines
    no_raw_head(lines)


def test_failed_standby_names_the_head_by_number(manual_printer):  # noqa: F811
    """The heater's failed-selection notes (T commands, M104: not OPENACE_ commands): "Head 1", never h0."""
    r = manual_printer()
    r.prepare_heads()

    class Gcmd:
        def __init__(self):
            self.lines = []

        def respond_info(self, msg, log=True):
            self.lines.append(msg)

        def error(self, msg):
            return RuntimeError(msg)

    host = r.obj
    gcmd = Gcmd()
    saved = host.heater_primitive
    try:
        host.heater_primitive = None
        host.heater.failed_standby(gcmd, "h0", False)

        class Failing:
            def heat_physical(self, *a, **k):
                raise RuntimeError("no heater")
        host.heater_primitive = Failing()
        host.heater.failed_standby(gcmd, "h0", False)
    finally:
        host.heater_primitive = saved
    assert any("left Head 1 temperature unchanged" in line for line in gcmd.lines), gcmd.lines
    assert any("could not apply standby to Head 1" in line for line in gcmd.lines), gcmd.lines
    no_raw_head(gcmd.lines)


def test_idle_standby_failure_names_the_head_by_number(manual_printer):  # noqa: F811
    """The heater's "standby for h0 failed" error after a selection reads "Head 1"."""
    r = manual_printer()
    r.prepare_heads()
    host = r.obj

    class Gcmd:
        def respond_info(self, msg, log=True):
            pass

        def error(self, msg):
            return RuntimeError(msg)

    class Failing:
        def heat_physical(self, *a, **k):
            raise RuntimeError("no heater")
    saved = host.heater_primitive
    try:
        host.heater_primitive = Failing()
        with pytest.raises(RuntimeError) as info:
            host.heater.idle_standby(Gcmd(), None, "h0", False)
    finally:
        host.heater_primitive = saved
    assert "standby for Head 1 failed" in str(info.value), str(info.value)


def test_a_deferred_heat_names_the_busy_head_by_number(manual_printer, monkeypatch):  # noqa: F811
    """M104 T<n> deferred while its head is busy: "(Head 1 busy)", never "(head h0 busy)"."""
    from openace.coordinator.temp_policy import TempAction
    r = manual_printer()
    r.prepare_heads()
    heater_globals = type(r.obj.heater).install.__globals__        # the heater extra's module namespace
    monkeypatch.setitem(heater_globals, "route_temp_command",
                        lambda *a, **k: TempAction("defer", "h0", 200.0, False))
    start = len(r.gcode.responses)
    r.run("M104 T0 S200")
    lines = said(r, start)
    assert any("(Head 1 busy)" in line for line in lines), lines
    no_raw_head(lines)


def test_a_vendor_filament_button_error_names_the_head_by_number(rig):  # noqa: F811
    """The screen's LOAD_FILAMENT T=0 (an openACE-routed vendor command, not OPENACE_): "LOAD_FILAMENT on Head 1:
    say which filament ...", never "on h0"."""
    from tests.klipper.fake_klippy import FakeCommandError
    from tests.klipper.klipper_helpers import booted
    r = booted(rig)
    gcode = r.printer.lookup_object("gcode")
    gcode.register_command("LOAD_FILAMENT", lambda g: None)
    r.obj._take_over_filament_macros()
    with pytest.raises(FakeCommandError) as info:
        r.run("LOAD_FILAMENT T=0")                        # two candidates on h0 (T0, T1): ambiguous
    assert "LOAD_FILAMENT on Head 1" in str(info.value) and not RAW_HEAD.search(str(info.value)), str(info.value)


@pytest.mark.parametrize("line, phrase", [
    ("openace: a new ACE is attached (it would be ACE B).", "a new ACE is attached"),
    ("openace: unit ace0 has no recorded identity, so openACE cannot tell whether the ACE attached on h0 is it",
     "has no recorded identity"),
    ("openace: ace0 and ace1 were saved with the same ACE identity; it stays with ace0",
     "were saved with the same ACE identity"),
])
@pytest.mark.parametrize("raw", [False, True])
def test_wm_plus_contract_prefix_and_identity_phrases_survive_the_relabel(manual_printer, line, phrase, raw):  # noqa: F811
    """WM+ (2026-12-09) reads only the "openace:" prefix (with an optional "!! ") and three identity phrases after
    it. Through the console relabel every command's lines now pass (`_label_responses`), both stay as they are."""
    r = manual_printer()
    got = []

    class Gcmd:
        def respond_info(self, msg, log=True):
            got.append(msg)

        def respond_raw(self, msg):
            got.append(msg)
    gcmd = Gcmd()
    r.obj._label_responses(gcmd)
    if raw:
        gcmd.respond_raw("!! " + line)
        assert got[-1].startswith("!! openace: "), got
    else:
        gcmd.respond_info(line)
        assert got[-1].startswith("openace: "), got
    assert phrase in got[-1], got
    assert "Head 1" in got[-1] if " h0 " in line else True
