from tests.binding.test_publisher import MemTransport
from tests.klipper.test_openace_load import CFG, boot
from tests.klipper.tool_helpers import define_tools, heads_of


def boot_with_transport(tmp_path, cfg=CFG, afc=False):
    t = MemTransport()
    objects = [("AFC", object())] if afc else []
    printer, obj = boot(tmp_path, cfg, transport=t, objects=objects)
    return printer, obj, t


def test_publishes_default_map_rows_and_reports_current(tmp_path):
    printer, obj, t = boot_with_transport(tmp_path)
    gcode = printer.lookup_object("gcode")
    # 2026-09-24: a tool IS the route; same tools the removed WIRE + MAP_DEFAULT pair made.
    define_tools(gcode, heads_of(obj), {"h0": [("ace0", 0)]})
    gcode.run("OPENACE_SET_FILAMENT HEAD=h0 UNIT=ace0 SLOT=0 MATERIAL=PLA COLOR=ff0000 TEMP=210 BED=60")
    printer.get_reactor().advance(0.1)
    rows = t.ns["lane_data"]
    afc = {k: rows["openace_tool_0"][k] for k in ("lane", "extruder_index", "material", "color", "bed_temp",
                                                  "nozzle_temp", "spool_id", "weight")}
    assert afc == {"lane": "0", "extruder_index": 0, "material": "PLA", "color": "#FF0000",
                   "bed_temp": 60, "nozzle_temp": 210, "spool_id": None, "weight": None}
    assert rows["openace_tool_0"]["unit"] == "ace0" and rows["openace_tool_0"]["lane"] == "0" and "map" not in rows["openace_tool_0"]
    assert rows["openace_tool_1"]["extruder_index"] == 1 and rows["openace_tool_1"]["material"] == ""
    assert obj.get_status(0.0)["inventory_publication"] == "current"


def test_failure_marks_stale_never_raises_and_retries_from_the_reactor(tmp_path):
    printer, obj, t = boot_with_transport(tmp_path)
    t.fail_times = 10
    gcode = printer.lookup_object("gcode")
    gcode.run("OPENACE_MAP_TOOL TOOL=0 HEAD=h0 UNIT=ace0 SLOT=0")        # must not raise even though publishing fails
    printer.get_reactor().advance(30)
    st = obj.get_status(0.0)
    assert st["inventory_publication"] == "stale" and "boom" in st["last_error"]
    assert st["config_revision"] == 1                          # configuration succeeded regardless


def test_declines_before_writing_when_foreign_rows_and_afc(tmp_path):
    printer, obj, t = boot_with_transport(tmp_path, afc=True)
    t.ns["lane_data"] = {"lane1": {"lane": "0", "material": "AFC"}}
    gcode = printer.lookup_object("gcode")
    gcode.run("OPENACE_MAP_TOOL TOOL=0 HEAD=h0 UNIT=ace0 SLOT=0")
    printer.get_reactor().advance(0.1)
    assert obj.get_status(0.0)["inventory_publication"] == "declined"
    assert t.ns["lane_data"] == {"lane1": {"lane": "0", "material": "AFC"}}   # namespace untouched
    assert t.log == []
    gcode.run("OPENACE_MAP_TOOL TOOL=1 HEAD=h0 UNIT=ace0 SLOT=1")  # another edit: no further attempts after the decline
    printer.get_reactor().advance(10)
    assert t.log == [] and obj.get_status(0.0)["inventory_publication"] == "declined"
    printer.send_event("klippy:shutdown")                      # _stop_publication must not overwrite it
    assert obj.get_status(0.0)["inventory_publication"] == "declined"


def test_off_never_publishes(tmp_path):
    cfg = CFG.replace("max_virtual_tools: 8", "max_virtual_tools: 8\ninventory_publication: off")
    printer, obj, t = boot_with_transport(tmp_path, cfg)
    printer.lookup_object("gcode").run("OPENACE_MAP_TOOL TOOL=0 HEAD=h0 UNIT=ace0 SLOT=0")
    printer.get_reactor().advance(0.1)
    assert t.ns["lane_data"] == {} and obj.get_status(0.0)["inventory_publication"] == "off"
    printer.send_event("klippy:shutdown")                      # _stop_publication must not overwrite it
    assert obj.get_status(0.0)["inventory_publication"] == "off"


def test_disconnect_stops_the_publisher(tmp_path):
    printer, obj, t = boot_with_transport(tmp_path)
    printer.send_event("klippy:disconnect")
    printer.lookup_object("gcode").run("OPENACE_MAP_TOOL TOOL=0 HEAD=h0 UNIT=ace0 SLOT=0")
    n = len(t.log)
    printer.get_reactor().advance(10)
    assert len(t.log) == n and obj.publisher is None


def test_a_stale_result_does_not_mark_newer_inventory_current(tmp_path):
    printer, obj, t = boot_with_transport(tmp_path)
    from openace.binding.publisher import PublishResult
    obj.inventory_publication = "stale"
    obj._requested_revision = 5
    obj._apply_publish_result(PublishResult(4, True, generation=obj.publisher.generation))
    assert obj.get_status(0.0)["inventory_publication"] == "stale"
    obj._apply_publish_result(PublishResult(5, True, generation=obj.publisher.generation))
    assert obj.get_status(0.0)["inventory_publication"] == "current"
    obj._apply_publish_result(PublishResult(5, False, error="late", generation=obj.publisher.generation + 99))
    assert obj.get_status(0.0)["inventory_publication"] == "current"   # superseded generation dropped


# ---------------------------------------------------------------- Orca / AFC interop (2026-09-22)

def wired(tmp_path, afc=False):
    printer, obj, t = boot_with_transport(tmp_path, afc=afc)
    gcode = printer.lookup_object("gcode")
    # 2026-09-24: a tool IS the route; same tools the removed WIRE + MAP_DEFAULT pair made.
    define_tools(gcode, heads_of(obj), {"h0": [("ace0", 0), ("ace0", 1)]})
    gcode.run("OPENACE_SET_FILAMENT HEAD=h0 UNIT=ace0 SLOT=0 MATERIAL=PLA COLOR=ff0000 TEMP=210 BED=60 NAME=Red SPOOL_ID=7")
    printer.get_reactor().advance(0.1)
    return printer, obj, t, gcode


def test_afc_lane_commands_patch_one_field_and_keep_the_rest(tmp_path):
    import pytest
    from tests.klipper.fake_klippy import FakeCommandError
    """Orca sends AFC's SET_COLOR / SET_MATERIAL keyed by the lane_data key it read; openACE resolves
    the key through the default map and changes only that field (Codex: weight and every other field
    survive)."""
    printer, obj, t, gcode = wired(tmp_path)
    obj.store.identities["ace0:0"] = obj.store.identities["ace0:0"].__class__(
        "PLA", "#FF0000", 210, 60, "Red", 7, 850, "user")            # a weight, as RFID/Spoolman would leave
    gcode.run("SET_COLOR LANE=openace_tool_0 COLOR=00ff00")
    ident = obj.store.identities["ace0:0"]
    assert (ident.material, ident.color, ident.nozzle_temp, ident.bed_temp, ident.name, ident.spool_id, ident.weight) == \
        ("PLA", "#00FF00", 210, 60, "Red", 7, 850)
    gcode.run("SET_MATERIAL LANE=T0 MATERIAL=PETG DENSITY=1.27 DIAMETER=1.75")   # AFC extras accepted, ignored
    ident = obj.store.identities["ace0:0"]
    assert ident.material == "PETG" and ident.color == "#00FF00" and ident.nozzle_temp == 210 and ident.weight == 850
    gcode.run("SET_COLOR LANE=0 COLOR=0000FF")
    assert obj.store.identities["ace0:0"].color == "#0000FF"
    with pytest.raises(FakeCommandError, match="COLOR is required"):
        gcode.run("SET_COLOR LANE=0 COLOR=#123456")                    # Klipper drops everything after a '#'
    assert obj.store.identities["ace0:0"].color == "#0000FF"
    printer.get_reactor().advance(0.1)
    assert t.ns["lane_data"]["openace_tool_0"]["color"] == "#0000FF" and t.ns["lane_data"]["openace_tool_0"]["material"] == "PETG"


def test_afc_lane_commands_on_a_fresh_slot_store_the_field_with_temperature_unknown(tmp_path):
    """No heating policy is invented: a fresh slot gets colour/material with nozzle_temp 0 and a note
    naming the two ways to supply a temperature; selection still refuses without one."""
    printer, obj, t, gcode = wired(tmp_path)
    responses = printer.lookup_object("gcode").responses
    gcode.run("SET_COLOR LANE=openace_tool_1 COLOR=123456")
    gcode.run("SET_MATERIAL LANE=openace_tool_1 MATERIAL=ABS")
    ident = obj.store.identities["ace0:1"]
    assert (ident.material, ident.color, ident.nozzle_temp) == ("ABS", "#123456", 0)
    assert any("no temperature yet" in r and "OPENACE_SET_FILAMENT TEMP=" in r for r in responses)


def test_afc_lane_commands_refuse_bad_lanes_and_unassigned_tools(tmp_path):
    import pytest
    from tests.klipper.fake_klippy import FakeCommandError
    printer, obj, t, gcode = wired(tmp_path)
    with pytest.raises(FakeCommandError, match="not an openACE lane"):
        gcode.run("SET_COLOR LANE=lane1 COLOR=000000")               # AFC's own naming is not ours
    with pytest.raises(FakeCommandError, match="unassigned"):
        gcode.run("SET_COLOR LANE=openace_tool_9 COLOR=000000")
    with pytest.raises(FakeCommandError, match="COLOR"):
        gcode.run("SET_COLOR LANE=openace_tool_0 COLOR=notacolour")
    assert obj.store.identities["ace0:0"].color == "#FF0000"         # a refusal changes nothing


def test_afc_lane_commands_are_declined_when_afc_owns_them(tmp_path):
    printer, obj, t = boot_with_transport(tmp_path, afc=True)
    registered = printer.lookup_object("gcode").registered_commands()
    assert "SET_COLOR" not in registered and "SET_MATERIAL" not in registered
    st = obj.get_status(0.0)
    assert "SET_COLOR" in st["declined_commands"] and "AFC" in st["declined_commands"]["SET_COLOR"]
    assert printer.lookup_object("gcode_macro SET_COLOR", None) is None       # no facade for a declined name


def test_publication_uses_a_monotonic_sequence_so_an_old_result_never_marks_newer_rows_current(tmp_path):
    from openace.binding.publisher import PublishResult
    printer, obj, t, gcode = wired(tmp_path)
    assert obj.get_status(0.0)["inventory_publication"] == "current"
    first = obj._requested_revision
    obj.inventory_publication = "stale"
    obj._publish()                                                    # a newer request is in flight
    assert obj._requested_revision == first + 1
    obj._apply_publish_result(PublishResult(first, True, generation=obj.publisher.generation))
    assert obj.get_status(0.0)["inventory_publication"] == "stale"    # the old result proves nothing about the new rows
    obj._apply_publish_result(PublishResult(first + 1, True, generation=obj.publisher.generation))
    assert obj.get_status(0.0)["inventory_publication"] == "current"


def test_lane_data_follows_the_loaded_record_even_when_nothing_is_persisted(tmp_path):
    """Codex: runtime changes publish independently of persistence; a persisted-only load is not `loaded`."""
    from openace.model.loaded import Evidence, HeadLoad
    from openace.model.topology import Destination
    printer, obj, t, gcode = wired(tmp_path)
    d = Destination("h0", "ace0", 0)
    obj.persistence = "corrupt"                                       # nothing durable, publication still moves
    obj.store.loaded.set("h0", HeadLoad.loaded(d, obj.store.identities["ace0:0"], Evidence.PERSISTED))
    printer.get_reactor().advance(0.1)
    row = t.ns["lane_data"]["openace_tool_0"]
    assert row["loaded"] is False and "load_evidence" not in row
    obj.store.loaded.set("h0", HeadLoad.loaded(d, obj.store.identities["ace0:0"], Evidence.BOTH))
    printer.get_reactor().advance(0.1)
    assert t.ns["lane_data"]["openace_tool_0"]["loaded"] is True
    assert t.ns["lane_data"]["openace_tool_1"]["loaded"] is False


def test_afc_lane_command_facades_carry_descriptions_for_the_front_ends(tmp_path):
    """The interop names are registered BEFORE the facade settings are written at ready (Codex), so
    Fluidd/Mainsail get their descriptions like every other openACE command."""
    from tests.klipper.test_openace_load import boot
    def setup(printer):
        printer.lookup_object("configfile").status_settings = {}
    printer, obj = boot(tmp_path, transport=MemTransport(), setup=setup)
    assert printer.lookup_object("gcode_macro SET_COLOR", None) is not None
    settings = printer.lookup_object("configfile").status_settings
    assert "LANE=openace_tool_<n>" in settings["gcode_macro set_color"]["description"]
    assert "gcode_macro set_material" in settings


def test_every_facade_object_has_a_settings_entry_after_ready_including_late_registrations(tmp_path):
    """Live 2026-09-22: a facade registered after the settings sweep left Fluidd a gcode_macro object with
    no configfile entry and its whole macros card went blank (`Cannot read properties of undefined
    (reading 'description')`). Every facade object must have an entry, and a facade registered after
    ready writes its own."""
    from tests.klipper.test_openace_load import boot
    def setup(printer):
        printer.lookup_object("configfile").status_settings = {}
    printer, obj = boot(tmp_path, transport=MemTransport(), setup=setup)
    settings = printer.lookup_object("configfile").status_settings
    facade_type = type(printer.lookup_object("gcode_macro OPENACE_STATUS"))
    facades = [name for name in printer.objects if name.startswith("gcode_macro ") and isinstance(printer.objects[name], facade_type)]
    assert facades and all(name.lower() in settings for name in facades), [n for n in facades if n.lower() not in settings]
    obj._register("OPENACE_LATE_TEST", lambda g: None, "late")
    assert settings["gcode_macro openace_late_test"] == {"description": "late", "gcode": "OPENACE_LATE_TEST"}


def test_printer_status_never_carries_a_value_klipper_cannot_encode(tmp_path):
    """Live 2026-09-27: a Waiter on a published owner record shut Klipper down mid-print. The status
    boundary drops anything that is not plain data, and logs where it was."""
    import json
    from tests.klipper.test_openace_load import boot
    printer, obj = boot(tmp_path)
    obj.last_error = object()                     # a defect somewhere upstream
    st = obj.get_status(0.0)
    json.dumps(st)
    assert "last_error" not in st
    assert any("last_error" in p for p in obj._dropped_status_paths)
