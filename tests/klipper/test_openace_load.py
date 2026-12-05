import pytest
from openace.model.loaded import Evidence, FilamentIdentity, HeadLoad
from openace.model.persistence import FEATURE_LEVEL, RuntimeState, to_document
from openace.model.topology import Destination
from tests.binding.test_publisher import MemTransport
from tests.klipper.fake_klippy import FakeCommandError, FakeConfigError, make_printer
from tests.klipper.loader import load_extra
from tests.klipper.tool_helpers import define_tools, heads_of

CFG = """
[save_variables]
filename: {sv}

[gcode_macro T0]
gcode:
    _CHANGE_TOOL T=0
[gcode_macro T1]
gcode:
    _CHANGE_TOOL T=1

# The ZR-Ultra's real names (docs/research/target-environments.md, re-probed 2026-09-16):
# macros.cfg lines 693/664 carry rename_existing = M99104 / M99109.
[gcode_macro M104]
rename_existing: M99104
gcode:
    M99104 {{{{ rawparams }}}}
[gcode_macro M109]
rename_existing: M99109
gcode:
    M99109 {{{{ rawparams }}}}

[openace]
printer_adapter: zr_ultra
max_virtual_tools: 8
own_tool_commands: auto

[openace_head h0]
extruder: extruder
toolhead_sensor: filament_switch_sensor filament0

[openace_head h1]
extruder: extruder1
toolhead_sensor: filament_switch_sensor filament1
[openace_unit ace0]
generation: ace2
usb_serial: ABC123
"""


def boot(tmp_path, cfg=CFG, transport=None, objects=(), extended_parser="v0.12", setup=None):
    """Load the extra against the fake printer. Publication always uses an in-memory transport and a
    synchronous runner, so no test ever opens a socket or starts a thread. `setup(printer)` runs before
    the extra loads, for tests that need vendor commands registered natively (as on the U1)."""
    printer, config = make_printer(cfg.format(sv=tmp_path / "vars.cfg"), extended_parser=extended_parser,
                                   extruders=("extruder", "extruder1"))
    for name, obj in objects:
        printer.add_object(name, obj)
    if setup is not None:
        setup(printer)
    # RB-28 (Q3): every head has a filament sensor. Each one the config names exists, reading clear.
    import re
    from tests.klipper.fake_klippy import FakeFilamentSwitchSensor
    for name in sorted(set(re.findall(r"toolhead_sensor:\s*(filament_switch_sensor \w+)", cfg))):
        if printer.lookup_object(name, None) is None:
            printer.add_object(name, FakeFilamentSwitchSensor(False))
    mod = load_extra()
    t = transport if transport is not None else MemTransport()
    mod.OpenACE._make_transport = lambda self: t
    mod.OpenACE._make_runner = lambda self: (lambda fn: fn())
    obj = mod.load_config(config)
    printer.add_object("openace", obj)
    printer.send_event("klippy:ready")
    printer.get_reactor().advance(0.01)
    return printer, obj


def test_load_builds_topology_and_status(tmp_path):
    printer, obj = boot(tmp_path)
    st = obj.get_status(0.0)
    assert st["api_version"] == 1 and [h["id"] for h in st["heads"]] == ["h0", "h1"]
    assert st["heads"][0]["toolhead_sensor"] == "filament_switch_sensor filament0"
    assert st["units"][0]["binding"] == "usb_serial:ABC123"
    assert st["capabilities"]["drivers_loaded"] is False
    assert st["persistence"] == "ok"


def test_config_error_surfaces_as_config_error(tmp_path):
    bad = CFG.replace("printer_adapter: zr_ultra", "printer_adapter: prusa")
    printer, config = make_printer(bad.format(sv=tmp_path / "vars.cfg"))
    with pytest.raises(FakeConfigError, match="printer_adapter"):
        load_extra().load_config(config)


def test_state_persists_across_restart_including_unit_names(tmp_path):
    printer, obj = boot(tmp_path)
    gcode = printer.lookup_object("gcode")
    # 2026-09-24: a tool IS the route; same tools the removed WIRE + MAP_DEFAULT pair made.
    define_tools(gcode, heads_of(obj), {"h0": [("ace0", 0), ("ace0", 1)]})
    gcode.run('OPENACE_RENAME_UNIT UNIT=ace0 NAME="Left ACE"')
    sv = printer.lookup_object("save_variables")
    assert "openace_state" in sv.allVariables
    printer2, obj2 = boot(tmp_path)
    st = obj2.get_status(0.0)
    assert st["default_tool_map"]["0"] == {"head": "h0", "unit": "ace0", "slot": 0}
    assert st["units"][0]["name"] == "Left ACE"
    assert st["loaded"]["h0"]["evidence"] in ("none", "persisted") and st["loaded"]["h0"]["verified"] is False


def test_missing_save_variables_makes_editing_read_only(tmp_path):
    cfg = CFG.replace("[save_variables]\nfilename: {sv}\n", "")
    printer, obj = boot(tmp_path, cfg)
    st = obj.get_status(0.0)
    assert st["persistence"] == "unconfigured" and "save_variables" in st["last_error"]
    with pytest.raises(FakeCommandError, match="save_variables"):
        printer.lookup_object("gcode").run("OPENACE_MAP_TOOL TOOL=0 HEAD=h0 UNIT=ace0 SLOT=0")
    assert obj.get_status(0.0)["config_revision"] == 0


def test_corrupt_document_is_reported_and_left_in_place(tmp_path):
    vars_file = tmp_path / "vars.cfg"
    vars_file.write_text("[Variables]\nopenace_state = {'schema': 1, 'wiring': 'garbage'}\n")
    printer, obj = boot(tmp_path)
    st = obj.get_status(0.0)
    assert st["persistence"] == "corrupt" and "unreadable" in st["last_error"]
    assert "garbage" in vars_file.read_text()           # evidence not overwritten at load


def test_newer_feature_warning_is_repeated_immediately_before_the_downgrade_write(tmp_path, caplog):
    vars_file = tmp_path / "vars.cfg"
    doc = to_document(RuntimeState())
    doc["features"] = FEATURE_LEVEL + 1
    doc["future_root"] = {"will_be": "dropped"}
    vars_file.write_text("[Variables]\nopenace_state = %r\n" % doc)
    printer, obj = boot(tmp_path)
    warning = obj.get_status(0.0)["last_error"]
    assert "feature level" in warning and "future_root" in warning
    assert sum(warning in record.getMessage() for record in caplog.records) == 1
    printer.lookup_object("gcode").run("OPENACE_MAP_TOOL TOOL=0 HEAD=h0 UNIT=ace0 SLOT=0")
    assert sum(warning in record.getMessage() for record in caplog.records) == 2
    saved = printer.lookup_object("save_variables").allVariables["openace_state"]
    assert saved["features"] == FEATURE_LEVEL and "future_root" not in saved


def test_a_persisted_assignment_above_max_virtual_tools_is_incompatible_not_a_crash(tmp_path):
    """T7 is persisted with max_virtual_tools=8 (the CFG default); reloading with max_virtual_tools=4 used
    to raise a bare MapError out of `_on_ready` (DefaultToolMap.assign's `_check_tool`, via
    StateStore.load_document). It must instead load configured defaults, mark persistence "incompatible",
    refuse edits with a reason naming T7 and both remedies, and leave the stored document untouched."""
    printer, obj = boot(tmp_path)
    gcode = printer.lookup_object("gcode")
    gcode.run("OPENACE_MAP_TOOL TOOL=7 HEAD=h0 UNIT=ace0 SLOT=0")
    sv = printer.lookup_object("save_variables")
    before = dict(sv.allVariables)
    small_cfg = CFG.replace("max_virtual_tools: 8", "max_virtual_tools: 4")
    printer2, obj2 = boot(tmp_path, small_cfg)                # reload with a smaller limit: no crash
    st = obj2.get_status(0.0)
    assert st["persistence"] == "incompatible"
    assert "T7" in st["last_error"] and "max_virtual_tools" in st["last_error"]
    assert "OPENACE_RESET_STATE FORCE=1" in st["last_error"]
    assert st["default_tool_map"] == {}                        # configured defaults, nothing restored
    with pytest.raises(FakeCommandError, match="max_virtual_tools"):
        printer2.lookup_object("gcode").run("OPENACE_MAP_TOOL TOOL=0 HEAD=h0 UNIT=ace0 SLOT=0")
    assert dict(printer2.lookup_object("save_variables").allVariables) == before   # document untouched


def test_reset_state_force_recovers_from_an_incompatible_document(tmp_path):
    """OPENACE_RESET_STATE FORCE=1 is the documented remedy for persistence == "incompatible", exactly as
    it is for "corrupt": it rebuilds a candidate from the CONFIGURED topology, discards the stored
    assignments that no longer fit, restores ordinary editing, and leaves vendor keys sharing the file
    (box_modify_t0, current_extruder, ... as on the ZR-Ultra) untouched."""
    vars_file = tmp_path / "vars.cfg"
    # a vendor key sharing the file, exactly as on the ZR-Ultra (docs/research/target-environments.md);
    # save_variables rewrites the whole file in place, so a reset must not take this with it
    vars_file.write_text("[Variables]\nbox_modify_t0 = 2\n")
    printer, obj = boot(tmp_path)
    gcode = printer.lookup_object("gcode")
    gcode.run("OPENACE_MAP_TOOL TOOL=7 HEAD=h0 UNIT=ace0 SLOT=0")
    small_cfg = CFG.replace("max_virtual_tools: 8", "max_virtual_tools: 4")
    printer2, obj2 = boot(tmp_path, small_cfg)
    gcode2 = printer2.lookup_object("gcode")
    assert obj2.get_status(0.0)["persistence"] == "incompatible"
    gcode2.run("OPENACE_RESET_STATE FORCE=1")
    st = obj2.get_status(0.0)
    assert st["persistence"] == "ok"
    assert "incompatible stored state" in "\n".join(gcode2.responses)
    assert st["default_tool_map"] == {}                            # defaults: T7 is gone, discarded on purpose
    revision = st["config_revision"]
    gcode2.run("OPENACE_MAP_TOOL TOOL=0 HEAD=h0 UNIT=ace0 SLOT=0")            # editable again
    assert obj2.get_status(0.0)["config_revision"] == revision + 1
    sv2 = printer2.lookup_object("save_variables")
    assert sv2.allVariables["box_modify_t0"] == 2                   # vendor key untouched by the reset
    assert "box_modify_t0 = 2" in vars_file.read_text()
    reread = type(sv2)(sv2.path); reread.load()                     # the write really landed on disk
    # the reset discarded the stale T7; the only tool now is the one defined after it, proving edits work
    assert "7" not in reread.allVariables["openace_state"]["default_map"]


def test_raising_max_virtual_tools_and_restarting_restores_the_saved_assignment(tmp_path):
    """The OTHER remedy for persistence == "incompatible": raise max_virtual_tools back to cover the saved
    assignment and restart. An incompatible load never writes anything, so the document on disk must stay
    byte-identical, and the original assignment (T7) must come back intact once the limit covers it again."""
    vars_file = tmp_path / "vars.cfg"
    printer, obj = boot(tmp_path)
    gcode = printer.lookup_object("gcode")
    gcode.run("OPENACE_MAP_TOOL TOOL=7 HEAD=h0 UNIT=ace0 SLOT=0")
    original = vars_file.read_text()
    small_cfg = CFG.replace("max_virtual_tools: 8", "max_virtual_tools: 4")
    printer2, obj2 = boot(tmp_path, small_cfg)
    assert obj2.get_status(0.0)["persistence"] == "incompatible"
    assert vars_file.read_text() == original                        # the incompatible load wrote nothing
    printer3, obj3 = boot(tmp_path)                                  # back to the original max_virtual_tools
    st = obj3.get_status(0.0)
    assert st["persistence"] == "ok"
    assert st["default_tool_map"]["7"] == {"head": "h0", "unit": "ace0", "slot": 0}
    assert vars_file.read_text() == original                        # this boot never writes either


def test_a_corrupt_document_makes_editing_read_only_until_it_is_discarded(tmp_path):
    vars_file = tmp_path / "vars.cfg"
    vars_file.write_text("[Variables]\n"
                         "box_modify_t0 = 0\n"
                         "current_extruder = 'extruder'\n"
                         "openace_state = {'schema': 1, 'wiring': 'garbage'}\n")
    printer, obj = boot(tmp_path)
    gcode = printer.lookup_object("gcode")
    assert obj.get_status(0.0)["persistence"] == "corrupt"
    with pytest.raises(FakeCommandError, match="OPENACE_RESET_STATE FORCE=1"):
        gcode.run("OPENACE_MAP_TOOL TOOL=0 HEAD=h0 UNIT=ace0 SLOT=0")
    with pytest.raises(FakeCommandError, match="repeat it with FORCE=1"):
        gcode.run("OPENACE_RESET_STATE")                 # the unforced form never discards anything
    assert obj.get_status(0.0)["persistence"] == "corrupt"
    gcode.run("OPENACE_RESET_STATE FORCE=1")
    assert obj.get_status(0.0)["persistence"] == "ok"
    assert "unreadable stored state discarded" in "\n".join(gcode.responses)
    revision = obj.get_status(0.0)["config_revision"]     # the reset is itself a revision
    gcode.run("OPENACE_MAP_TOOL TOOL=0 HEAD=h0 UNIT=ace0 SLOT=0")   # editable again
    assert obj.get_status(0.0)["config_revision"] == revision + 1


def test_reset_state_rewrites_only_the_openace_key(tmp_path):
    """The ZR-Ultra shares the file with vendor state, so a reset must not take anything else with it."""
    vars_file = tmp_path / "vars.cfg"
    vars_file.write_text("[Variables]\n"
                         "box_modify_t0 = 2\n"
                         "box_modify_t1 = 3\n"
                         "current_extruder = 'extruder1'\n"
                         "probe_tool = 0\n"
                         "openace_state = {'schema': 1, 'wiring': 'garbage'}\n")
    printer, obj = boot(tmp_path)
    printer.lookup_object("gcode").run("OPENACE_RESET_STATE FORCE=1")
    sv = printer.lookup_object("save_variables")
    assert sv.allVariables["box_modify_t0"] == 2 and sv.allVariables["box_modify_t1"] == 3
    assert sv.allVariables["current_extruder"] == "extruder1" and sv.allVariables["probe_tool"] == 0
    assert sv.allVariables["openace_state"]["wiring"] == []
    reread = type(sv)(sv.path); reread.load()
    assert reread.allVariables["current_extruder"] == "extruder1"


def test_reset_state_really_resets_the_configuration(tmp_path):
    """A reset builds a fresh candidate from the CONFIGURED topology; it is not a flag flip."""
    printer, obj = boot(tmp_path)
    gcode = printer.lookup_object("gcode")
    # 2026-09-24: a tool IS the route; same tools the removed WIRE + MAP_DEFAULT pair made.
    define_tools(gcode, heads_of(obj), {"h0": [("ace0", 0), ("ace0", 1)]})
    gcode.run("OPENACE_SET_FILAMENT HEAD=h0 UNIT=ace0 SLOT=0 MATERIAL=PLA COLOR=ff0000 TEMP=210 BED=60")
    gcode.run('OPENACE_RENAME_UNIT UNIT=ace0 NAME="Left ACE"')
    before = obj.get_status(0.0)
    assert before["default_tool_map"] and before["inventory"] and before["units"][0]["name"] == "Left ACE"
    gcode.run("OPENACE_RESET_STATE FORCE=1")
    st = obj.get_status(0.0)
    assert st["default_tool_map"] == {} and st["inventory"] == {}
    # A tool IS the route: resetting removes every tool, so there are no routes left at all.
    assert st["destinations"] == []
    assert st["units"][0]["name"] == "ace0"                                     # display name gone
    assert obj.store.topology.wiring == {}
    assert st["config_revision"] == before["config_revision"] + 1
    assert "stored state reset" in "\n".join(gcode.responses)
    printer2, obj2 = boot(tmp_path)                                             # and it survives a restart
    assert obj2.get_status(0.0)["default_tool_map"] == {} and obj2.store.topology.wiring == {}


def test_a_failed_reset_leaves_the_live_configuration_untouched(tmp_path):
    printer, obj = boot(tmp_path)
    gcode = printer.lookup_object("gcode")
    # 2026-09-24: a tool IS the route; same tools the removed WIRE + MAP_DEFAULT pair made.
    define_tools(gcode, heads_of(obj), {"h0": [("ace0", 0), ("ace0", 1)]})
    before = obj.get_status(0.0)
    printer.lookup_object("save_variables").fail_next = "No space left on device"
    with pytest.raises(FakeCommandError, match="reset failed, so nothing was changed"):
        gcode.run("OPENACE_RESET_STATE FORCE=1")
    after = obj.get_status(0.0)
    assert after["default_tool_map"] == before["default_tool_map"] != {}
    assert after["config_revision"] == before["config_revision"]
    assert obj.store.topology.wiring == {("ace0", 0): "h0", ("ace0", 1): "h0"}


def test_reset_state_is_refused_while_a_job_is_active(tmp_path):
    printer, obj = boot(tmp_path)
    gcode = printer.lookup_object("gcode")
    # 2026-09-24: a tool IS the route; same tools the removed WIRE + MAP_DEFAULT pair made.
    define_tools(gcode, heads_of(obj), {"h0": [("ace0", 0), ("ace0", 1)]})
    printer.lookup_object("print_stats").note_start()      # a print openACE did not start ...
    gcode.run("OPENACE_JOB_MAP DEFAULT=1")                 # ... established by hand
    with pytest.raises(FakeCommandError, match="a job is active"):
        gcode.run("OPENACE_RESET_STATE FORCE=1")
    assert obj.get_status(0.0)["default_tool_map"] != {}
    printer.lookup_object("print_stats").note_complete()
    gcode.run("OPENACE_JOB_CLEAR FORCE=1")                 # nothing is printing, so FORCE is enough
    gcode.run("OPENACE_RESET_STATE FORCE=1")
    assert obj.get_status(0.0)["default_tool_map"] == {}


def test_reset_state_is_refused_while_an_unannounced_job_runs(tmp_path):
    printer, obj = boot(tmp_path)
    gcode = printer.lookup_object("gcode")
    # 2026-09-24: a tool IS the route; same tools the removed WIRE + MAP_DEFAULT pair made.
    define_tools(gcode, heads_of(obj), {"h0": [("ace0", 0)]})
    printer.lookup_object("print_stats").note_start()      # a resume openACE did not start
    printer.get_reactor().advance(3.0)
    assert obj.get_status(0.0)["job"]["restored_from"] == "default_map"     # AUD-05 A5
    with pytest.raises(FakeCommandError, match="a job is active"):
        gcode.run("OPENACE_RESET_STATE FORCE=1")
    assert obj.get_status(0.0)["default_tool_map"] != {}


def test_reset_state_is_refused_while_an_operation_is_in_flight(tmp_path):
    printer, obj = boot(tmp_path)
    obj.operation = "loading h0 from ace0:0"
    with pytest.raises(FakeCommandError, match="is in progress"):
        printer.lookup_object("gcode").run("OPENACE_RESET_STATE FORCE=1")


def test_reset_state_clears_loaded_filament_state(tmp_path):
    """The plan is explicit that a reset also returns LOADED state to defaults, not just wiring/maps."""
    printer, obj = boot(tmp_path)
    obj.store.loaded.set("h0", HeadLoad.loaded(Destination("h0", "ace0", 0),
                                               FilamentIdentity("PLA", "#FF0000", 210, 60),
                                               Evidence.TOOLHEAD_SENSOR))
    assert obj.get_status(0.0)["loaded"]["h0"]["state"] == "loaded"
    printer.lookup_object("gcode").run("OPENACE_RESET_STATE FORCE=1")
    st = obj.get_status(0.0)
    assert st["loaded"]["h0"]["state"] == "unknown" and st["loaded"]["h0"]["evidence"] == "none"


def test_reset_state_without_save_variables_gives_the_no_persistence_message(tmp_path):
    """A missing [save_variables] is diagnosed on its own terms, not folded into 'reset failed'."""
    cfg = CFG.replace("[save_variables]\nfilename: {sv}\n", "")
    printer, obj = boot(tmp_path, cfg)
    with pytest.raises(FakeCommandError, match="persistence is not configured") as exc:
        printer.lookup_object("gcode").run("OPENACE_RESET_STATE FORCE=1")
    assert "reset failed" not in str(exc.value)


def test_job_map_default_rejects_a_non_literal_value(tmp_path):
    printer, obj = boot(tmp_path)
    gcode = printer.lookup_object("gcode")
    # 2026-09-24: a tool IS the route; same tools the removed WIRE + MAP_DEFAULT pair made.
    define_tools(gcode, heads_of(obj), {"h0": [("ace0", 0)]})
    printer.lookup_object("print_stats").note_start()
    printer.get_reactor().advance(3.0)
    with pytest.raises(FakeCommandError, match="DEFAULT takes only the literal value 1"):
        gcode.run("OPENACE_JOB_MAP DEFAULT=2")


def test_job_map_rejects_map_and_default_together(tmp_path):
    printer, obj = boot(tmp_path)
    gcode = printer.lookup_object("gcode")
    # 2026-09-24: a tool IS the route; same tools the removed WIRE + MAP_DEFAULT pair made.
    define_tools(gcode, heads_of(obj), {"h0": [("ace0", 0)]})
    printer.lookup_object("print_stats").note_start()
    printer.get_reactor().advance(3.0)
    with pytest.raises(FakeCommandError, match="give exactly one of MAP"):
        gcode.run("OPENACE_JOB_MAP MAP='[[0,0]]' DEFAULT=1")


def test_job_map_accepts_an_explicit_map_on_an_unannounced_job(tmp_path):
    printer, obj = boot(tmp_path)
    gcode = printer.lookup_object("gcode")
    # 2026-09-24: a tool IS the route; same tools the removed WIRE + MAP_DEFAULT pair made.
    define_tools(gcode, heads_of(obj), {"h0": [("ace0", 0)]})
    printer.lookup_object("print_stats").note_start()      # a resume openACE did not start
    printer.get_reactor().advance(3.0)
    assert obj.get_status(0.0)["job"]["restored_from"] == "default_map"     # AUD-05 A5
    gcode.run("OPENACE_JOB_MAP MAP='[[0,0]]'")
    st = obj.get_status(0.0)
    assert st["job"]["state"] == "established" and st["job"]["restored_from"] == "OPENACE_JOB_MAP"


def test_job_clear_force_does_not_override_an_actively_printing_printer(tmp_path):
    """FORCE=1 only overrides 'job active but the printer is idle'; it never lets a caller drop the only
    record of a validated map while the printer is still printing/paused (rule 11)."""
    printer, obj = boot(tmp_path)
    gcode = printer.lookup_object("gcode")
    # 2026-09-24: a tool IS the route; same tools the removed WIRE + MAP_DEFAULT pair made.
    define_tools(gcode, heads_of(obj), {"h0": [("ace0", 0)]})
    printer.lookup_object("print_stats").note_start()
    gcode.run("OPENACE_JOB_MAP DEFAULT=1")
    with pytest.raises(FakeCommandError, match="printer reports printing"):
        gcode.run("OPENACE_JOB_CLEAR FORCE=1")
    assert obj.get_status(0.0)["job"]["active"] is True


FOUR_HEAD_CFG = """
[save_variables]
filename: {sv}

[openace]
printer_adapter: zr_ultra

[openace_head h0]
extruder: extruder
toolhead_sensor: filament_switch_sensor filament0
[openace_head h1]
extruder: extruder1
toolhead_sensor: filament_switch_sensor filament1
[openace_head h2]
extruder: extruder2
toolhead_sensor: filament_switch_sensor filament2
[openace_head h3]
extruder: extruder3
toolhead_sensor: filament_switch_sensor filament3
"""


def test_a_missing_head_extruder_refuses_at_klippy_ready(tmp_path):
    """A four-head template (the shape both shipped templates use) installed on a printer with fewer
    extruders must refuse at klippy:ready, naming every head whose extruder object does not exist --
    not surface, the first time a tool is mapped to it, as an upstream 'Extruder not configured' deep
    inside heater routing."""
    printer, config = make_printer(FOUR_HEAD_CFG.format(sv=tmp_path / "vars.cfg"),
                                   extruders=("extruder", "extruder1"))
    mod = load_extra()
    mod.OpenACE._make_transport = lambda self: MemTransport()
    mod.OpenACE._make_runner = lambda self: (lambda fn: fn())
    obj = mod.load_config(config)
    printer.add_object("openace", obj)
    with pytest.raises(FakeConfigError, match="h2, h3"):
        printer.send_event("klippy:ready")


def test_klippy_ready_registers_the_abort_webhook_endpoint(tmp_path):
    """I4b: Global Constraint 18/R28-amended -- `openace/abort` is the interrupt path that does not
    queue behind the G-code mutex, and it must exist from `klippy:ready` regardless of whether any
    unit ever binds (removing `_register_abort_endpoint()` from `_on_ready` must fail this test)."""
    printer, obj = boot(tmp_path)
    webhooks = printer.lookup_object("webhooks")
    assert "openace/abort" in webhooks.endpoints()
    assert obj.abort_endpoint == "openace/abort"
