import pytest
from tests.klipper.fake_klippy import FakeCommandError
from tests.klipper.test_openace_load import boot
from tests.klipper.tool_helpers import define_tools, heads_of


def test_map_and_status_dump(tmp_path):
    printer, obj = boot(tmp_path)
    gcode = printer.lookup_object("gcode")
    gcode.run("OPENACE_MAP_TOOL TOOL=0 HEAD=h0 UNIT=ace0 SLOT=0")      # a tool IS the route
    gcode.run("OPENACE_MAP_TOOL TOOL=1 HEAD=h0 UNIT=ace0 SLOT=1")
    gcode.run("OPENACE_SET_FILAMENT HEAD=h0 UNIT=ace0 SLOT=0 MATERIAL=PLA COLOR=ff0000 TEMP=210 BED=60")
    gcode.run("OPENACE_STATUS")
    dump = "\n".join(gcode.responses)
    assert "A1" in dump and "persistence: ok" in dump      # labels, never ids (console relabel, int-23)
    assert "ace0:0" not in dump
    st = obj.get_status(0.0)
    assert st["inventory"]["ace0:0"]["color"] == "#FF0000" and st["config_revision"] == 3


def test_errors_name_the_invariant(tmp_path):
    """2026-09-24: mapping a tool DECLARES its route, so "not wired" is no longer an error. The one
    structural rule left is that an ACE slot cannot fork: one slot, one head. Several slots may merge
    into one head through the hub, which is not a violation."""
    printer, obj = boot(tmp_path)
    gcode = printer.lookup_object("gcode")
    with pytest.raises(FakeCommandError, match="out of range"):
        gcode.run("OPENACE_MAP_TOOL TOOL=0 HEAD=h0 UNIT=ace0 SLOT=9")
    assert obj.get_status(0.0)["config_revision"] == 0
    gcode.run("OPENACE_MAP_TOOL TOOL=0 HEAD=h0 UNIT=ace0 SLOT=0")      # declares ace0:0 -> h0
    gcode.run("OPENACE_MAP_TOOL TOOL=1 HEAD=h0 UNIT=ace0 SLOT=1")      # a second slot merging: fine
    with pytest.raises(FakeCommandError, match="cannot feed both"):
        gcode.run("OPENACE_MAP_TOOL TOOL=2 HEAD=h1 UNIT=ace0 SLOT=0")  # the same slot forking: refused
    assert obj.get_status(0.0)["config_revision"] == 2


def test_map_tool_rejects_an_inconsistent_unit_slot_combination(tmp_path):
    """Before this, OPENACE_MAP_TOOL with UNIT but no SLOT reached `Destination.__str__`'s `%d` and raised
    a bare TypeError instead of a named error; SLOT without UNIT was silently accepted (SLOT ignored)."""
    printer, obj = boot(tmp_path)
    gcode = printer.lookup_object("gcode")
    with pytest.raises(FakeCommandError, match="SLOT"):
        gcode.run("OPENACE_MAP_TOOL TOOL=0 HEAD=h0 UNIT=ace0")            # UNIT without SLOT
    with pytest.raises(FakeCommandError, match="SLOT"):
        gcode.run("OPENACE_MAP_TOOL TOOL=0 HEAD=h0 SLOT=0")               # SLOT without UNIT
    with pytest.raises(FakeCommandError, match="SLOT"):
        gcode.run("OPENACE_MAP_TOOL TOOL=0 HEAD=h0 UNIT=ace0 SLOT=abc")   # non-integer SLOT
    assert obj.get_status(0.0)["config_revision"] == 0                    # nothing committed


def test_set_filament_rejects_an_inconsistent_unit_slot_combination(tmp_path):
    printer, obj = boot(tmp_path)
    gcode = printer.lookup_object("gcode")
    with pytest.raises(FakeCommandError, match="SLOT"):
        gcode.run("OPENACE_SET_FILAMENT HEAD=h0 UNIT=ace0 MATERIAL=PLA COLOR=ff0000 TEMP=210")
    with pytest.raises(FakeCommandError, match="SLOT"):
        gcode.run("OPENACE_SET_FILAMENT HEAD=h0 SLOT=0 MATERIAL=PLA COLOR=ff0000 TEMP=210")
    with pytest.raises(FakeCommandError, match="SLOT"):
        gcode.run("OPENACE_SET_FILAMENT HEAD=h0 UNIT=ace0 SLOT=abc MATERIAL=PLA COLOR=ff0000 TEMP=210")
    assert obj.get_status(0.0)["config_revision"] == 0                    # nothing committed


def test_a_failed_save_leaves_state_and_revision_untouched(tmp_path):
    printer, obj = boot(tmp_path)
    gcode = printer.lookup_object("gcode")
    before = obj.get_status(0.0)
    printer.lookup_object("save_variables").fail_next = "No space left on device"
    with pytest.raises(FakeCommandError, match="persist failed"):
        gcode.run("OPENACE_MAP_TOOL TOOL=0 HEAD=h0 UNIT=ace0 SLOT=0")
    after = obj.get_status(0.0)
    assert after["config_revision"] == before["config_revision"]
    assert after["default_tool_map"] == before["default_tool_map"] == {}
    assert after["destinations"] == [], "a failed save left a route behind"
    gcode.run("OPENACE_MAP_TOOL TOOL=0 HEAD=h0 UNIT=ace0 SLOT=0")  # the same edit succeeds once the cause is gone
    assert obj.get_status(0.0)["config_revision"] == before["config_revision"] + 1


def test_rename_and_routes_follow_the_tools(tmp_path):
    """2026-09-24: a tool IS the route, so a route exists exactly as long as some tool uses it.
    There is nothing left to unwire: unmapping the last tool on a route removes the route."""
    printer, obj = boot(tmp_path)
    gcode = printer.lookup_object("gcode")
    gcode.run("OPENACE_MAP_TOOL TOOL=0 HEAD=h0 UNIT=ace0 SLOT=0")
    gcode.run("OPENACE_MAP_TOOL TOOL=1 HEAD=h1")
    gcode.run('OPENACE_RENAME_UNIT UNIT=ace0 NAME="Left ACE"')
    assert obj.get_status(0.0)["units"][0]["name"] == "Left ACE"
    assert {"head": "h0", "unit": "ace0", "slot": 0} in obj.get_status(0.0)["destinations"]
    gcode.run("OPENACE_UNMAP_TOOL TOOL=0")
    gcode.run("OPENACE_UNMAP_TOOL TOOL=1")
    assert obj.get_status(0.0)["destinations"] == []
    # the slot is still real inventory, just no longer routed anywhere
    assert any(u["unit"] == "ace0" and u["slot"] == 0 for u in obj.get_status(0.0)["unrouted_slots"])


def test_d22_rewiring_preserves_explicit_filament_profile(tmp_path):
    """Control: configuration edits alone do not explain the missing slot-3 profile."""
    printer, obj = boot(tmp_path)
    gcode = printer.lookup_object("gcode")
    gcode.run("OPENACE_SET_FILAMENT HEAD=h0 UNIT=ace0 SLOT=3 MATERIAL=PLA TEMP=220")
    gcode.run("OPENACE_MAP_TOOL TOOL=0 HEAD=h0 UNIT=ace0 SLOT=3")
    before = obj.store.identities["ace0:3"]
    gcode.run("OPENACE_UNMAP_TOOL TOOL=0")                   # the route goes ...
    gcode.run("OPENACE_MAP_TOOL TOOL=0 HEAD=h0 UNIT=ace0 SLOT=3")   # ... and comes back
    # identity belongs to the SOURCE, so routing it away and back never touches what is in it
    assert obj.store.identities["ace0:3"] == before


def test_set_filament_builds_the_name_from_its_parts(tmp_path):
    """Operator, 2026-09-24: names follow <maker> <line> <material> <colour>, from parts kept apart
    (as SpoolmanDB keeps manufacturer, product name and material apart)."""
    printer, obj = boot(tmp_path)
    gcode = printer.lookup_object("gcode")
    gcode.run("OPENACE_MAP_TOOL TOOL=0 HEAD=h0 UNIT=ace0 SLOT=0")
    gcode.run("OPENACE_SET_FILAMENT HEAD=h0 UNIT=ace0 SLOT=0 MATERIAL=PLA COLOR=00ff00 TEMP=210 "
              "VENDOR=Sunlu LINE=Basic COLOR_NAME=Green")
    ident = obj.get_status(0.0)["inventory"]["ace0:0"]
    assert ident["name"] == "Sunlu Basic PLA Green"
    assert (ident["vendor"], ident["line"], ident["color_name"]) == ("Sunlu", "Basic", "Green")
    gcode.run("SET_MATERIAL LANE=openace_tool_0 MATERIAL=PETG")          # a later patch keeps the parts
    assert obj.get_status(0.0)["inventory"]["ace0:0"]["name"] == "Sunlu Basic PETG Green"
    with pytest.raises(FakeCommandError, match="not both"):
        gcode.run("OPENACE_SET_FILAMENT HEAD=h0 UNIT=ace0 SLOT=0 MATERIAL=PLA COLOR=00ff00 TEMP=210 "
                  "VENDOR=Sunlu NAME=Whatever")


def test_name_parts_survive_a_restart_and_stay_out_of_documents_that_do_not_use_them():
    from openace.model.loaded import FilamentIdentity
    from openace.model.persistence import RuntimeState, from_document, to_document
    parts = FilamentIdentity("PLA", "#00FF00", 210, 60, vendor="Sunlu", line="Basic", color_name="Green")
    plain = FilamentIdentity("PLA", "#FF69B4", 220, 0, "Pink_PLA")
    doc = to_document(RuntimeState(identities={"ace0:0": parts, "ace0:3": plain}))
    assert doc["identities"]["ace0:0"]["vendor"] == "Sunlu"
    assert "vendor" not in doc["identities"]["ace0:3"]                  # an older build sees nothing new
    back = from_document(doc).identities
    assert back["ace0:0"] == parts and back["ace0:3"] == plain
