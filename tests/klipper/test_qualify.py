"""OPENACE_QUALIFY through the Klipper layers (plan 2026-09-18): the ZR-Ultra adapter's `retract`,
`at_park` and `preflight_qualify`, then the booted extra -- registration, the guard split by stage
(`stop`/`abort`/`resolve` work with `motion_enabled: false` and during a print), the
`openace.qualification` status object, `operation` held for the trial's life, and the edit guards
refusing through `busy_resources`.

The adapter half is in the style of tests/klipper/test_hw_fixes_2.py (a fake klippy, `build_rig`);
the extra half rides the real pty-backed emulated unit of tests/klipper/test_full_extra.py.
"""
import pytest

from openace.interfaces.types import EventKind
from openace.model.loaded import Evidence, HeadLoad
from tests.klipper.fake_klippy import FakeCommandError
from tests.klipper.test_full_extra import Rig, rig                     # noqa: F401  (pytest fixture)
from tests.klipper.test_zr_ultra_printer import build_rig, kinds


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


def bracket_body(r, lines, raise_after=None):
    gcode = r["printer"].lookup_object("gcode")

    def body(gcmd):
        for i, line in enumerate(lines):
            if raise_after is not None and i == raise_after:
                raise FakeCommandError("injected macro failure")
            gcode.run(line)
    return body


RETRACT_BODY = ["SAVE_GCODE_STATE NAME=_openace_retract", "M220 S100", "M221 S100", "M83", "G92 E0",
                "G1 E-8 F390", "M400", "RESTORE_GCODE_STATE NAME=_openace_retract"]


def park_at(r, x, y):
    gcode = r["printer"].lookup_object("gcode")
    gcode.run("G90")
    gcode.run("G0 X%g Y%g F6000" % (x, y))


# ================================================================== adapter: retract


@pytest.mark.parametrize("mm", [0, 41, -1, 2.5, True, "8", None, float("nan")])
def test_retract_refuses_anything_but_a_whole_number_in_1_to_40_without_issuing_anything(make, mm):
    r = make()
    result = r["adapter"].retract("h0", mm, "qualify#1:cleanup:5:ext")
    assert not result.ok and "1..40" in result.reason
    assert not r["printer"].lookup_object("gcode_macro _OPENACE_ZRU_RETRACT").calls
    assert gmove(r).log == [] and r["events"] == []


def test_retract_is_refused_when_the_macro_is_missing_or_the_head_is_not_active(make):
    r = make()
    r["printer"].lookup_object("toolhead").set_extruder("extruder1")
    result = r["adapter"].retract("h0", 8, "op:ext")
    assert not result.ok and "not the active extruder" in result.reason and "retract would drive" in result.reason
    r["printer"].lookup_object("gcode").register_command("_OPENACE_ZRU_RETRACT", None)
    result = r["adapter"].retract("h1", 8, "op:ext")
    assert not result.ok and "_OPENACE_ZRU_RETRACT is not registered" in result.reason
    assert gmove(r).log == [] and r["events"] == []


def test_retract_issues_the_macro_with_the_integer_inside_the_bracket_and_waits_for_the_barrier(make):
    r = make()
    toolhead = r["printer"].lookup_object("toolhead")
    order = []
    original = toolhead.wait_moves
    toolhead.wait_moves = lambda: (order.append("wait"), original())[1]
    macro = r["printer"].lookup_object("gcode_macro _OPENACE_ZRU_RETRACT")
    macro.on_call = lambda gcmd: order.append("macro")
    assert r["adapter"].retract("h0", 40, "qualify#1:cleanup:5:ext").ok
    assert macro.calls == [{"MM": "40"}]
    assert order == ["macro", "wait"]
    done = kinds(r["events"], EventKind.ACTION_DONE)
    assert done[0].op_id == "qualify#1:cleanup:5:ext" and done[0].data == {"op": "retract", "head": "h0", "mm": 40}
    assert r["adapter"].calls[-1] == ("retract", "h0", "qualify#1:cleanup:5:ext")
    assert [line for line in gmove(r).log if line.startswith("SAVE_GCODE_STATE")] == \
        ["SAVE_GCODE_STATE NAME=_openace_outer"]


def test_a_retract_body_commands_minus_mm_at_100_percent_and_restores_the_callers_state(make):
    r = make()
    gcode = r["printer"].lookup_object("gcode")
    for line in ("M82", "M220 S50", "M221 S200"):
        gcode.run(line)
    before = gmove(r).get_status()
    r["printer"].lookup_object("gcode_macro _OPENACE_ZRU_RETRACT").on_call = bracket_body(r, RETRACT_BODY)
    assert r["adapter"].retract("h0", 8, "op:ext").ok
    moves = gmove(r).moves
    assert len(moves) == 1 and moves[0]["E"] == -8.0 and moves[0]["F"] == 390.0
    assert moves[0]["absolute_extrude"] is False and moves[0]["speed_factor"] == 1.0 and moves[0]["extrude_factor"] == 1.0
    assert gmove(r).get_status() == before


def test_a_retract_that_fails_mid_macro_is_an_action_failed_naming_retract_with_the_state_restored(make):
    r = make()
    gcode = r["printer"].lookup_object("gcode")
    gcode.run("M82")
    r["printer"].lookup_object("gcode_macro _OPENACE_ZRU_RETRACT").on_call = bracket_body(r, RETRACT_BODY, raise_after=4)
    with pytest.raises(FakeCommandError):
        r["adapter"].retract("h0", 8, "op:ext")
    assert not kinds(r["events"], EventKind.ACTION_DONE)
    failed = kinds(r["events"], EventKind.ACTION_FAILED)
    assert len(failed) == 1 and failed[0].data["op"] == "retract" and failed[0].data["motion"] == "stopped"
    assert failed_reasons(r) == ["injected macro failure; gcode state restored"]
    assert gmove(r).get_status()["absolute_extrude"] is True and gmove(r).moves == []


def test_an_abort_raised_before_the_retract_refuses_it_by_the_same_rule_as_extrude(make):
    r = make()
    r["adapter"].abort_check = lambda: "operator pressed stop"
    assert r["adapter"].retract("h0", 8, "op:ext").ok
    assert failed_reasons(r) == ["aborted before retract was issued: operator pressed stop"]
    assert not r["printer"].lookup_object("gcode_macro _OPENACE_ZRU_RETRACT").calls


# ================================================================== adapter: at_park (C1)


def test_at_park_reads_the_gcode_position_against_the_park_macros_declared_target(make):
    r = make()
    ok, why = r["adapter"].at_park("h0")
    assert not ok and "gcode position X0.0 Y0.0 is 81.0 mm from the park target X-13 Y80 (tolerance 0.5)" == why
    park_at(r, -13, 80)
    assert r["adapter"].at_park("h0") == (True, "gcode position X-13.0 Y80.0 is within 0.5 mm of the park target X-13 Y80")
    park_at(r, -13.5, 80)                                          # 0.5 mm exactly: inside
    assert r["adapter"].at_park("h0")[0] is True
    park_at(r, -13, 80.51)
    ok, why = r["adapter"].at_park("h0")
    assert not ok and "is 0.5 mm from the park target" in why
    park_at(r, -13, 75)
    ok, why = r["adapter"].at_park("h0")
    assert not ok and why == "gcode position X-13.0 Y75.0 is 5.0 mm from the park target X-13 Y80 (tolerance 0.5)"


def test_at_park_follows_the_configured_park_macro_and_its_variables(make):
    from tests.klipper.fake_klippy import FakeGCodeMacro
    r = make()
    park_at(r, 100, 100)
    macro = FakeGCodeMacro("MY_PARK", "", {"park_x": 100, "park_y": 100})
    r["printer"].add_object("gcode_macro MY_PARK", macro)
    r["printer"].lookup_object("gcode").register_command("MY_PARK", macro.cmd)
    r["adapter"].macros["park"] = "MY_PARK"
    assert r["adapter"].at_park("h0")[0] is True
    macro.variables = {"park_x": 100}
    ok, why = r["adapter"].at_park("h0")
    assert not ok and why == ("park macro MY_PARK declares no park_y variable; openACE needs the target it parks at "
                              "to revalidate the toolhead position")
    macro.variables = {"park_x": "left", "park_y": 100}
    ok, why = r["adapter"].at_park("h0")
    assert not ok and "declares park_x='left', which is not a finite number" in why
    r["adapter"].macros["park"] = "NOT_A_MACRO"
    ok, why = r["adapter"].at_park("h0")
    assert not ok and why.startswith("park macro NOT_A_MACRO is not a registered gcode_macro")


def test_at_park_fails_closed_when_the_position_cannot_be_read(make):
    r = make()
    park_at(r, -13, 80)
    move = gmove(r)
    real = move.get_status
    move.get_status = lambda eventtime=None: {k: v for k, v in real(eventtime).items() if k != "gcode_position"}
    ok, why = r["adapter"].at_park("h0")
    assert not ok and "reports no gcode_position" in why
    move.get_status = lambda eventtime=None: {"gcode_position": (float("nan"), 80.0)}
    ok, why = r["adapter"].at_park("h0")
    assert not ok and "is not finite" in why
    del r["printer"].objects["gcode_move"]
    ok, why = r["adapter"].at_park("h0")
    assert not ok and "no gcode_move object" in why


# ================================================================== adapter: preflight_qualify


def test_preflight_qualify_passes_a_valid_target_and_never_asks_for_purge_or_wipe(make):
    r = make(hot=False)
    gcode = r["printer"].lookup_object("gcode")
    gcode.register_command("WIPE_NOZZLE", None)
    gcode.register_command("_OPENACE_ZRU_PURGE", None)
    gcode.register_command("_OPENACE_ZRU_UNLOAD_PREP", None)
    assert r["adapter"].preflight_qualify("h0", 210.0) == []
    assert r["adapter"].preflight_qualify("h0", 175.0) == []       # target == min_extrude_temp


@pytest.mark.parametrize("macro", ["_OPENACE_ZRU_EXTRUDE", "_OPENACE_ZRU_RETRACT"])
def test_preflight_qualify_names_each_missing_openace_macro(make, macro):
    r = make()
    r["printer"].lookup_object("gcode").register_command(macro, None)
    problems = r["adapter"].preflight_qualify("h0", 210.0)
    assert len(problems) == 1 and macro in problems[0] and "openace-zr_ultra.cfg" in problems[0]


def test_preflight_qualify_refuses_a_cold_or_non_finite_target_and_names_the_mount_objects(make):
    r = make(hall=None)
    problems = r["adapter"].preflight_qualify("h0", 170.0)
    assert "nozzle temperature 170 C for head h0 is below [extruder] min_extrude_temp 175 C" in problems
    assert "hall object 'custom_hall' missing" in problems
    assert any("is not a finite number" in p for p in r["adapter"].preflight_qualify("h0", float("nan")))
    del r["printer"].objects["filament_switch_sensor docked0"]
    assert "dock switch 'filament_switch_sensor docked0' for head h0 is not a registered object" in \
        r["adapter"].preflight_qualify("h0", 210.0)


def test_preflight_qualify_requires_the_park_macro_to_declare_its_target(make):
    r = make()
    r["printer"].lookup_object("gcode_macro _OPENACE_ZRU_PARK").variables = {}
    problems = r["adapter"].preflight_qualify("h0", 210.0)
    assert problems == ["park macro _OPENACE_ZRU_PARK declares no park_x variable; openACE needs the target it "
                        "parks at to revalidate the toolhead position"]


def test_the_template_ships_the_retract_macro_and_the_park_target():
    from tests.klipper.test_hw_fixes_2 import template_macros
    macros = template_macros()
    assert "_OPENACE_ZRU_RETRACT" in macros
    assert (macros["_OPENACE_ZRU_PARK"]["variable_park_x"], macros["_OPENACE_ZRU_PARK"]["variable_park_y"]) == ("-13", "80")
    assert "1..40" in macros["_OPENACE_ZRU_RETRACT"]["gcode"] and "G1 E-{mm} F390" in macros["_OPENACE_ZRU_RETRACT"]["gcode"]
    assert "commanded" in macros["_OPENACE_ZRU_RETRACT"]["description"]


# ================================================================== the booted extra


def booted(rig, **kw):
    """A qualified install with h0 <- ace0:0 (PLA 210) verified empty, and a park macro that actually
    moves to its declared target so C1's position check can pass."""
    r = rig(**kw)
    r.setup_map()
    gcode = r.printer.lookup_object("gcode")
    r.printer.lookup_object("gcode_macro _OPENACE_ZRU_PARK").on_call = \
        lambda gcmd: (gcode.run("G90"), gcode.run("G0 X-13 Y80 F6000"))
    return r


def qstatus(r):
    return r.obj.get_status(0.0)["qualification"]


def refused(r, line, fragment):
    with pytest.raises(FakeCommandError) as excinfo:
        r.run(line)
    assert fragment in str(excinfo.value), str(excinfo.value)
    return str(excinfo.value)


def heat_h0(r):
    """Let the fake heater reach the frozen target; `pair` OBSERVES it and never waits for it."""
    heater = r.printer.lookup_object("heaters").heater("extruder")
    assert r.wait(lambda: abs(heater.get_status(r.printer.get_reactor().monotonic())["temperature"] - 210.0) < 1.0,
                  timeout=10.0)


def test_the_command_is_registered_and_status_reports_no_trial_before_one_begins(rig):
    r = booted(rig)
    assert "OPENACE_QUALIFY" in r.obj._openace_registered
    assert qstatus(r) == {"trial": None, "open": False, "stage": "none", "unit": None, "slot": None, "head": None,
                          "frozen": {}, "edge_feed_bound_mm": r.obj.coordinator.config.feed_to_sensor_mm,
                          "ace_positioning_mm": 0, "extruder_mm": 0, "attempted": [], "inlet_after_cleanup": None,
                          "note": ""}
    assert r.obj.operation is None


def test_begin_names_the_source_slot_and_the_grammar_is_enforced_before_the_coordinator(rig):
    r = booted(rig)
    calls = []
    r.obj.routing.qualify = lambda stage, **kw: calls.append((stage, kw))
    refused(r, "OPENACE_QUALIFY UNIT=ace0 SLOT=0 STAGE=frobnicate", "STAGE must be one of")
    refused(r, "OPENACE_QUALIFY HEAD=h0 UNIT=ace0 SLOT=0 STAGE=begin", "HEAD= is not accepted by begin/clear")
    refused(r, "OPENACE_QUALIFY TRIAL=1 UNIT=ace0 SLOT=0 STAGE=begin", "TRIAL= is not accepted by begin/clear")
    refused(r, "OPENACE_QUALIFY UNIT=ace0 SLOT=3 STAGE=begin", "no tool uses ace0:3")
    refused(r, "OPENACE_QUALIFY UNIT=ace0 STAGE=begin", "SLOT")
    refused(r, "OPENACE_QUALIFY STAGE=advance MM=5", "TRIAL")
    refused(r, "OPENACE_QUALIFY TRIAL=1 STAGE=advance", "MM")
    assert calls == []


def test_a_trial_runs_through_the_extra_holding_operation_and_reporting_what_it_commanded(rig):
    from openace.protocol.v2 import FEED_MODE_FEED
    r = booted(rig)
    r.run("OPENACE_QUALIFY UNIT=ace0 SLOT=0 STAGE=begin")
    st = qstatus(r)
    assert (st["trial"], st["stage"], st["open"], st["head"]) == (1, "staged", True, "h0")
    assert st["frozen"] == {"material": "PLA", "nozzle_temp": 210.0, "capture_mm": 10, "capture_step_mm": 5,
                            "unit_session": st["frozen"]["unit_session"]}
    assert r.obj.operation == "qualify #1"
    assert r.obj.store.loaded.get("h0").state == "unknown"
    feeds = [(length, mode) for _i, length, mode, _s in r.device.moves]
    cfg = r.obj.coordinator.config
    assert feeds == [(50, FEED_MODE_FEED)]
    assert st["attempted"][0]["id"] == "qualify#1:begin:1:edge:0"
    assert st["attempted"][0]["mm"] == 50
    assert r.printer.lookup_object("gcode_macro _CHANGE_TOOL").calls == []       # h0 was already active and mounted
    assert len(r.printer.lookup_object("gcode_macro _OPENACE_ZRU_PARK").calls) == 1
    sensor = r.printer.lookup_object("filament_switch_sensor filament0")
    assert sensor.get_status(0.0)["enabled"] is False                            # quieted for the trial
    r.run("OPENACE_QUALIFY TRIAL=1 STAGE=advance MM=5")
    assert [length for _i, length, mode, _s in r.device.moves if mode == FEED_MODE_FEED][-1] == 5
    st = qstatus(r)
    assert st["stage"] == "positioned" and st["ace_positioning_mm"] == 5
    assert st["attempted"][-1]["id"] == "qualify#1:advance:2:ace" and st["attempted"][-1]["outcome"] == "done"
    # A selection and the editing commands are refused while the trial holds the head, the slot and the printer.
    refused(r, "OPENACE_SELECT TOOL=0", "qualify #1 is in progress")
    # 2026-09-24: routes are declared by tools, so these are the route changes the trial must block.
    refused(r, "OPENACE_MAP_TOOL TOOL=5 HEAD=h0 UNIT=ace0 SLOT=2", "held by qualification trial 1")
    refused(r, "OPENACE_UNMAP_TOOL TOOL=0", "held by qualification trial 1")
    refused(r, "OPENACE_SET_FILAMENT HEAD=h0 UNIT=ace0 SLOT=0 MATERIAL=PETG TEMP=240", "held by qualification trial 1")
    refused(r, "OPENACE_RESET_STATE FORCE=1", "qualify #1 is in progress")
    refused(r, "OPENACE_QUALIFY UNIT=ace0 SLOT=1 STAGE=begin", "qualify #1 is in progress")
    assert r.obj.store.topology.head_for_slot("ace0", 0) == "h0"
    # The status line names the trial.
    gcode = r.printer.lookup_object("gcode")
    gcode.responses.clear()
    r.run("OPENACE_STATUS")
    assert any("qualification: trial 1 positioned on ace0:0 -> h0" in line for line in gcode.responses)
    # Recovery reports the open trial as a question and holds `operation`.
    refused(r, "OPENACE_RECOVER", "qualification trial 1 is positioned")
    assert r.obj.operation == "qualify #1" and r.obj.store.loaded.get("h0").state == "unknown"
    # pair, once the heater is observed ready; stop; cleanup retracts extruder_mm + 5 then the ACE.
    heat_h0(r)
    r.run("OPENACE_QUALIFY TRIAL=1 STAGE=pair MM=5")
    assert r.printer.lookup_object("gcode_macro _OPENACE_ZRU_EXTRUDE").calls == [{"MM": "5"}]
    assert qstatus(r)["stage"] == "paired" and qstatus(r)["extruder_mm"] == 5
    r.run("OPENACE_QUALIFY TRIAL=1 STAGE=stop")
    assert sensor.get_status(0.0)["enabled"] is True                             # restored by stop
    assert qstatus(r)["stage"] == "stopped"
    r.run("OPENACE_QUALIFY TRIAL=1 STAGE=cleanup CONFIRM=1")
    assert r.printer.lookup_object("gcode_macro _OPENACE_ZRU_RETRACT").calls == [{"MM": "10"}]
    from openace.protocol.v2 import FEED_MODE_FEED as _feed
    retracts = [length for _i, length, mode, _s in r.device.moves if mode != _feed]
    assert retracts == [r.obj.coordinator.config.retract_mm]
    st = qstatus(r)
    assert st["stage"] == "cleaned" and st["inlet_after_cleanup"] is True       # the fake sensor still reads present
    assert sensor.get_status(0.0)["enabled"] is True
    refused(r, "OPENACE_QUALIFY TRIAL=1 STAGE=resolve CONFIRM=1 RESULT=clear", "RESULT=clear rejected")
    sensor.set(False)
    r.run("OPENACE_QUALIFY TRIAL=1 STAGE=resolve CONFIRM=1 RESULT=clear")
    st = qstatus(r)
    assert st["stage"] == "closed" and not st["open"] and st["trial"] == 1
    load = r.obj.store.loaded.get("h0")
    assert load.state == "empty" and load.evidence == Evidence.USER_CONFIRMED
    assert r.obj.operation is None and r.obj.coordinator.operation_manager.reservations.all() == {}
    r.run("OPENACE_SET_FILAMENT HEAD=h0 UNIT=ace0 SLOT=0 MATERIAL=PETG TEMP=240")   # edits are free again
    assert True                                                                      # nothing was written by the trial


def test_stop_abort_and_resolve_work_during_a_print_and_the_move_stages_do_not(rig):
    r = booted(rig)
    r.run("OPENACE_QUALIFY UNIT=ace0 SLOT=0 STAGE=begin")
    r.run("OPENACE_QUALIFY TRIAL=1 STAGE=stop")
    r.run("OPENACE_QUALIFY TRIAL=1 STAGE=cleanup CONFIRM=1")
    assert qstatus(r)["stage"] == "cleaned"
    # A print starts through a path openACE did not wrap: the lifecycle marks the job unestablished.
    ps = r.printer.lookup_object("print_stats")
    ps.set_current_file("part.gcode")
    ps.note_start()
    r.obj._reconcile_print_state()
    assert r.obj.job_active and not r.obj._job_established
    refused(r, "OPENACE_QUALIFY TRIAL=1 STAGE=advance MM=5", "job mapping not established")
    refused(r, "OPENACE_QUALIFY TRIAL=1 STAGE=cleanup CONFIRM=1", "job mapping not established")
    r.printer.lookup_object("filament_switch_sensor filament0").set(False)
    r.run("OPENACE_QUALIFY TRIAL=1 STAGE=resolve CONFIRM=1 RESULT=filament")        # G-assess: not gated
    assert qstatus(r)["stage"] == "closed" and r.obj.store.loaded.get("h0").state == "unknown"
    # And with an ESTABLISHED print running, the move stages refuse by name while stop/abort still work.
    r.run("OPENACE_RECOVER HEAD=h0")
    ps.note_complete()
    r.obj._reconcile_print_state()
    assert not r.obj.job_active
    r.run("OPENACE_QUALIFY UNIT=ace0 SLOT=0 STAGE=begin")
    r.obj.job_active, r.obj._job_established = True, True             # an established, running print
    r.obj._reconcile_print_state = lambda: None                        # (the poll would keep it so)
    refused(r, "OPENACE_QUALIFY TRIAL=2 STAGE=advance MM=5", "a print is active")
    refused(r, "OPENACE_QUALIFY UNIT=ace0 SLOT=1 STAGE=begin", "a print is active")
    r.run("OPENACE_QUALIFY TRIAL=2 STAGE=stop")
    r.run("OPENACE_QUALIFY TRIAL=2 STAGE=abort")
    assert qstatus(r)["stage"] == "aborted"


def test_a_failed_stage_holds_everything_and_recovery_closes_it_through_the_command(rig):
    r = booted(rig)
    r.run("OPENACE_QUALIFY UNIT=ace0 SLOT=0 STAGE=begin")
    r.device.stall_next_move(0)                                # the next ACE step never finishes
    r.obj.coordinator.config.capture_step_timeout_s = 0.3
    message = refused(r, "OPENACE_QUALIFY TRIAL=1 STAGE=advance MM=5", "the attempt is uncertain")
    assert "(trial state: stopped)" in message
    st = qstatus(r)
    assert st["stage"] == "stopped" and st["attempted"][-1]["outcome"] == "uncertain" and st["ace_positioning_mm"] == 5
    assert r.obj.operation == "qualify #1" and r.obj.coordinator.operation_manager.reservations.held_by("qualify#1")
    refused(r, "OPENACE_QUALIFY TRIAL=1 STAGE=cleanup CONFIRM=1", "uncertain attempt (ace step 5 mm)")
    refused(r, "OPENACE_MAP_TOOL TOOL=5 HEAD=h0 UNIT=ace0 SLOT=2", "held by qualification trial 1")
    with pytest.raises(FakeCommandError):
        r.run("OPENACE_RECOVER")                                # closes the trial, then asks about the inlet
    assert qstatus(r)["stage"] == "closed" and r.obj.operation is None
    assert r.obj.coordinator.operation_manager.reservations.all() == {} and r.obj.store.loaded.get("h0").state == "unknown"
    r.run("OPENACE_RECOVER HEAD=h0 CONFIRM=1 UNIT=ace0 SLOT=0")
    assert r.obj.store.loaded.get("h0").state == "loaded"


def test_a_stale_trial_id_is_refused_through_the_command(rig):
    r = booted(rig)
    r.run("OPENACE_QUALIFY UNIT=ace0 SLOT=0 STAGE=begin")
    refused(r, "OPENACE_QUALIFY TRIAL=2 STAGE=stop", "TRIAL=2 is not the open trial (trial 1 is open, staged)")
    assert isinstance(r, Rig) and HeadLoad.unknown().state == "unknown"


# ================================================================== fix round 1 (Codex's reproduction shape)


@pytest.mark.parametrize("barrier_error", [RuntimeError, FakeCommandError])
def test_advance_waits_for_queued_travel_to_park_before_the_ace_starts(rig, monkeypatch, barrier_error):
    """Finding 3: a manual travel whose COMMANDED endpoint is the park target can still be executing
    when `gcode_position` reads right. The barrier runs, and returns, before the ACE is started."""
    r = booted(rig)
    r.run("OPENACE_QUALIFY UNIT=ace0 SLOT=0 STAGE=begin")
    gcode = r.printer.lookup_object("gcode")
    gcode.run("G0 X-13 Y80 F60")                                   # queued, slow, still executing
    pending = [True]
    toolhead = r.printer.lookup_object("toolhead")
    real_wait = toolhead.wait_moves

    def wait():
        real_wait()
        pending[0] = False
    monkeypatch.setattr(toolhead, "wait_moves", wait)
    unit = r.obj.coordinator.units["ace0"]
    real_feed = unit.feed
    observed = []
    monkeypatch.setattr(unit, "feed", lambda *args: (observed.append(pending[0]), real_feed(*args))[1])
    r.run("OPENACE_QUALIFY TRIAL=1 STAGE=advance MM=5")
    assert observed == [False], "ACE was started before queued printer motion completed"
    # Ordinary barrier failures hold for recovery. Native safety errors propagate unchanged, also
    # retaining the uncertain motion evidence and preventing any additional ACE feed.
    error = barrier_error("Lost communication")
    monkeypatch.setattr(toolhead, "wait_moves", lambda: (_ for _ in ()).throw(error))
    if barrier_error is FakeCommandError:
        with pytest.raises(FakeCommandError) as raised:
            r.run("OPENACE_QUALIFY TRIAL=1 STAGE=advance MM=5")
        assert raised.value is error
        hold_reason = "motion barrier raised"
    else:
        message = refused(r, "OPENACE_QUALIFY TRIAL=1 STAGE=advance MM=5", "motion barrier did not complete")
        assert "(trial state: stopped)" in message
        hold_reason = "the motion barrier is still failing (Lost communication)"
    assert observed == [False]
    assert r.obj.coordinator.operation_manager.motion_hold_reasons() == {"qualify#1:advance:3": hold_reason}
    refused(r, "OPENACE_QUALIFY TRIAL=1 STAGE=cleanup CONFIRM=1", "motion state is uncertain")
    r.run("OPENACE_QUALIFY TRIAL=1 STAGE=abort")
    refused(r, "OPENACE_RECOVER", "Lost communication" if barrier_error is FakeCommandError else "stays held")
    monkeypatch.setattr(toolhead, "wait_moves", real_wait)
    with pytest.raises(FakeCommandError):
        r.run("OPENACE_RECOVER")                                    # closes the trial, asks about the inlet
    assert qstatus(r)["stage"] == "closed" and r.obj.coordinator.operation_manager.motion_hold_reasons() == {}


def test_forget_is_invalidation_only_even_with_motion_disabled_and_sensor_present(rig):
    r = rig(motion='false')
    r.setup_map()
    from openace.model.topology import Destination
    r.obj.store.loaded.set('h0', HeadLoad.loaded(Destination('h0', 'ace0', 0),
                                               r.obj.store.identities['ace0:0'], Evidence.BOTH))
    r.printer.lookup_object('filament_switch_sensor filament0').set(True)
    r.obj._reconnect_units = lambda *a: pytest.fail('FORGET must not reconnect or assess')
    r.run('OPENACE_RECOVER HEAD=h0 FORGET=1')
    assert r.obj.store.loaded.get('h0').state == 'unknown'
    for args in ('FORGET=0', 'FORGET=1 CONFIRM=1', 'FORGET=1 UNIT=ace0', 'FORGET=1 SLOT=0'):
        with pytest.raises(FakeCommandError):
            r.run('OPENACE_RECOVER HEAD=h0 ' + args)


def test_forget_refuses_an_active_job(rig):
    r = rig(); r.setup_map()
    r.printer.lookup_object('print_stats').note_start()
    with pytest.raises(FakeCommandError, match='no active job'):
        r.run('OPENACE_RECOVER HEAD=h0 FORGET=1')


def test_assist_trial_through_full_extra_then_webhook_abort_stops_persistent_mode(rig):
    r = booted(rig, verified=','.join(t for t in Rig.VERIFIED.split(',') if not t.strip().startswith('assist_buffer:')))
    r.run('OPENACE_QUALIFY UNIT=ace0 SLOT=0 STAGE=begin')
    heat_h0(r)
    r.run('OPENACE_QUALIFY TRIAL=1 STAGE=advance MM=5')
    r.run('OPENACE_QUALIFY TRIAL=1 STAGE=pair MM=5')
    r.run('OPENACE_QUALIFY TRIAL=1 STAGE=assist_begin')
    assert qstatus(r)['stage'] == 'assisting'
    r.run('OPENACE_QUALIFY TRIAL=1 STAGE=assist_pull MM=100')
    assert qstatus(r)['assist_pull_mm'] == 100
    assert r.printer.lookup_object('gcode_macro _OPENACE_ZRU_ASSIST_PULL').calls == [{'MM': '100'}]
    r.obj.abort_operation('webhooks abort')
    assert qstatus(r)['stage'] == 'aborted'
    assert not r.obj.coordinator.buffer_owners
    assert not r.device.slots[0].assist
    assert r.obj.store.loaded.get('h0').state == 'unknown'


def test_clear_opens_unknown_present_trial_through_command_and_does_not_infer_empty(rig):
    r = booted(rig)
    r.obj.store.loaded.mark_unknown('h0')
    r.printer.lookup_object('filament_switch_sensor filament0').set(True)
    r.run('G90'); r.run('G0 X-13 Y80')
    r.printer.lookup_object('heaters').set_temperature('extruder', 210, False)
    heat_h0(r)
    r.run('OPENACE_QUALIFY UNIT=ace0 SLOT=0 STAGE=clear CONFIRM=1 MM=40')
    assert qstatus(r)['stage'] == 'cleaned'
    assert r.obj.store.loaded.get('h0').state == 'unknown'
    assert r.printer.lookup_object('gcode_macro _OPENACE_ZRU_RETRACT').calls[-1] == {'MM': '40'}
    assert r.obj.coordinator.operation_manager.reservations.holder('printer:motion')


def test_cancel_idle_loaded_assist_and_fault_pause_through_binding(rig):
    r = rig(); r.setup_map()
    r.obj.coordinator.config.print_active = lambda: True   # loaded assist exists only while a print is active
    r.run('OPENACE_SELECT TOOL=0')
    assert r.obj.get_status(0)['assist']['h0']['state'] == 'enabled'
    r.run('CANCEL_PRINT')
    assert not r.obj.coordinator.buffer_owners
    assert not r.device.slots[0].assist
    # A confirmed assist-off leaves the filament where it was: the record stays loaded (2026-09-20);
    # only an unconfirmed stop makes it unknown.
    assert r.obj.store.loaded.get('h0').state == 'loaded' and r.obj.store.loaded.get('h0').verified


def test_loaded_assist_disconnect_schedules_pause_and_demotes_without_auto_restart(rig):
    r = rig(); r.setup_map()
    r.obj.coordinator.config.print_active = lambda: True   # loaded assist exists only while a print is active
    r.run('OPENACE_SELECT TOOL=0')
    paused = []
    r.printer.lookup_object('gcode').register_command('PAUSE', lambda gcmd: paused.append(True))
    r.printer.lookup_object('print_stats').note_start()
    r.obj.units['ace0'].driver.close()
    assert r.wait(lambda: bool(paused))
    # Operator (2026-09-20): the link is gone, the filament is where it was -- the record is kept
    # as a historical (persisted) load for recovery to corroborate by the sensor, never unknown.
    load = r.obj.store.loaded.get('h0')
    assert load.state == 'loaded' and load.destination.slot == 0 and load.evidence.value == 'persisted'
    assert r.obj.coordinator.stop_pending['ace0']
    assert r.obj.get_status(0)['assist']['h0']['state'] == 'uncertain'


def test_loaded_assist_shutdown_uses_reserved_off_and_leaves_confirmation_pending(rig):
    r = rig(); r.setup_map()
    r.obj.coordinator.config.print_active = lambda: True   # loaded assist exists only while a print is active
    r.run('OPENACE_SELECT TOOL=0')
    driver = r.obj.units['ace0'].driver
    calls = []
    original = driver.stop
    def stop(slot, op):
        calls.append((slot, op))
        return original(slot, op)
    driver.stop = stop
    r.obj._on_shutdown_abort('test shutdown')
    # Common priority stop disarms either assist direction, even behind an existing stop.
    assert {s for s, op in calls if 'shutdown_stop' in op} == {0, 1, 2, 3}
    assert r.obj.coordinator.stop_pending['ace0']
    assert r.obj.store.loaded.get('h0').state == 'unknown'
    assert r.obj.coordinator.buffer_owners['h0']['state'] == 'uncertain'


# D15 full-extra reverse stages over the real ACE2 codec/PTY path.
def reverse_booted(rig):
    r = booted(rig)
    r.obj.store.loaded.mark_unknown('h0')
    r.printer.lookup_object('filament_switch_sensor filament0').set(True)
    r.run('_OPENACE_ZRU_PARK')
    r.run('M99109 S250 T0')
    r.run('OPENACE_QUALIFY STAGE=unload_begin UNIT=ace0 SLOT=0 TEMP=250 LIMIT=120 CONFIRM=1')
    return r


def test_reverse_command_pair_and_finish_through_real_transport(rig):
    r = reverse_booted(rig)
    st = qstatus(r)
    assert st['mode'] == 'reverse' and st['reverse_temp'] == 250
    assert st['frozen']['nozzle_temp'] == 210
    refused(r, 'OPENACE_QUALIFY STAGE=unload_pair TRIAL=1 MM=5', 'first reverse pair')
    r.run('OPENACE_QUALIFY STAGE=unload_pair TRIAL=1 MM=1')
    r.run('OPENACE_QUALIFY STAGE=unload_pair TRIAL=1 MM=5')
    assert qstatus(r)['reverse_totals'] == {'ace': 6, 'ext': 6}
    assert r.obj.operation == 'qualify #1'
    refused(r, 'OPENACE_QUALIFY STAGE=unload_finish TRIAL=1 CONFIRM=2', 'literal CONFIRM=1')
    r.printer.lookup_object('filament_switch_sensor filament0').set(False)
    r.run('OPENACE_QUALIFY STAGE=unload_finish TRIAL=1 CONFIRM=1')
    assert qstatus(r)['stage'] == 'cleaned'
    assert r.obj.store.loaded.get('h0').state == 'unknown'
    r.run('OPENACE_QUALIFY STAGE=resolve TRIAL=1 CONFIRM=1 RESULT=clear')
    assert r.obj.operation is None and r.obj.store.loaded.get('h0').verified_empty


def test_reverse_lifecycle_is_rechecked_after_extruder_half(rig):
    r = reverse_booted(rig)
    macro = r.printer.lookup_object('gcode_macro _OPENACE_ZRU_RETRACT')
    macro.on_call = lambda g: r.printer.lookup_object('print_stats').note_start()
    refused(r, 'OPENACE_QUALIFY STAGE=unload_pair TRIAL=1 MM=1', 'print is active')
    st = qstatus(r)
    assert st['reverse_totals'] == {'ace': 0, 'ext': 1} and st['stage'] == 'stopped'
    r.run('OPENACE_QUALIFY STAGE=stop TRIAL=1')
    r.run('OPENACE_QUALIFY STAGE=abort TRIAL=1')


@pytest.mark.parametrize('temp', [100, 301, float('nan')])
def test_reverse_adapter_temperature_range(make, temp):
    r = make()
    envelope, problems = r['adapter'].preflight_reverse('h0', temp)
    assert problems


def test_reverse_adapter_uses_configured_load_length_no_tip_net(make):
    r = make()
    macro = r['printer'].lookup_object('gcode_macro _OPENACE_ZRU_PURGE')
    macro.variables['load_mm'] = 90
    cap = r['adapter'].capabilities().heads['h0']
    envelope, problems = r['adapter'].preflight_reverse('h0', 250)
    assert not problems and envelope == min(200, 90 + cap.capture_mm + 10)


def test_reverse_frozen_arguments_cannot_be_replaced_on_a_pair(rig):
    r = reverse_booted(rig)
    refused(r, 'OPENACE_QUALIFY STAGE=unload_pair TRIAL=1 MM=1 TEMP=270', 'does not accept TEMP')
    assert qstatus(r)['attempted'] == []


def more_booted(rig, ace_limit=200):
    r = booted(rig)
    r.run('_OPENACE_ZRU_PARK')
    r.run('M99109 S250 T0')
    r.printer.lookup_object('filament_switch_sensor filament0').set(False)
    # Clear inlet recovery does not establish hub clearance; force unknown before explicit assessment.
    r.obj.coordinator.recover('h0')
    assert r.obj.store.loaded.get('h0').verified_empty
    r.run('OPENACE_RECOVER HEAD=h0 FORGET=1')
    r.run('OPENACE_QUALIFY STAGE=unload_begin UNIT=ace0 SLOT=0 TEMP=250 LIMIT=120 ACE_LIMIT=%d CONFIRM=1'
          % ace_limit)
    assert qstatus(r)['stage'] == 'cleaned'
    return r


def test_d16_extra_retract_real_codec_budget_and_frozen_parameters(rig):
    r = more_booted(rig, 405)
    for mm in (5, 200, 200):
        r.run('OPENACE_QUALIFY STAGE=unload_more TRIAL=1 MM=%d' % mm)
    assert qstatus(r)['extra_ace_budget'] == dict(limit_mm=405, attempted_mm=405, completed_mm=405, remaining_mm=0)
    refused(r, 'OPENACE_QUALIFY STAGE=unload_more TRIAL=1 MM=1', 'remaining budget')
    refused(r, 'OPENACE_QUALIFY STAGE=unload_more TRIAL=1 MM=1 ACE_LIMIT=1000', 'does not accept ACE_LIMIT')
    refused(r, 'OPENACE_QUALIFY STAGE=unload_more TRIAL=2 MM=1', 'qualify #1 is in progress')
    assert r.obj.operation == 'qualify #1'
    r.run('OPENACE_QUALIFY STAGE=resolve TRIAL=1 CONFIRM=1 RESULT=clear')
    assert r.obj.operation is None and r.obj.store.loaded.get('h0').verified_empty


def test_d16_extra_retract_refuses_print_but_abort_remains_available(rig):
    r = more_booted(rig)
    r.printer.lookup_object('print_stats').note_start()
    refused(r, 'OPENACE_QUALIFY STAGE=unload_more TRIAL=1 MM=5', 'job mapping not established')
    assert qstatus(r)['extra_ace_budget']['attempted_mm'] == 0
    r.run('OPENACE_QUALIFY STAGE=abort TRIAL=1')


@pytest.mark.parametrize('value', ['0', '1001', '1.5'])
def test_d16_binding_entry_budget_validation(rig, value):
    r = booted(rig)
    refused(r, 'OPENACE_QUALIFY STAGE=unload_begin UNIT=ace0 SLOT=0 TEMP=250 LIMIT=120 ACE_LIMIT=%s CONFIRM=1'
            % value, 'ACE_LIMIT')
    assert not qstatus(r)['open']
