"""Harness tests.

These assert the behaviour of Klipper revisions recorded in tests/klipper/extended_params.py:
klippy/gcode.py at tag v0.12.0 (blob 07e312f98f3d583b460fb7800e068c93052e259d) and at master
9871eeef13b7e9d37287b0df4106b25d7e47bdf8 (blob f18bde12dca9c62e026ada493c99d8929a366191), both fetched
2026-09-16. If a target printer runs a different revision, re-fetch and re-check these before trusting them.
"""
import pytest
from openace.binding.gcode_params import serialize_extended_params
from tests.klipper.fake_klippy import FakeCommandError, FakeConfigError, make_printer

CFG = """
[save_variables]
filename: {sv}

[gcode_macro T0]
gcode:
    _CHANGE_TOOL T=0

# The ZR-Ultra's real rename targets (docs/research/target-environments.md, re-probed 2026-09-16).
[gcode_macro M104]
rename_existing: M99104
gcode:
    M99104 {{ rawparams }}

[gcode_macro M109]
rename_existing: M99109
gcode:
    M99109 {{ rawparams }}

[openace]
printer_adapter: zr_ultra
max_virtual_tools: 8

[openace_head h0]
extruder: extruder
toolhead_sensor: filament_switch_sensor filament0
"""


def test_config_sections_and_values(tmp_path):
    printer, config = make_printer(CFG.format(sv=tmp_path / "vars.cfg"))
    assert config.get_name() == "openace"
    assert config.get("printer_adapter") == "zr_ultra"
    assert config.getint("max_virtual_tools", 32) == 8
    assert config.getint("missing", 5) == 5
    with pytest.raises(FakeConfigError):
        config.get("missing")
    heads = config.get_prefix_sections("openace_head ")
    assert [h.get_name() for h in heads] == ["openace_head h0"]


def test_register_command_semantics(tmp_path):
    printer, _ = make_printer(CFG.format(sv=tmp_path / "vars.cfg"))
    gcode = printer.lookup_object("gcode")
    seen = []
    gcode.register_command("FOO", lambda g: seen.append(g.get("X", "none")))
    with pytest.raises(FakeConfigError, match="already registered"):
        gcode.register_command("FOO", lambda g: None)
    prev = gcode.register_command("FOO", None)
    assert callable(prev)
    gcode.register_command("FOO", lambda g: prev(g))
    gcode.run("FOO X=1")
    assert seen == ["1"]
    with pytest.raises(FakeConfigError, match="invalid name"):
        gcode.register_command("bad name", lambda g: None)


def test_extended_params_are_parsed_at_dispatch_like_klipper(tmp_path):
    printer, _ = make_printer(CFG.format(sv=tmp_path / "vars.cfg"))
    gcode = printer.lookup_object("gcode")
    seen = []
    gcode.register_command("MY_CMD", lambda g: seen.append(dict(g.get_command_parameters())))
    gcode.run('MY_CMD FILENAME="a b.gcode" N=2 ; a comment')
    assert seen[-1] == {"FILENAME": "a b.gcode", "N": "2"}
    # Traditional G-code is split by letter, and upstream keeps the command letter in the dict too:
    # a wrapper that re-emits get_command_parameters() verbatim would resend "M": "104".
    assert gcode._make_command("M104 S200 T1").get_command_parameters() == {"M": "104", "S": "200", "T": "1"}


def test_a_preserved_handler_reparses_the_command_line(tmp_path):
    """The exact trap R3 addresses: `register_command(name, None)` returns the WRAPPED handler."""
    printer, _ = make_printer(CFG.format(sv=tmp_path / "vars.cfg"))
    gcode = printer.lookup_object("gcode")
    seen = []
    gcode.register_command("START_IT", lambda g: seen.append(dict(g.get_command_parameters())))
    prev = gcode.register_command("START_IT", None)
    # Passing only a correct parameter dict is not enough: prev re-parses the command line it is handed.
    bad = gcode.create_gcode_command("START_IT", "START_IT", {"FILENAME": 'a"b.gcode'})
    prev(bad)
    assert seen[-1] == {}
    good = gcode.create_gcode_command("START_IT",
                                      serialize_extended_params("START_IT", {"FILENAME": 'a"b.gcode'}),
                                      {"FILENAME": 'a"b.gcode'})
    prev(good)
    assert seen[-1] == {"FILENAME": 'a"b.gcode'}


@pytest.mark.parametrize("parser", ["v0.12", "v0.13"])
def test_round_trip_under_both_upstream_parsers(tmp_path, parser):
    printer, _ = make_printer(CFG.format(sv=tmp_path / "vars.cfg"), extended_parser=parser)
    gcode = printer.lookup_object("gcode")
    seen = []
    gcode.register_command("START_IT", lambda g: seen.append(dict(g.get_command_parameters())))
    for value in ["plain.gcode", "my model.gcode", 'a"b.gcode', "it's here.gcode", "back\\slash.gcode"]:
        gcode.run(serialize_extended_params("START_IT", {"FILENAME": value}))
        assert seen[-1] == {"FILENAME": value}


def test_rename_existing_preserves_the_physical_handler(tmp_path):
    printer, _ = make_printer(CFG.format(sv=tmp_path / "vars.cfg"), extruders=("extruder", "extruder1"))
    gcode = printer.lookup_object("gcode")
    heaters = printer.lookup_object("heaters")
    gcode.run("M104 S200 T1")                                   # the vendor macro, not the physical handler
    assert heaters.calls == [] and printer.lookup_object("gcode_macro M104").calls
    gcode.run("M99104 S200 T1")                                 # the preserved physical handler
    assert heaters.calls == [("extruder1", 200.0, False)]
    gcode.run("M99109 S210 T0")
    assert heaters.calls[-1] == ("extruder", 210.0, True)
    gcode.run("M99104 S0 T3")                                   # unconfigured extruder, S0: upstream returns
    assert heaters.calls[-1] == ("extruder", 210.0, True)
    with pytest.raises(FakeCommandError, match="Extruder not configured"):
        gcode.run("M99104 S200 T3")


def test_the_heater_model_reaches_readiness_and_records_the_wait(tmp_path):
    printer, _ = make_printer(CFG.format(sv=tmp_path / "vars.cfg"), extruders=("extruder", "extruder1"))
    gcode, heaters = printer.lookup_object("gcode"), printer.lookup_object("heaters")
    gcode.run("M99109 S210 T0")                                 # M109: waits for readiness
    name, waited, still_busy = heaters.waits[-1]
    assert name == "extruder" and waited > 0 and still_busy is False
    assert abs(heaters.heater("extruder").current - 210.0) <= 1.0


def test_the_heater_model_waits_when_cooling_too(tmp_path):
    printer, _ = make_printer(CFG.format(sv=tmp_path / "vars.cfg"), extruders=("extruder", "extruder1"))
    gcode, heaters = printer.lookup_object("gcode"), printer.lookup_object("heaters")
    gcode.run("M99109 S250 T0")
    gcode.run("M99109 S120 T0")                                 # cooling settles the same way
    assert heaters.waits[-1][1] > 0 and heaters.waits[-1][2] is False
    assert abs(heaters.heater("extruder").current - 120.0) <= 1.0


def test_S0_never_waits_even_from_M109(tmp_path):
    printer, _ = make_printer(CFG.format(sv=tmp_path / "vars.cfg"), extruders=("extruder", "extruder1"))
    gcode, heaters = printer.lookup_object("gcode"), printer.lookup_object("heaters")
    gcode.run("M99109 S200 T0")
    n = len(heaters.waits)
    before = printer.get_reactor().monotonic()
    gcode.run("M99109 S0 T0")                                   # upstream: `if wait and temp`
    assert len(heaters.waits) == n and printer.get_reactor().monotonic() == before
    assert heaters.heater("extruder").target == 0.0


def test_a_shutdown_cancels_a_pending_wait(tmp_path):
    printer, _ = make_printer(CFG.format(sv=tmp_path / "vars.cfg"), extruders=("extruder", "extruder1"))
    gcode, heaters = printer.lookup_object("gcode"), printer.lookup_object("heaters")
    heaters.ramp_c_per_s = 1.0                                  # slow, so the wait is still running
    ticks = []
    heaters.on_tick = lambda h: (ticks.append(1), printer.invoke_shutdown("test") if len(ticks) == 3 else None)
    gcode.run("M99109 S300 T0")
    name, waited, still_busy = heaters.waits[-1]
    assert len(ticks) == 3 and still_busy is True               # it gave up before reaching the target
    assert printer.is_shutdown() and heaters.heater("extruder").current < 300.0


def test_save_variables_roundtrip_and_write_failure(tmp_path):
    printer, _ = make_printer(CFG.format(sv=tmp_path / "vars.cfg"))
    sv = printer.lookup_object("save_variables")
    gcode = printer.lookup_object("gcode")
    gcmd = gcode.create_gcode_command("SAVE_VARIABLE", "SAVE_VARIABLE",
                                      {"VARIABLE": "openace_state", "VALUE": repr({"schema": 1, "a": [1, 2]})})
    sv.cmd_SAVE_VARIABLE(gcmd)
    assert sv.allVariables["openace_state"] == {"schema": 1, "a": [1, 2]}
    sv2 = type(sv)(sv.path); sv2.load()
    assert sv2.allVariables["openace_state"]["a"] == [1, 2]
    sv.fail_next = "No space left on device"
    with pytest.raises(FakeCommandError, match="No space left"):
        sv.cmd_SAVE_VARIABLE(gcode.create_gcode_command("SAVE_VARIABLE", "SAVE_VARIABLE",
                                                        {"VARIABLE": "openace_state", "VALUE": "{'schema': 1}"}))
    assert sv.allVariables["openace_state"] == {"schema": 1, "a": [1, 2]}
    sv.cmd_SAVE_VARIABLE(gcode.create_gcode_command("SAVE_VARIABLE", "SAVE_VARIABLE",
                                                    {"VARIABLE": "openace_state", "VALUE": "{'schema': 1}"}))
    assert sv.allVariables["openace_state"] == {"schema": 1}     # fail_next is one-shot


def test_print_stats_has_no_events_only_state(tmp_path):
    printer, _ = make_printer(CFG.format(sv=tmp_path / "vars.cfg"))
    ps = printer.lookup_object("print_stats")
    assert ps.get_status(0.0)["state"] == "standby"
    ps.note_start(); assert ps.get_status(0.0)["state"] == "printing"
    ps.note_complete(); assert ps.get_status(0.0)["state"] == "complete"
    assert printer.send_event("print_stats:complete") == []      # no such event exists upstream


def test_reactor_timers_and_async(tmp_path):
    printer, _ = make_printer(CFG.format(sv=tmp_path / "vars.cfg"))
    r = printer.get_reactor()
    fired = []
    r.register_timer(lambda et: (fired.append(et), r.NEVER)[1], r.monotonic() + 1.0)
    r.register_async_callback(lambda et: fired.append("async"))
    r.pause(r.monotonic() + 0.5)
    assert fired == ["async"]
    r.pause(r.monotonic() + 1.0)
    assert len(fired) == 2 and isinstance(fired[1], float)


def test_running_timer_update_is_ignored_and_return_value_reschedules(tmp_path):
    """Match Klipper's timer ownership rule: a running callback owns its next wake by return value."""
    printer, _ = make_printer(CFG.format(sv=tmp_path / "vars.cfg"))
    reactor = printer.get_reactor()
    fired = []
    holder = {}

    def callback(eventtime):
        fired.append(eventtime)
        reactor.update_timer(holder["timer"], reactor.NEVER)
        return eventtime + 1.0

    holder["timer"] = reactor.register_timer(callback, reactor.monotonic() + 1.0)
    reactor.advance(1.0)
    assert fired == [101.0]
    assert holder["timer"]["wake"] == 102.0
    reactor.advance(1.0)
    assert fired == [101.0, 102.0]


def test_unregister_inside_running_timer_prevents_reschedule(tmp_path):
    printer, _ = make_printer(CFG.format(sv=tmp_path / "vars.cfg"))
    reactor = printer.get_reactor()
    fired = []
    holder = {}

    def callback(eventtime):
        fired.append(eventtime)
        reactor.unregister_timer(holder["timer"])
        return eventtime + 1.0

    holder["timer"] = reactor.register_timer(callback, reactor.monotonic() + 1.0)
    reactor.advance(1.0)
    reactor.advance(5.0)
    assert fired == [101.0]
    assert holder["timer"]["registered"] is False


def test_sd_origin_stays_true_through_nested_macro_dispatch(tmp_path):
    printer, _ = make_printer(CFG.format(sv=tmp_path / "vars.cfg"))
    gcode = printer.lookup_object("gcode")
    virtual_sd = printer.lookup_object("virtual_sdcard")
    seen = []

    def inner(gcmd):
        seen.append(("inner", virtual_sd.is_cmd_from_sd()))

    def outer(gcmd):
        seen.append(("outer-before", virtual_sd.is_cmd_from_sd()))
        gcode.run_script_from_command("INNER")
        seen.append(("outer-after", virtual_sd.is_cmd_from_sd()))

    gcode.register_command("INNER", inner)
    gcode.register_command("OUTER", outer)
    virtual_sd.run_sd_line(gcode, "OUTER")
    assert seen == [("outer-before", True), ("inner", True), ("outer-after", True)]
    assert virtual_sd.is_cmd_from_sd() is False

    seen[:] = []
    gcode.run("OUTER")
    assert seen == [("outer-before", False), ("inner", False), ("outer-after", False)]


def test_gcmd_error_is_command_error(tmp_path):
    printer, _ = make_printer(CFG.format(sv=tmp_path / "vars.cfg"))
    gcode = printer.lookup_object("gcode")
    gcode.register_command("BAR", lambda g: (_ for _ in ()).throw(g.error("bad %s" % g.get("X"))))
    with pytest.raises(FakeCommandError, match="bad 2"):
        gcode.run("BAR X=2")
    assert printer.command_error is FakeCommandError
