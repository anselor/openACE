import pytest
from tests.klipper.fake_klippy import FakeCommandError
from tests.klipper.test_openace_load import boot


def test_wire_map_and_status_dump(tmp_path):
    printer, obj = boot(tmp_path)
    gcode = printer.lookup_object("gcode")
    gcode.run("OPENACE_WIRE HEAD=h0 UNIT=ace0 SLOTS=0,1")
    gcode.run("OPENACE_MAP_DEFAULT LAYOUT=head_major")
    gcode.run("OPENACE_SET_FILAMENT HEAD=h0 UNIT=ace0 SLOT=0 MATERIAL=PLA COLOR=ff0000 TEMP=210 BED=60")
    gcode.run("OPENACE_STATUS")
    dump = "\n".join(gcode.responses)
    assert "ace0:0" in dump and "persistence: ok" in dump
    st = obj.get_status(0.0)
    assert st["inventory"]["ace0:0"]["color"] == "#FF0000" and st["config_revision"] == 3


def test_errors_name_the_invariant(tmp_path):
    printer, obj = boot(tmp_path)
    gcode = printer.lookup_object("gcode")
    with pytest.raises(FakeCommandError, match="out of range"):
        gcode.run("OPENACE_WIRE HEAD=h0 UNIT=ace0 SLOTS=9")
    with pytest.raises(FakeCommandError, match="not wired"):
        gcode.run("OPENACE_MAP_TOOL TOOL=0 HEAD=h0 UNIT=ace0 SLOT=0")
    with pytest.raises(FakeCommandError, match="SLOTS"):
        gcode.run("OPENACE_WIRE HEAD=h0 UNIT=ace0 SLOTS=a,b")
    assert obj.get_status(0.0)["config_revision"] == 0


def test_map_tool_rejects_an_inconsistent_unit_slot_combination(tmp_path):
    """Before this, OPENACE_MAP_TOOL with UNIT but no SLOT reached `Destination.__str__`'s `%d` and raised
    a bare TypeError instead of a named error; SLOT without UNIT was silently accepted (SLOT ignored)."""
    printer, obj = boot(tmp_path)
    gcode = printer.lookup_object("gcode")
    gcode.run("OPENACE_WIRE HEAD=h0 UNIT=ace0 SLOTS=0,1")
    with pytest.raises(FakeCommandError, match="SLOT"):
        gcode.run("OPENACE_MAP_TOOL TOOL=0 HEAD=h0 UNIT=ace0")            # UNIT without SLOT
    with pytest.raises(FakeCommandError, match="SLOT"):
        gcode.run("OPENACE_MAP_TOOL TOOL=0 HEAD=h0 SLOT=0")               # SLOT without UNIT
    with pytest.raises(FakeCommandError, match="SLOT"):
        gcode.run("OPENACE_MAP_TOOL TOOL=0 HEAD=h0 UNIT=ace0 SLOT=abc")   # non-integer SLOT
    assert obj.get_status(0.0)["config_revision"] == 1                    # only the OPENACE_WIRE committed


def test_set_filament_rejects_an_inconsistent_unit_slot_combination(tmp_path):
    printer, obj = boot(tmp_path)
    gcode = printer.lookup_object("gcode")
    gcode.run("OPENACE_WIRE HEAD=h0 UNIT=ace0 SLOTS=0,1")
    with pytest.raises(FakeCommandError, match="SLOT"):
        gcode.run("OPENACE_SET_FILAMENT HEAD=h0 UNIT=ace0 MATERIAL=PLA COLOR=ff0000 TEMP=210")
    with pytest.raises(FakeCommandError, match="SLOT"):
        gcode.run("OPENACE_SET_FILAMENT HEAD=h0 SLOT=0 MATERIAL=PLA COLOR=ff0000 TEMP=210")
    with pytest.raises(FakeCommandError, match="SLOT"):
        gcode.run("OPENACE_SET_FILAMENT HEAD=h0 UNIT=ace0 SLOT=abc MATERIAL=PLA COLOR=ff0000 TEMP=210")
    assert obj.get_status(0.0)["config_revision"] == 1                    # only the OPENACE_WIRE committed


def test_a_failed_save_leaves_state_and_revision_untouched(tmp_path):
    printer, obj = boot(tmp_path)
    gcode = printer.lookup_object("gcode")
    gcode.run("OPENACE_WIRE HEAD=h0 UNIT=ace0 SLOTS=0")
    before = obj.get_status(0.0)
    printer.lookup_object("save_variables").fail_next = "No space left on device"
    with pytest.raises(FakeCommandError, match="persist failed"):
        gcode.run("OPENACE_MAP_DEFAULT")
    after = obj.get_status(0.0)
    assert after["config_revision"] == before["config_revision"]
    assert after["default_tool_map"] == before["default_tool_map"] == {}
    gcode.run("OPENACE_MAP_DEFAULT")                     # the same edit succeeds once the cause is gone
    assert obj.get_status(0.0)["config_revision"] == before["config_revision"] + 1


def test_rename_and_unwire_guard(tmp_path):
    printer, obj = boot(tmp_path)
    gcode = printer.lookup_object("gcode")
    gcode.run("OPENACE_WIRE HEAD=h0 UNIT=ace0 SLOTS=0")
    gcode.run("OPENACE_MAP_DEFAULT")
    gcode.run('OPENACE_RENAME_UNIT UNIT=ace0 NAME="Left ACE"')
    assert obj.get_status(0.0)["units"][0]["name"] == "Left ACE"
    with pytest.raises(FakeCommandError, match="UNMAP"):
        gcode.run("OPENACE_UNWIRE HEAD=h0")
    gcode.run("OPENACE_UNMAP_TOOL TOOL=0")
    gcode.run("OPENACE_UNMAP_TOOL TOOL=1")
    gcode.run("OPENACE_UNWIRE HEAD=h0")
    assert obj.get_status(0.0)["destinations"] == [{"head": "h1", "unit": None, "slot": None}]


def test_d22_rewiring_preserves_explicit_filament_profile(tmp_path):
    """Control: configuration edits alone do not explain the missing slot-3 profile."""
    printer, obj = boot(tmp_path)
    gcode = printer.lookup_object("gcode")
    gcode.run("OPENACE_WIRE HEAD=h0 UNIT=ace0 SLOTS=3")
    gcode.run("OPENACE_SET_FILAMENT HEAD=h0 UNIT=ace0 SLOT=3 MATERIAL=PLA TEMP=220")
    gcode.run("OPENACE_MAP_TOOL TOOL=0 HEAD=h0 UNIT=ace0 SLOT=3")
    before = obj.store.identities["ace0:3"]
    gcode.run("OPENACE_UNMAP_TOOL TOOL=0")
    gcode.run("OPENACE_UNWIRE HEAD=h0")
    gcode.run("OPENACE_WIRE HEAD=h0 UNIT=ace0 SLOTS=3")
    assert obj.store.identities["ace0:3"] == before
