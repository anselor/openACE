"""COLOR-01 T6/T8/T12 through the Klipper commands: clear recorded by OPENACE_SET_FILAMENT and AFC
SET_COLOR, shown by openace_editor as #RRGGBB + transparent, and named in help, replies and OPENACE_STATUS."""
import re

from tests.klipper.test_full_extra import rig  # noqa: F401

HEX6 = re.compile(r"^#[0-9A-F]{6}$")


def replies(r, start):
    return r.printer.lookup_object("gcode").responses[start:]


def test_set_filament_records_clear_and_the_reply_uses_the_label(rig):
    r = rig()
    r.setup_map()
    gcode = r.printer.lookup_object("gcode")
    start = len(gcode.responses)
    r.run("OPENACE_SET_FILAMENT UNIT=ace0 SLOT=1 MATERIAL=PLA COLOR=FFFFFF00 TEMP=210 VENDOR=Generic")
    assert r.obj.store.identities["ace0:1"].color == "#FFFFFF00"
    said = " ".join(replies(r, start))
    assert "A2" in said and "= Generic PLA clear 210C" in said and "ace0:1" not in said


def test_afc_set_color_records_clear_and_keeps_the_rest(rig):
    r = rig()
    r.setup_map()
    r.run("OPENACE_SET_FILAMENT UNIT=ace0 SLOT=1 MATERIAL=PETG COLOR=123456 TEMP=240 VENDOR=Acme")
    r.run("SET_COLOR LANE=openace_tool_1 COLOR=ffffff00")
    ident = r.obj.store.identities["ace0:1"]
    assert (ident.color, ident.material, ident.nozzle_temp, ident.vendor) == ("#FFFFFF00", "PETG", 240, "Acme")
    r.run("SET_COLOR LANE=openace_tool_1 COLOR=FFFFFF")
    assert r.obj.store.identities["ace0:1"].color == "#FFFFFF"


def test_openace_editor_shows_clear_as_six_digits_and_a_flag(rig):
    r = rig()
    r.setup_map()
    r.run("OPENACE_SET_FILAMENT UNIT=ace0 SLOT=1 MATERIAL=PLA COLOR=FFFFFF00 TEMP=210")
    status = r.obj.editor_status.get_status()
    slots = status["units"]["ace0"]["slots"]
    assert (slots[1]["filament"]["color"], slots[1]["filament"]["transparent"]) == ("#FFFFFF", True)
    assert slots[0]["filament"]["transparent"] is False
    for slot in slots:
        filament = slot["filament"]
        if filament is not None:
            assert filament["color"] == "" or HEX6.match(filament["color"]), filament
            if filament["color"] == "":
                assert filament["transparent"] is False


def test_help_and_refusals_name_the_clear_form(rig):
    import pytest
    from tests.klipper.fake_klippy import FakeCommandError
    r = rig()
    r.setup_map()
    gcode = r.printer.lookup_object("gcode")
    assert "RRGGBB00" in gcode.help["OPENACE_SET_FILAMENT"]
    assert "RRGGBB00" in gcode.help["SET_COLOR"]
    with pytest.raises(FakeCommandError, match="RRGGBB, or RRGGBB00 for clear filament"):
        r.run("OPENACE_SET_FILAMENT UNIT=ace0 SLOT=1 MATERIAL=PLA COLOR=clear TEMP=210")
    with pytest.raises(FakeCommandError, match="RRGGBB00"):
        r.run("SET_COLOR LANE=openace_tool_1")


def test_openace_status_names_slots_by_label_and_clear_by_name(rig):
    r = rig()
    r.setup_map()
    r.run("OPENACE_SET_FILAMENT UNIT=ace0 SLOT=1 MATERIAL=PLA COLOR=FFFFFF00 TEMP=210")
    gcode = r.printer.lookup_object("gcode")
    start = len(gcode.responses)
    r.run("OPENACE_STATUS")
    text = "\n".join(replies(r, start))
    assert "filament A2: PLA clear 210C" in text, text
    assert "filament ace0:1" not in text
