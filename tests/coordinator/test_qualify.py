from openace.interfaces.types import ASSIST_BUFFER, AssistCaps
"""Capture qualification (plan 2026-09-18): every row of the one transition table, the guard split,
C1 revalidation, C4 accounting, C2 sensor quiet, TRIAL binding, recovery's one outcome and every
listed exit -- on the simulators, without a restart.

The rig (tests/conftest.py): h0 <- ace0:0 (PLA 210), capture_mm 23, capture_step_mm 5, heads
verified empty, filament reaches the inlet sensor after 300 mm of feed. Nothing here asserts what
happened physically: the trial reports what it COMMANDED.
"""
import dataclasses

import pytest

from openace.coordinator.select import Coordinator
from openace.interfaces.types import OpResult
from openace.model.loaded import Evidence, FilamentIdentity, HeadLoad
from openace.model.topology import Destination

TRIAL_KEYS = ["head:h0", "printer:motion", "unit:ace0"]


def begin(rig, unit="ace0", slot=0):
    return rig["coord"].qualify("begin", unit=unit, slot=slot)


def stage(rig, name, trial=1, **kw):
    return rig["coord"].qualify(name, trial=trial, **kw)


def status(rig):
    return rig["coord"].qualification_status()


def held(rig, op="qualify#1"):
    return rig["coord"].operation_manager.reservations.held_by(op)


def recover_closes(rig):
    """Recovery closes the trial; whether it is then satisfied about the head is a separate question
    (filament left at the inlet is asked about, exactly as after a failed selection)."""
    report = rig["coord"].recover()
    assert any(a.startswith("closed qualification trial") for a in report.applied), report
    assert rig["coord"].current_trial() is None
    return report


def no_set_temp_during(rig, fn):
    """Run `fn` with `set_temp` recording: C1 is observation-only and must never call it."""
    printer = rig["printer"]
    calls = []
    real = printer.set_temp
    printer.set_temp = lambda head, target, op: (calls.append((head, target, op)), real(head, target, op))[1]
    try:
        out = fn()
    finally:
        printer.set_temp = real
    return out, calls


def positioned(rig, mm=5, trial=1):
    out = begin(rig)
    assert out.ok and out.trial == trial, out
    out = stage(rig, "advance", trial=trial, mm=mm)
    assert out.ok, out.reason
    return out


def paired(rig, trial=1):
    positioned(rig, trial=trial)
    out = stage(rig, "pair", trial=trial, mm=3)
    assert out.ok, out.reason
    return out


# ================================================================== begin


def test_begin_freezes_the_trial_and_stages_it_with_an_edge_feed_and_the_sensor_quiet(rig):
    coord, printer, unit = rig["coord"], rig["printer"], rig["unit"]
    out = begin(rig)
    assert out.ok, out.reason
    assert (out.trial, out.state, out.op_id) == (1, "staged", "qualify#1:begin:1")
    st = status(rig)
    assert st["trial"] == 1 and st["open"] and st["stage"] == "staged"
    assert (st["unit"], st["slot"], st["head"]) == ("ace0", 0, "h0")
    assert st["frozen"] == {"material": "PLA", "nozzle_temp": 210.0, "capture_mm": 23, "capture_step_mm": 5,
                            "unit_session": 1}
    assert st["edge_feed_bound_mm"] == coord.config.feed_to_sensor_mm
    assert st["attempted"] == [{"id": "qualify#1:begin:1:edge:0", "motor": "ace", "mm": 1000, "outcome": "done",
                                "kind": "edge"}]
    assert st["ace_positioning_mm"] == 0 and st["extruder_mm"] == 0 and st["inlet_after_cleanup"] is None
    # reserve; select (mount evidence); park; quiet; set_temp non-blocking; edge feed to the sensor; confirmed stop
    assert held(rig) == TRIAL_KEYS
    calls = [c[0] for c in printer.calls]
    assert calls[:4] == ["select_head", "park", "set_temp", "set_temp"][:4] or calls[:3] == ["select_head", "park", "set_temp"]
    assert printer.sensor_calls == [("quiet", "h0")] and printer.quieted == {"h0": True}
    assert [c for c in printer.calls if c[0] == "set_temp"] == [("set_temp", "h0", "qualify#1:begin:1:heat")]
    assert unit.moves == [("feed", 0, 1000, "qualify#1:begin:1:edge:0")]
    assert unit.calls[-1] == ("stop", 0, "qualify#1:begin:1:edge:0:stop")
    assert printer.snapshot().sensors["h0"] is True
    assert rig["loaded"].get("h0").state == "unknown"                # unknown from begin until resolve
    assert coord.operation_manager.heads_status() == {} and not coord.stop_pending.get("ace0")
    assert not any(c[0] in ("finish_load", "extrude") for c in printer.calls)


def test_begin_does_not_wait_for_the_heater(rig):
    rig["printer"]._rate = 0.001                                   # the heater all but stops
    out = begin(rig)
    assert out.ok, out.reason
    assert rig["printer"].snapshot().temps["h0"][1] == 210.0 and rig["printer"].snapshot().temps["h0"][0] < 100


def test_begin_derives_the_head_from_the_tools_and_refuses_an_unrouted_slot(rig):
    out = begin(rig, "ace0", 3)
    assert out.ok and status(rig)["head"] == "h1"
    assert held(rig) == ["head:h1", "printer:motion", "unit:ace0"]
    stage(rig, "abort")
    recover_closes(rig)
    # 2026-09-24: a tool IS the route, so removing h1's tools is what leaves ace0:3 with no known head.
    for tool, d in list(rig["default"].assigned().items()):
        if d.head == "h1":
            rig["default"].unassign(tool, rig["topo"])
    out = begin(rig, "ace0", 3)
    assert not out.ok and "no tool uses ace0:3" in out.reason
    out = begin(rig, "nope", 0)
    assert not out.ok and "no unit 'nope'" in out.reason


@pytest.mark.parametrize("broken,fragment", [
    ("unverified", "head h0 is unknown (none), not verified empty"),
    ("no_spool", "slot ace0:0 is empty"),
    ("stop_pending", "unit ace0 has an unresolved stop"),
    ("disconnected", "unit ace0 is not connected"),
    ("capture_mm", "[openace_head h0] capture_mm is not set"),
    ("step", "capture_step_mm must be a whole number of millimetres in 1..10"),
    ("sensor", "no presence sensor"),
    ("no_temp", "no nozzle temperature for h0"),
    ("cold", "load target 150 C for head h0 is below min_extrude_temp"),
    ("no_extrude", "printer adapter has no extrude"),
    ("no_retract", "printer adapter has no retract"),
    ("no_settle", "PrinterSim printer adapter has no settle_motion"),
    ("op_in_flight", "an operation is in flight (select-9)"),
])
def test_begin_refuses_by_name_before_anything_moves(rig, monkeypatch, broken, fragment):
    coord, printer, unit = rig["coord"], rig["printer"], rig["unit"]
    caps = printer.capabilities().heads
    if broken == "unverified":
        rig["loaded"].mark_unknown("h0")
    elif broken == "no_spool":
        unit.remove(0)
    elif broken == "stop_pending":
        coord._mark_stop_pending("ace0")
    elif broken == "disconnected":
        unit.disconnect()
    elif broken == "capture_mm":
        caps["h0"] = dataclasses.replace(caps["h0"], capture_mm=0)
    elif broken == "step":
        caps["h0"] = dataclasses.replace(caps["h0"], capture_step_mm=11)
    elif broken == "sensor":
        caps["h0"] = dataclasses.replace(caps["h0"], toolhead_sensor=False)
    elif broken == "no_temp":
        rig["identities"]["ace0:0"] = FilamentIdentity("PLA", "#FF0000", 0, 60)
    elif broken == "cold":
        rig["identities"]["ace0:0"] = FilamentIdentity("PLA", "#FF0000", 150, 60)
    elif broken == "no_extrude":
        monkeypatch.setattr(printer, "extrude", None)
    elif broken == "no_retract":
        monkeypatch.setattr(printer, "retract", None)
    elif broken == "no_settle":
        monkeypatch.delattr(type(printer), "settle_motion")             # the sim class has it; this one loses it
    elif broken == "op_in_flight":
        coord.operation_manager.ensure("select-9", "h1")
    printer.calls.clear()
    out = begin(rig)
    assert not out.ok and fragment in out.reason, out.reason
    assert out.trial is None and status(rig)["trial"] is None
    assert printer.calls == [] and unit.moves == []
    if broken == "stop_pending":
        assert coord.operation_manager.reservations.holder("unit:ace0") == "stop:ace0"
    else:
        assert coord.operation_manager.reservations.all() == {}
    assert printer.sensor_calls == []


def test_preflight_never_requires_purge_wipe_purge_units_or_the_capture_token(rig):
    """Q-preflight asks for change_tool and park only; the token is what the trial earns."""
    printer = rig["printer"]
    caps = printer.capabilities().heads
    caps["h0"] = dataclasses.replace(caps["h0"])
    asked = []
    printer.preflight = lambda actions: (asked.append(tuple(actions)), [])[1]
    out = begin(rig)
    assert out.ok, out.reason
    assert asked == [("change_tool", "park")]


def test_a_second_begin_is_refused_while_a_trial_holds_resources(rig):
    assert begin(rig).ok
    out = begin(rig, "ace0", 1)
    assert not out.ok and "qualification trial 1 is staged; it must end" in out.reason
    assert "STAGE=advance / STAGE=stop / STAGE=abort" in out.reason
    stage(rig, "abort")
    out = begin(rig, "ace0", 1)
    assert not out.ok and "trial 1 is aborted" in out.reason and "OPENACE_RECOVER" in out.reason


def test_trial_ids_are_monotonic_and_op_ids_never_reuse_k(rig):
    coord = rig["coord"]
    assert begin(rig).trial == 1
    assert stage(rig, "abort").ok
    recover_closes(rig)
    rig["loaded"].set("h0", HeadLoad.empty(Evidence.TOOLHEAD_SENSOR))
    rig["printer"].set_sensor("h0", False)
    out = begin(rig)
    assert out.trial == 2 and out.op_id == "qualify#2:begin:1"
    assert stage(rig, "advance", trial=2, mm=5).op_id == "qualify#2:advance:2"
    assert stage(rig, "stop", trial=2).op_id == "qualify#2:stop:3"
    assert stage(rig, "stop", trial=2).op_id == "qualify#2:stop:4"
    ks = [int(op.split(":")[2]) for op in coord._trial.stage_ops]
    assert ks == sorted(set(ks))


def test_a_selection_failure_in_begin_leaves_the_trial_stopped_with_reservations_held(rig):
    printer = rig["printer"]
    printer._active = "h1"
    printer.fail_next("select_head")
    out = begin(rig)
    assert not out.ok and out.state == "stopped" and "selection failed" in out.reason
    assert held(rig) == TRIAL_KEYS and rig["unit"].moves == []
    assert status(rig)["attempted"] == [] and not status(rig)["note"].startswith("staged")


def test_edge_feed_exhaustion_records_both_completed_bounds_and_stops(rig):
    unit, coord = rig["unit"], rig["coord"]
    unit.filament_reaches_head_at_mm[0] = 5000
    out = begin(rig)
    assert not out.ok and out.state == "stopped"
    assert "distance budget exhausted" in out.reason
    st = status(rig)
    assert st["attempted"] == [
        {"id": "qualify#1:begin:1:edge:0", "motor": "ace", "mm": 1000, "outcome": "done", "kind": "edge"},
        {"id": "qualify#1:begin:1:edge:1", "motor": "ace", "mm": 200, "outcome": "done", "kind": "edge"},
    ]
    assert st["ace_positioning_mm"] == 0                          # the edge feed is not positioning
    assert held(rig) == TRIAL_KEYS
    assert rig["printer"].sensor_calls == [("quiet", "h0"), ("restore", "h0")]
    assert unit.calls[-1] == ("stop", 0, "qualify#1:begin:1:stop")
    assert coord.stop_pending.get("ace0") is False or coord.stop_pending.get("ace0") is None
    out = stage(rig, "advance", mm=5)
    assert not out.ok and "stopped" in out.reason


# ================================================================== advance / pair


def test_advance_commands_one_bounded_ace_feed_with_a_confirmed_stop(rig):
    unit = rig["unit"]
    out = positioned(rig)
    assert (out.state, out.op_id) == ("positioned", "qualify#1:advance:2")
    assert unit.moves[-1] == ("feed", 0, 5, "qualify#1:advance:2:ace")
    assert unit.calls[-1] == ("stop", 0, "qualify#1:advance:2:ace:stop")
    st = status(rig)
    assert st["ace_positioning_mm"] == 5 and st["extruder_mm"] == 0
    assert st["attempted"][-1] == {"id": "qualify#1:advance:2:ace", "motor": "ace", "mm": 5, "outcome": "done",
                                   "kind": "step"}
    assert rig["printer"].extrudes == []
    assert stage(rig, "advance", mm=5).ok and status(rig)["ace_positioning_mm"] == 10


@pytest.mark.parametrize("mm,fragment", [(0, "1..5"), (6, "1..5"), (2.5, "1..5"), (True, "1..5"), (None, "1..5"),
                                         ("5", "1..5")])
def test_advance_and_pair_refuse_an_mm_outside_1_to_capture_step_mm_or_not_whole(rig, mm, fragment):
    positioned(rig)
    for name in ("advance", "pair"):
        out = stage(rig, name, mm=mm)
        assert not out.ok and fragment in out.reason and "frozen capture_step_mm" in out.reason
    assert status(rig)["stage"] == "positioned" and len(rig["unit"].moves) == 2


def test_the_positioning_bound_is_capture_mm_counting_uncertain_attempts(rig, monkeypatch):
    coord, unit = rig["coord"], rig["unit"]
    positioned(rig)
    assert stage(rig, "advance", mm=5).ok and stage(rig, "advance", mm=5).ok and stage(rig, "advance", mm=5).ok
    assert status(rig)["ace_positioning_mm"] == 20
    out = stage(rig, "advance", mm=5)
    assert not out.ok and "20 mm commanded so far + 5 would exceed the frozen capture_mm 23" in out.reason
    assert stage(rig, "advance", mm=3).ok and status(rig)["ace_positioning_mm"] == 23
    out = stage(rig, "pair", mm=1)
    assert not out.ok and "23 mm commanded so far + 1 would exceed" in out.reason


def test_pair_runs_the_capture_pair_exactly_as_the_load_does(rig):
    printer, unit = rig["printer"], rig["unit"]
    out = paired(rig)
    assert (out.state, out.op_id) == ("paired", "qualify#1:pair:3")
    assert unit.moves[-1] == ("feed", 0, 3, "qualify#1:pair:3:ace")
    assert unit.calls[-1] == ("stop", 0, "qualify#1:pair:3:ace:stop")
    assert printer.extrudes == [("h0", 3, "qualify#1:pair:3:ext")]
    st = status(rig)
    assert st["ace_positioning_mm"] == 8 and st["extruder_mm"] == 3
    assert [a["id"] for a in st["attempted"]] == ["qualify#1:begin:1:edge:0", "qualify#1:advance:2:ace",
                                                  "qualify#1:pair:3:ace", "qualify#1:pair:3:ext"]
    assert len(set(a["id"] for a in st["attempted"])) == 4
    assert rig["loaded"].get("h0").state == "unknown"
    assert not any(c[0] == "finish_load" for c in printer.calls)


def test_pair_is_accepted_from_positioned_only(rig):
    assert begin(rig).ok
    out = stage(rig, "pair", mm=3)
    assert not out.ok and "trial 1 is staged; pair is accepted from positioned only" in out.reason
    assert rig["printer"].extrudes == []


# ================================================================== C1 revalidation


def c1_case(rig, what):
    printer, topo = rig["printer"], rig["topo"]
    if what == "rewired":
        # Every slot re-routed to h1: h0's tools now name h1 instead. A tool IS the route.
        default = rig["default"]
        for tool, d in list(default.assigned().items()):
            if d.unit == "ace0":
                default.assign(tool, Destination("h1", "ace0", d.slot), topo)
        return "ace0:0 no longer feeds head h0 (its tools now route it to h1)"
    if what == "identity":
        rig["identities"]["ace0:0"] = FilamentIdentity("PETG", "#00FF00", 240, 80)
        return "the filament identity of ace0:0 changed since begin (now 'PETG' at 240, frozen 'PLA' at 210)"
    if what == "identity_temp":
        rig["identities"]["ace0:0"] = FilamentIdentity("PLA", "#FF0000", 215, 60)
        return "the filament identity of ace0:0 changed since begin (now 'PLA' at 215, frozen 'PLA' at 210)"
    if what == "active_head":
        printer._active = "h1"
        return "the active extruder is h1's, not h0's"
    if what == "mount":
        printer.mounted_override["h0"] = False
        return "head h0 is not mounted"
    if what == "moved":
        printer.at_park_result = (False, "gcode position X-13.0 Y75.0 is 5.0 mm from the park target X-13 Y80")
        return "the toolhead is not at the park target: gcode position X-13.0 Y75.0 is 5.0 mm"
    if what == "temp":
        printer._temps["h0"][0] = 190.0
        printer._heat_start.pop("h0", None)
        return "head h0 is at 190.0 C, not within 2 of the frozen 210 (nothing waits for it here)"
    if what == "target":
        printer._temps["h0"][1] = 205.0
        printer._heat_start.pop("h0", None)
        return "head h0's heater target is 205, not the frozen 210 (nothing reheats it here)"
    raise AssertionError(what)


@pytest.mark.parametrize("what", ["rewired", "identity", "identity_temp", "active_head", "mount", "moved"])
def test_a_revalidation_refusal_before_advance_names_the_change_and_stops_the_trial(rig, what):
    coord, unit, printer = rig["coord"], rig["unit"], rig["printer"]
    positioned(rig)
    fragment = c1_case(rig, what)
    moves = len(unit.moves)
    out, temps = no_set_temp_during(rig, lambda: stage(rig, "advance", mm=5))
    assert not out.ok and out.state == "stopped", out
    assert "revalidation refused: " + fragment in out.reason, out.reason
    assert temps == []                                              # observation only
    assert len(unit.moves) == moves                                 # nothing repositioned, nothing fed
    assert held(rig) == TRIAL_KEYS
    assert status(rig)["ace_positioning_mm"] == 5
    assert printer.sensor_calls[-1] == ("restore", "h0")            # stopped = sensor restored
    assert unit.calls[-1][0] != "stop" or unit.calls[-1][2].startswith("qualify#1:advance")


@pytest.mark.parametrize("what", ["temp", "target"])
def test_the_temperature_check_before_pair_is_observation_only(rig, what):
    printer, unit = rig["printer"], rig["unit"]
    positioned(rig)
    fragment = c1_case(rig, what)
    moves = len(unit.moves)
    out, temps = no_set_temp_during(rig, lambda: stage(rig, "pair", mm=3))
    assert not out.ok and out.state == "positioned"
    assert fragment in out.reason, out.reason
    assert temps == [] and printer.extrudes == [] and len(unit.moves) == moves
    # `temp_observed_ready` itself, called directly, sets nothing either.
    printer.calls.clear()
    ok, why = rig["coord"].temp_observed_ready("h0", 210.0)
    assert not ok and fragment in why
    assert printer.calls == []


def test_advance_does_not_check_the_temperature_but_pair_does(rig):
    printer = rig["printer"]
    printer._rate = 0.001                                           # the head never gets hot
    out = begin(rig)
    assert out.ok
    assert stage(rig, "advance", mm=5).ok                            # no extruder move: no temp check
    out = stage(rig, "pair", mm=3)
    assert not out.ok and "not within 2 of the frozen 210" in out.reason


def test_a_revalidation_refusal_mid_stage_in_begin_issues_no_feed(rig):
    """C1 runs before begin's feed, after its own select and park."""
    printer, unit = rig["printer"], rig["unit"]
    real_park = printer.park
    printer.park = lambda head, op: (setattr(printer, "at_park_result", (False, "the park macro left it elsewhere")),
                                     real_park(head, op))[1]
    out = begin(rig)
    assert not out.ok and out.state == "stopped"
    assert "revalidation refused before the edge feed: the toolhead is not at the park target" in out.reason
    assert unit.moves == [] and printer.sensor_calls == [("quiet", "h0"), ("restore", "h0")]
    assert held(rig) == TRIAL_KEYS


# ================================================================== G-move: the unit and the trial


def test_a_unit_reconnect_since_begin_refuses_motion_stages_but_not_stop_or_abort(rig):
    unit = rig["unit"]
    positioned(rig)
    unit.disconnect()
    out = stage(rig, "advance", mm=5)
    assert not out.ok and "unit ace0 is not connected" in out.reason and out.state == "positioned"
    unit.reconnect()
    out = stage(rig, "advance", mm=5)
    assert not out.ok and "unit ace0 reconnected since begin (session 2, frozen 1)" in out.reason
    assert out.state == "positioned"                                # a guard refusal changes nothing
    out = stage(rig, "stop")
    assert out.ok and out.state == "stopped"
    out = stage(rig, "cleanup", confirm=True)
    assert not out.ok and "reconnected since begin" in out.reason
    assert stage(rig, "abort").ok and status(rig)["stage"] == "aborted"


def test_a_unit_identity_change_since_begin_refuses_motion_stages(rig):
    unit = rig["unit"]
    unit.set_device_key("uid:aaa")
    positioned(rig)
    assert status(rig)["stage"] == "positioned"
    unit.set_device_key("uid:bbb")
    out = stage(rig, "advance", mm=5)
    assert not out.ok and "unit ace0's identity changed since begin (uid:bbb, frozen uid:aaa)" in out.reason


def test_a_spool_removed_between_stages_refuses_motion_stages(rig):
    positioned(rig)
    rig["unit"].remove(0)
    out = stage(rig, "advance", mm=5)
    assert not out.ok and "slot ace0:0 is empty" in out.reason and out.state == "positioned"


# ================================================================== TRIAL binding


def test_every_later_stage_binds_to_the_open_trial_id(rig):
    coord = rig["coord"]
    assert begin(rig).ok
    for name, kw in (("advance", dict(mm=5)), ("pair", dict(mm=5)), ("stop", {}), ("cleanup", dict(confirm=True)),
                     ("resolve", dict(confirm=True, result="clear")), ("abort", {})):
        out = stage(rig, name, trial=2, **kw)
        assert not out.ok and "TRIAL=2 is not the open trial (trial 1 is open, staged)" in out.reason, name
        out = stage(rig, name, trial=None, **kw)
        assert not out.ok and "TRIAL=None is not the open trial" in out.reason
    assert status(rig)["stage"] == "staged" and len(rig["unit"].moves) == 1
    assert coord.qualify("advance", trial="1", mm=5).ok is False        # a string is not the id


def test_a_stale_id_is_refused_after_a_newer_trial_even_on_the_same_slot(rig):
    assert begin(rig).trial == 1
    assert stage(rig, "abort").ok
    recover_closes(rig)
    rig["loaded"].set("h0", HeadLoad.empty(Evidence.TOOLHEAD_SENSOR))
    rig["printer"].set_sensor("h0", False)
    assert begin(rig).trial == 2
    out = stage(rig, "advance", trial=1, mm=5)
    assert not out.ok and "TRIAL=1 is not the open trial (trial 2 is open, staged)" in out.reason
    assert stage(rig, "advance", trial=2, mm=5).ok


def test_with_no_trial_open_every_stage_says_so(rig):
    out = stage(rig, "stop", trial=1)
    assert not out.ok and "no qualification trial is open (TRIAL=1)" in out.reason
    out = rig["coord"].qualify("frobnicate")
    assert not out.ok and "STAGE must be one of" in out.reason


# ================================================================== stop / abort (G-escape)


def test_stop_issues_a_confirmed_ace_stop_and_restores_the_sensor(rig):
    printer, unit = rig["printer"], rig["unit"]
    paired(rig)
    out = stage(rig, "stop")
    assert out.ok and out.state == "stopped" and out.op_id == "qualify#1:stop:4"
    assert unit.calls[-1] == ("stop", 0, "qualify#1:stop:4:stop")
    assert printer.sensor_calls == [("quiet", "h0"), ("restore", "h0")] and printer.quieted == {"h0": False}
    assert held(rig) == TRIAL_KEYS and rig["loaded"].get("h0").state == "unknown"
    assert rig["coord"].stop_pending.get("ace0") is not True


def test_stop_is_idempotent_from_stopped_and_erases_no_obligation(rig, monkeypatch):
    coord, unit, printer = rig["coord"], rig["unit"], rig["printer"]
    assert begin(rig).ok
    unit.set_fault(0, "stuck_error")
    out = stage(rig, "advance", mm=5)                                 # the ACE half faults: uncertain
    assert not out.ok and out.state == "stopped"
    attempted = list(status(rig)["attempted"])
    assert attempted[-1]["outcome"] == "uncertain"
    unit._faults.clear()
    # The unit will not confirm this stop: the obligation appears and every later stop keeps it.
    real_stop = unit.stop
    monkeypatch.setattr(unit, "stop", lambda slot, op: OpResult(False, op, "busy"))
    out = stage(rig, "stop")
    assert not out.ok and out.state == "stopped" and "could not confirm ace0 stopped" in out.reason
    assert coord.stop_pending["ace0"] is True and coord.operation_manager.unresolved_status()["qualify#1:stop:3"] == {"ace0"}
    monkeypatch.setattr(unit, "stop", real_stop)
    out = stage(rig, "stop")                                          # confirmed now, but the old one stays
    assert not out.ok and "an earlier stop on ace0 is still unconfirmed" in out.reason
    assert coord.stop_pending["ace0"] is True
    assert status(rig)["attempted"] == attempted and held(rig) == TRIAL_KEYS
    assert unit.calls[-1] == ("stop", 0, "qualify#1:stop:4:stop")


def test_stop_and_abort_work_with_the_unit_disconnected_or_a_stop_pending_or_motion_uncertain(rig):
    coord, unit = rig["coord"], rig["unit"]
    positioned(rig)
    coord._mark_stop_pending("ace0")
    coord.operation_manager.hold_motion("qualify#1:advance:2", '', "the motion barrier failed")
    unit.disconnect()
    out = stage(rig, "stop")
    assert out.state == "stopped" and "unit ace0 is disconnected, so its stop is unconfirmed" in out.reason
    assert coord.operation_manager.motion_hold_reasons()["qualify#1:advance:2"] == "the motion barrier failed"
    out = stage(rig, "abort")
    assert out.state == "aborted" and held(rig) == TRIAL_KEYS
    assert rig["loaded"].get("h0").state == "unknown"


def test_stop_is_not_accepted_from_cleaned_but_abort_is(rig):
    paired(rig)
    assert stage(rig, "stop").ok and stage(rig, "cleanup", confirm=True).ok
    out = stage(rig, "stop")
    assert not out.ok and "trial 1 is cleaned; stop is accepted from staged/positioned/pair_pending/paired/assisting/rollback_assisting/stopped/reverse_ready only" in out.reason
    assert stage(rig, "abort").ok and status(rig)["stage"] == "aborted"


def test_abort_from_stopped_issues_no_second_stop_and_keeps_reservations_for_recovery(rig):
    unit = rig["unit"]
    paired(rig)
    assert stage(rig, "stop").ok
    stops = [c for c in unit.calls if c[0] == "stop"]
    out = stage(rig, "abort")
    assert out.ok and out.state == "aborted"
    assert [c for c in unit.calls if c[0] == "stop"] == stops
    assert held(rig) == TRIAL_KEYS and "OPENACE_RECOVER" in out.reason
    for name in ("advance", "cleanup", "resolve", "stop"):
        out = stage(rig, name, mm=5, confirm=True, result="clear")
        assert not out.ok and "trial 1 is aborted" in out.reason


# ================================================================== C4: uncertain attempts


def test_an_ace_timeout_is_an_uncertain_attempt_that_counts_and_admits_only_stop_and_abort(rig, monkeypatch):
    coord, unit = rig["coord"], rig["unit"]
    real_feed = unit.feed

    def feed(slot, mm, timeout, op):
        if op == "qualify#1:advance:3:ace":
            return real_feed(slot, 10 ** 6, timeout, op)              # never finishes in time
        return real_feed(slot, mm, timeout, op)
    monkeypatch.setattr(unit, "feed", feed)
    positioned(rig)
    out = stage(rig, "advance", mm=5)
    assert not out.ok and out.state == "stopped" and "ended without completing (timeout)" in out.reason
    st = status(rig)
    assert st["attempted"][-1] == {"id": "qualify#1:advance:3:ace", "motor": "ace", "mm": 5, "outcome": "uncertain",
                                   "kind": "step"}
    assert st["ace_positioning_mm"] == 10                           # counts toward the bound
    for name, kw in (("advance", dict(mm=5)), ("pair", dict(mm=5)), ("cleanup", dict(confirm=True))):
        out = stage(rig, name, **kw)
        assert not out.ok and "uncertain attempt (ace step 5 mm)" in out.reason, name
    assert held(rig) == TRIAL_KEYS
    assert stage(rig, "stop").ok and stage(rig, "abort").ok


def test_an_ace_fault_and_a_disconnect_are_uncertain_attempts(rig, monkeypatch):
    coord, unit, clock = rig["coord"], rig["unit"], rig["clock"]
    positioned(rig)
    unit.set_fault(0, "stuck_error")
    out = stage(rig, "advance", mm=5)
    assert not out.ok and out.state == "stopped" and "stuck_error" in out.reason
    assert status(rig)["attempted"][-1]["outcome"] == "uncertain"
    assert unit.calls[-1] == ("stop", 0, "qualify#1:advance:3:stop")
    unit._faults.clear()
    # A second trial: the unit drops mid-step.
    assert stage(rig, "abort").ok
    recover_closes(rig)
    rig["loaded"].set("h0", HeadLoad.empty(Evidence.TOOLHEAD_SENSOR))
    rig["printer"].set_sensor("h0", False)
    assert begin(rig).trial == 2
    real_feed = unit.feed

    def feed(slot, mm, timeout, op):
        r = real_feed(slot, mm, timeout, op)
        if op == "qualify#2:advance:2:ace":
            clock.schedule(clock.now() + 0.01, unit.disconnect)
        return r
    monkeypatch.setattr(unit, "feed", feed)
    out = stage(rig, "advance", trial=2, mm=5)
    assert not out.ok and out.state == "stopped"
    assert status(rig)["attempted"][-1]["outcome"] == "uncertain"
    assert coord.stop_pending["ace0"] is True and "unit:ace0" in held(rig, "qualify#2")
    assert "run OPENACE_RECOVER" in out.reason


def test_a_rejected_half_step_is_not_an_attempt_but_still_stops_the_trial(rig, monkeypatch):
    unit = rig["unit"]
    positioned(rig)
    monkeypatch.setattr(unit, "feed", lambda slot, mm, t, op: OpResult(False, op, "unit refused"))
    out = stage(rig, "advance", mm=5)
    assert not out.ok and out.state == "stopped" and "ACE feed of 5 mm was not issued: unit refused" in out.reason
    st = status(rig)
    assert all(a["outcome"] == "done" for a in st["attempted"]) and st["ace_positioning_mm"] == 5
    assert stage(rig, "cleanup", confirm=True).ok                     # no uncertainty: cleanup is open


def test_an_extruder_failure_with_an_unknown_barrier_holds_the_printer_until_recovery(rig):
    coord, printer = rig["coord"], rig["printer"]
    positioned(rig)
    printer.fail_next("extrude", reason="the motion barrier failed (MCU shutdown)", motion="unknown")
    out = stage(rig, "pair", mm=3)
    assert not out.ok and out.state == "stopped" and "extruder extrude of 3 mm failed" in out.reason
    st = status(rig)
    assert st["attempted"][-1] == {"id": "qualify#1:pair:3:ext", "motor": "ext", "mm": 3, "outcome": "uncertain",
                                   "kind": "step"}
    assert st["extruder_mm"] == 3 and st["ace_positioning_mm"] == 8
    assert coord.operation_manager.motion_hold_reasons() == {"qualify#1:pair:3": "the motion barrier failed (MCU shutdown)"}
    assert held(rig) == TRIAL_KEYS
    out = stage(rig, "cleanup", confirm=True)
    assert not out.ok and "uncertain attempt" in out.reason
    assert stage(rig, "stop").ok
    report = coord.recover()
    assert not report.ok and any("cannot verify that motion stopped" in q for q in report.questions)
    assert any("trial 1 (stopped) stays held" in q for q in report.questions)
    assert held(rig) == TRIAL_KEYS and rig["loaded"].get("h0").state == "unknown"
    printer.verify_motion_stopped = lambda: (True, "")
    report = coord.recover()
    assert any("confirmed the toolhead is idle after qualify#1:pair:3" in a for a in report.applied)
    assert any("closed qualification trial 1" in a for a in report.applied)
    assert held(rig) == [] and coord.operation_manager.motion_hold_reasons() == {} and status(rig)["stage"] == "closed"


# ================================================================== cleanup


def test_cleanup_retracts_the_extruder_then_the_ace_reads_the_inlet_and_restores_the_sensor(rig):
    printer, unit, coord = rig["printer"], rig["unit"], rig["coord"]
    paired(rig)
    assert stage(rig, "stop").ok
    printer.sensor_calls.clear()
    out = stage(rig, "cleanup", confirm=True)
    assert out.ok and out.state == "cleaned" and out.op_id == "qualify#1:cleanup:5"
    assert printer.retracts == [("h0", 8, "qualify#1:cleanup:5:ext")]          # extruder_mm 3 + 5
    assert unit.moves[-1] == ("retract", 0, coord.config.retract_mm, "qualify#1:cleanup:5:ace")
    assert unit.calls[-1] == ("stop", 0, "qualify#1:cleanup:5:ace:stop")
    assert printer.sensor_calls == [("quiet", "h0"), ("restore", "h0")]        # its own scope
    st = status(rig)
    assert st["inlet_after_cleanup"] is False                                  # the sim's retract clears it
    assert st["attempted"][-2:] == [
        {"id": "qualify#1:cleanup:5:ext", "motor": "ext", "mm": 8, "outcome": "done", "kind": "retract"},
        {"id": "qualify#1:cleanup:5:ace", "motor": "ace", "mm": 900, "outcome": "done", "kind": "retract"}]
    assert st["extruder_mm"] == 3 and st["ace_positioning_mm"] == 8            # retracts are not positioning
    assert "fresh inlet reading clear" in out.reason and "downstream not established" in out.reason
    assert rig["loaded"].get("h0").state == "unknown"                          # never a head state
    assert held(rig) == TRIAL_KEYS


def test_cleanup_skips_the_extruder_retract_and_the_temperature_check_when_nothing_was_extruded(rig):
    printer = rig["printer"]
    positioned(rig)
    assert stage(rig, "stop").ok
    printer._temps["h0"][0] = 30.0
    printer._heat_start.pop("h0", None)
    out, temps = no_set_temp_during(rig, lambda: stage(rig, "cleanup", confirm=True))
    assert out.ok and printer.retracts == [] and temps == []
    assert status(rig)["inlet_after_cleanup"] is False


def test_cleanup_reports_a_present_or_unreadable_inlet_without_recording_a_head_state(rig, monkeypatch):
    printer = rig["printer"]
    real_presence = printer.read_presence
    paired(rig)
    assert stage(rig, "stop").ok
    monkeypatch.setattr(printer, "read_presence", lambda head: True)
    out = stage(rig, "cleanup", confirm=True)
    assert out.ok and status(rig)["inlet_after_cleanup"] is True and "fresh inlet reading present" in out.reason
    assert rig["loaded"].get("h0").state == "unknown"
    assert stage(rig, "abort").ok
    recover_closes(rig)
    rig["loaded"].set("h0", HeadLoad.empty(Evidence.TOOLHEAD_SENSOR))
    printer.set_sensor("h0", False)
    monkeypatch.setattr(printer, "read_presence", real_presence)
    paired(rig, trial=2)
    assert stage(rig, "stop", trial=2).ok
    monkeypatch.setattr(printer, "read_presence", lambda head: None)
    out = stage(rig, "cleanup", trial=2, confirm=True)
    assert out.ok and status(rig)["inlet_after_cleanup"] is None and "fresh inlet reading unavailable" in out.reason


def test_cleanup_needs_confirm_and_the_stopped_state_and_the_temperature_when_it_retracts(rig):
    paired(rig)
    out = stage(rig, "cleanup", confirm=True)
    assert not out.ok and "trial 1 is paired; cleanup is accepted from stopped only" in out.reason
    assert stage(rig, "stop").ok
    out = stage(rig, "cleanup", confirm=False)
    assert not out.ok and "CONFIRM=1 is required" in out.reason and status(rig)["stage"] == "stopped"
    fragment = c1_case(rig, "temp")
    out, temps = no_set_temp_during(rig, lambda: stage(rig, "cleanup", confirm=True))
    assert not out.ok and fragment in out.reason and temps == [] and rig["printer"].retracts == []
    assert out.state == "stopped"


def test_a_failed_cleanup_leaves_the_trial_stopped_with_an_uncertain_attempt(rig):
    printer, unit, coord = rig["printer"], rig["unit"], rig["coord"]
    paired(rig)
    assert stage(rig, "stop").ok
    printer.fail_next("retract", reason="Move exceeds maximum extrusion")
    out = stage(rig, "cleanup", confirm=True)
    assert not out.ok and out.state == "stopped" and "extruder retract of 8 mm failed: Move exceeds" in out.reason
    st = status(rig)
    assert st["attempted"][-1] == {"id": "qualify#1:cleanup:5:ext", "motor": "ext", "mm": 8, "outcome": "uncertain",
                                   "kind": "retract"}
    assert not any(m[0] == "retract" for m in unit.moves)                     # the ACE retract never ran
    assert printer.sensor_calls[-1] == ("restore", "h0")                       # cleanup's own quiet restored
    assert held(rig) == TRIAL_KEYS
    out = stage(rig, "cleanup", confirm=True)
    assert not out.ok and "uncertain attempt (ext retract 8 mm)" in out.reason


# ================================================================== resolve (G-assess)


def cleaned(rig, present=False):
    paired(rig)
    assert stage(rig, "stop").ok
    if present:
        rig["printer"].read_presence = lambda head: True
    out = stage(rig, "cleanup", confirm=True)
    assert out.ok, out.reason
    return out


def test_resolve_clear_with_a_clear_fresh_read_records_empty_on_the_operators_word(rig):
    coord = rig["coord"]
    cleaned(rig)
    out = stage(rig, "resolve", confirm=True, result="clear")
    assert out.ok and out.state == "closed" and out.op_id == "qualify#1:resolve:6"
    load = rig["loaded"].get("h0")
    assert load.state == "empty" and load.evidence == Evidence.USER_CONFIRMED and load.verified_empty
    assert held(rig) == [] and coord.operation_manager.reservations.all() == {}
    st = status(rig)
    assert st["trial"] == 1 and not st["open"] and st["stage"] == "closed"
    assert coord.current_trial() is None and coord.operation_manager.heads_status() == {}
    assert len(rig["unit"].moves) == 4 and "evidence user_confirmed" in out.reason


def test_resolve_clear_is_rejected_when_the_inlet_reads_present_and_the_trial_stays_cleaned(rig):
    cleaned(rig, present=True)
    out = stage(rig, "resolve", confirm=True, result="clear")
    assert not out.ok and out.state == "cleaned"
    assert "RESULT=clear rejected: the inlet sensor of head h0 reads present right now" in out.reason
    assert rig["loaded"].get("h0").state == "unknown" and held(rig) == TRIAL_KEYS
    out = stage(rig, "resolve", confirm=True, result="filament")
    assert out.ok and out.state == "closed" and rig["loaded"].get("h0").state == "unknown"
    assert "operator reports filament" in out.reason and held(rig) == []


def test_resolve_clear_with_an_unreadable_inlet_leaves_the_head_unknown_and_names_the_limitation(rig):
    cleaned(rig)
    rig["printer"].read_presence = lambda head: None
    out = stage(rig, "resolve", confirm=True, result="clear")
    assert out.ok and out.state == "closed"
    assert "head h0 stays unknown: the inlet sensor could not be read" in out.reason
    assert rig["loaded"].get("h0").state == "unknown" and held(rig) == []


def test_resolve_reads_the_inlet_fresh_not_from_cleanups_reading(rig):
    cleaned(rig)                                                    # cleanup read clear
    assert status(rig)["inlet_after_cleanup"] is False
    rig["printer"].read_presence = lambda head: True                 # filament arrived since
    out = stage(rig, "resolve", confirm=True, result="clear")
    assert not out.ok and "reads present right now" in out.reason


def test_resolve_needs_confirm_a_result_and_the_cleaned_state(rig):
    paired(rig)
    out = stage(rig, "resolve", confirm=True, result="clear")
    assert not out.ok and "trial 1 is paired; resolve is accepted from cleaned only" in out.reason
    cleaned_out = (stage(rig, "stop").ok, stage(rig, "cleanup", confirm=True).ok)
    assert cleaned_out == (True, True)
    out = stage(rig, "resolve", confirm=False, result="clear")
    assert not out.ok and "CONFIRM=1 is required" in out.reason
    out = stage(rig, "resolve", confirm=True, result="maybe")
    assert not out.ok and "RESULT must be clear or filament" in out.reason
    assert status(rig)["stage"] == "cleaned" and rig["loaded"].get("h0").state == "unknown"


def test_resolve_is_refused_while_a_stop_or_the_printers_motion_is_unresolved(rig):
    coord = rig["coord"]
    cleaned(rig)
    coord._mark_stop_pending("ace0")
    out = stage(rig, "resolve", confirm=True, result="clear")
    assert not out.ok and "unit ace0 has an unresolved stop" in out.reason and "resolve never releases one" in out.reason
    coord.operation_manager.clear_unit("ace0")
    coord.operation_manager.hold_motion("qualify#1:cleanup:5", '', "barrier")
    out = stage(rig, "resolve", confirm=True, result="clear")
    assert not out.ok and "motion state is uncertain after qualify#1:cleanup:5" in out.reason
    assert status(rig)["stage"] == "cleaned" and rig["loaded"].get("h0").state == "unknown"


# ================================================================== recovery, one outcome


def test_recovery_reports_an_open_trial_as_a_question_and_changes_nothing(rig):
    coord, printer = rig["coord"], rig["printer"]
    positioned(rig)
    assert printer.snapshot().sensors["h0"] is True                # filament sits at the inlet
    report = coord.recover()
    assert not report.ok
    assert report.questions[0] == ("qualification trial 1 is positioned on h0<-ace0:0 (head h0); recovery changes "
                                   "nothing about it. It continues with OPENACE_QUALIFY TRIAL=1 STAGE=advance | "
                                   "STAGE=pair | STAGE=stop | STAGE=abort")
    assert rig["loaded"].get("h0").state == "unknown" and held(rig) == TRIAL_KEYS
    assert status(rig)["stage"] == "positioned"
    # Other heads are still assessed; the trial's head is not, whatever its sensor says.
    printer.set_sensor("h0", False)
    report = coord.recover()
    assert rig["loaded"].get("h0").state == "unknown"
    assert rig["loaded"].get("h1").verified_empty
    # A stopped trial WITHOUT uncertainty is not recovery's business either.
    assert stage(rig, "stop").ok
    report = coord.recover()
    assert not report.ok and "trial 1 is stopped" in report.questions[0]
    assert "STAGE=cleanup CONFIRM=1 | STAGE=stop | STAGE=abort" in report.questions[0]
    assert held(rig) == TRIAL_KEYS and status(rig)["stage"] == "stopped"


def test_exit_paired_stop_cleanup_resolve(rig):
    coord = rig["coord"]
    paired(rig)
    assert stage(rig, "stop").ok
    assert stage(rig, "cleanup", confirm=True).ok
    assert stage(rig, "resolve", confirm=True, result="clear").ok
    assert rig["loaded"].get("h0").verified_empty and coord.operation_manager.reservations.all() == {}
    assert coord.recover("h0").ok
    assert coord.select_tool(0).ok                                    # the head is usable again


def test_exit_staged_abort_recover_closes(rig):
    coord, printer = rig["coord"], rig["printer"]
    assert begin(rig).ok
    out = stage(rig, "abort")
    assert out.ok and out.state == "aborted" and held(rig) == TRIAL_KEYS
    assert printer.quieted == {"h0": False}
    report = coord.recover()
    assert any(a.startswith("closed qualification trial 1 (it was aborted)") for a in report.applied)
    assert held(rig) == [] and status(rig)["stage"] == "closed" and not status(rig)["open"]
    assert coord.current_trial() is None
    # Filament position is left to recovery's normal assessment: the inlet reads present here.
    assert not report.ok and any("head h0: filament present but source unverified" in q for q in report.questions)
    assert rig["loaded"].get("h0").state == "unknown"
    report = coord.recover("h0", Destination("h0", "ace0", 0))
    assert report.ok and rig["loaded"].get("h0").verified


def test_exit_stopped_uncertain_recover_closes_with_obligations_first(rig, monkeypatch):
    coord, unit = rig["coord"], rig["unit"]
    positioned(rig)
    monkeypatch.setattr(unit, "stop", lambda slot, op: OpResult(False, op, "busy"))
    unit.set_fault(0, "stuck_error")
    out = stage(rig, "advance", mm=5)
    assert not out.ok and out.state == "stopped" and coord.stop_pending["ace0"] is True
    unit._faults.clear()
    order = []
    monkeypatch.undo()
    real_stop = unit.stop
    monkeypatch.setattr(unit, "stop", lambda slot, op: (order.append(op), real_stop(slot, op))[1])
    report = coord.recover()
    assert report.applied[0] == "confirmed all slots stopped on ace0"
    assert any(a.startswith("closed qualification trial 1 (it was stopped with an uncertain attempt)")
               for a in report.applied)
    assert order[:4] == ["recover:stop:ace0:%d" % s for s in range(4)]     # the stops came before the close
    assert held(rig) == [] and coord.stop_pending["ace0"] is False and coord.operation_manager.unresolved_status() == {}
    assert status(rig)["stage"] == "closed" and rig["loaded"].get("h0").state == "unknown"
    assert coord.current_trial() is None
    # No continuation: cleanup on the closed trial is refused.
    out = stage(rig, "cleanup", confirm=True)
    assert not out.ok and "no qualification trial is open" in out.reason


def test_recovery_keeps_a_closable_trial_held_while_its_unit_is_disconnected(rig):
    coord, unit = rig["coord"], rig["unit"]
    positioned(rig)
    unit.disconnect()
    assert stage(rig, "abort").state == "aborted"
    report = coord.recover()
    assert not report.ok
    assert any("unit ace0 disconnected; stop unconfirmed" in q for q in report.questions)
    assert any("trial 1 (aborted) stays held: unit ace0 still has an unconfirmed stop" in q for q in report.questions)
    assert held(rig) == TRIAL_KEYS and status(rig)["stage"] == "aborted"
    unit.reconnect()
    report = coord.recover()
    assert any("closed qualification trial 1" in a for a in report.applied) and held(rig) == []


def test_exit_cleanup_fails_stopped_abort_recover(rig):
    coord, printer, unit = rig["coord"], rig["printer"], rig["unit"]
    paired(rig)
    assert stage(rig, "stop").ok
    unit.set_fault(0, "stuck_error")
    out = stage(rig, "cleanup", confirm=True)
    assert not out.ok and out.state == "stopped" and "ACE retract of 900 mm ended without completing" in out.reason
    assert printer.retracts == [("h0", 8, "qualify#1:cleanup:5:ext")]
    assert status(rig)["attempted"][-1]["kind"] == "retract" and status(rig)["attempted"][-1]["outcome"] == "uncertain"
    unit._faults.clear()
    out = stage(rig, "cleanup", confirm=True)
    assert not out.ok and "uncertain attempt (ace retract 900 mm)" in out.reason
    assert stage(rig, "abort").ok
    report = coord.recover()
    assert any("closed qualification trial 1 (it was aborted)" in a for a in report.applied)
    assert held(rig) == [] and coord.operation_manager.reservations.all() == {}


def test_exit_restart_a_new_coordinator_has_no_trial_and_recover_asks_about_the_persisted_unknown(rig):
    """A Klipper restart drops the trial with everything else in memory; the head it left `unknown`
    is what persists, and a fresh coordinator recovers it the ordinary way."""
    from tests.conftest import build_rig
    coord = rig["coord"]
    positioned(rig)
    rig["loaded"].demote_to_persisted()
    fresh = build_rig()
    fresh["loaded"].set("h0", rig["loaded"].get("h0"))                # the persisted document, reloaded
    assert fresh["loaded"].get("h0").state == "unknown"
    assert fresh["coord"].qualification_status()["stage"] == "none" and fresh["coord"].current_trial() is None
    assert fresh["coord"].operation_manager.reservations.all() == {}
    report = fresh["coord"].recover("h0")
    assert fresh["loaded"].get("h0").verified_empty and report.ok         # the fresh sensor read clear
    out = fresh["coord"].qualify("stop", trial=1)
    assert not out.ok and "no qualification trial is open" in out.reason
    assert fresh["coord"].qualify("begin", unit="ace0", slot=0).trial == 1  # ids restart with the process
    assert coord.current_trial().id == 1                                     # the old process's, unrelated


# ================================================================== edit guards / busy resources


def test_busy_resources_report_the_trial_on_its_head_and_unit(rig):
    coord = rig["coord"]
    assert begin(rig).ok
    busy = coord.busy_resources()
    assert busy["heads"] == {"h0": "is held by qualification trial 1 (finish it with OPENACE_QUALIFY, or close "
                                   "it with OPENACE_RECOVER)"}
    assert busy["units"] == {"ace0": busy["heads"]["h0"]}
    import copy
    from openace.model.guards import check_route_change
    topo = rig["topo"]
    after = copy.deepcopy(topo)
    after.rebuild_routes(d for d in topo.destinations() if d.head != "h0")
    violations = check_route_change(topo, after, rig["loaded"], False, list(busy["heads"].items()))
    assert violations == ["head h0 is held by qualification trial 1 (finish it with OPENACE_QUALIFY, or close it "
                          "with OPENACE_RECOVER); route changes are rejected until it is released"]
    assert stage(rig, "abort").ok and coord.busy_resources()["heads"] == {"h0": busy["heads"]["h0"]}
    assert coord.recover().ok is False and coord.busy_resources() == {"heads": {}, "units": {}}


def test_a_selection_is_refused_while_a_trial_holds_the_head_or_the_printer(rig):
    coord = rig["coord"]
    assert begin(rig).ok
    out = coord.select_tool(0)
    assert not out.ok and out.stage == "reserve" and "head:h0" in out.reason
    out = coord.select_tool(2)                                        # h1 <- ace0:2: the printer and the unit are held
    assert not out.ok and out.stage == "reserve"


def test_an_external_abort_reaches_a_running_stage_and_the_trial_stays_held(rig, monkeypatch):
    coord, unit = rig["coord"], rig["unit"]
    positioned(rig)
    real_feed = unit.feed

    def feed(slot, mm, timeout, op):
        r = real_feed(slot, mm, timeout, op)
        coord.request_abort("operator pressed stop")
        return r
    monkeypatch.setattr(unit, "feed", feed)
    out = stage(rig, "advance", mm=5)
    assert not out.ok and out.state == "stopped" and "uncertain" in out.reason
    assert coord.operation_manager.abort_reason() == "" and coord.has_aborting_operations() is False
    assert held(rig) == TRIAL_KEYS and status(rig)["attempted"][-1]["outcome"] == "uncertain"


def test_a_slot_removed_mid_stage_stops_the_trial_without_releasing_it(rig, monkeypatch):
    coord, unit, clock = rig["coord"], rig["unit"], rig["clock"]
    positioned(rig)
    real_feed = unit.feed

    def feed(slot, mm, timeout, op):
        r = real_feed(slot, mm, timeout, op)
        clock.schedule(clock.now() + 0.01, lambda: unit.remove(0))
        return r
    monkeypatch.setattr(unit, "feed", feed)
    out = stage(rig, "advance", mm=5)
    assert not out.ok and out.state == "stopped"
    assert held(rig) == TRIAL_KEYS and coord.current_trial().id == 1
    assert isinstance(coord, Coordinator)


# ================================================================== fix round 1 (Codex's reproductions)


def test_pair_revalidates_again_right_before_the_extruder_half(rig, monkeypatch):
    """Finding 1: the heater target changes during the ACE half -> the extruder half is refused, the
    ACE half stays recorded as done and already stopped, no extrude is issued."""
    positioned(rig)
    unit, printer = rig["unit"], rig["printer"]
    real_feed = unit.feed

    def feed(slot, mm, timeout, op):
        r = real_feed(slot, mm, timeout, op)
        printer.set_temp("h0", 205, "external-heater-change")
        return r
    monkeypatch.setattr(unit, "feed", feed)
    printer.calls.clear()
    out = stage(rig, "pair", mm=3)
    assert not out.ok and out.state == "pair_pending", out
    assert "thermal readiness refused without extruder submission" in out.reason
    assert "heater target is 205, not the frozen 210" in out.reason
    assert printer.extrudes == []
    st = status(rig)
    assert st["attempted"][-1] == {"id": "qualify#1:pair:3:ace", "motor": "ace", "mm": 3, "outcome": "done",
                                   "kind": "step"}
    assert st["ace_positioning_mm"] == 8 and st["extruder_mm"] == 0
    stops = [c for c in unit.calls if c[0] == "stop"]
    assert stops[-1] == ("stop", 0, "qualify#1:pair:3:ace:stop")          # no second stop: it was already stopped
    assert [c for c in printer.calls if c[0] == "set_temp" and c[2] != "external-heater-change"] == []


def test_cleanup_revalidates_before_each_of_its_retracts(rig, monkeypatch):
    printer, unit = rig["printer"], rig["unit"]
    paired(rig)
    assert stage(rig, "stop").ok
    # The mount is lost while the sensor is being quieted: refused before the extruder retract.
    real_quiet = printer.quiet_sensor
    printer.quiet_sensor = lambda head: (printer.mounted_override.update(h0=False), real_quiet(head))[1]
    out = stage(rig, "cleanup", confirm=True)
    assert not out.ok and "revalidation refused before the extruder retract: head h0 is not mounted" in out.reason
    assert printer.retracts == [] and not any(m[0] == "retract" for m in unit.moves)
    assert printer.sensor_calls[-1] == ("restore", "h0")
    # Mounted again; now the toolhead is moved off the park target by the extruder retract itself.
    printer.mounted_override.clear()
    printer.quiet_sensor = real_quiet
    real_retract = printer.retract
    printer.retract = lambda head, mm, op: (setattr(printer, "at_park_result", (False, "X0 Y0 is far away")),
                                            real_retract(head, mm, op))[1]
    out = stage(rig, "cleanup", confirm=True)
    assert not out.ok and "revalidation refused before the ACE retract (the extruder retract is done)" in out.reason
    assert "not at the park target: X0 Y0 is far away" in out.reason
    assert len(printer.retracts) == 1 and not any(m[0] == "retract" for m in unit.moves)
    assert status(rig)["attempted"][-1] == {"id": "qualify#1:cleanup:6:ext", "motor": "ext", "mm": 8,
                                            "outcome": "done", "kind": "retract"}


def test_a_feed_that_raises_after_submitting_leaves_an_uncertain_attempt_that_counts(rig, monkeypatch):
    """Finding 2: the provisional entry is recorded before the primitive runs, so an exception after
    submission leaves it uncertain: the length counts, cleanup is refused, only stop/abort work."""
    positioned(rig)
    unit, coord = rig["unit"], rig["coord"]
    real_feed = unit.feed

    def feed(slot, mm, timeout, op):
        real_feed(slot, mm, timeout, op)
        raise RuntimeError("after submission")
    monkeypatch.setattr(unit, "feed", feed)
    with pytest.raises(RuntimeError):
        stage(rig, "advance", mm=5)
    trial = coord.current_trial()
    assert trial.uncertain and trial.ace_positioning_mm == 10 and trial.state == "stopped"
    assert status(rig)["attempted"][-1] == {"id": "qualify#1:advance:3:ace", "motor": "ace", "mm": 5,
                                            "outcome": "uncertain", "kind": "step"}
    assert unit.calls[-1] == ("stop", 0, "qualify#1:advance:3:stop")      # the halt stopped the unit
    monkeypatch.setattr(unit, "feed", real_feed)
    out = stage(rig, "cleanup", confirm=True)
    assert not out.ok and "uncertain attempt (ace step 5 mm)" in out.reason
    assert stage(rig, "stop").ok and stage(rig, "abort").ok


def test_an_extruder_primitive_that_raises_after_submitting_is_uncertain_too(rig, monkeypatch):
    positioned(rig)
    printer = rig["printer"]
    real_extrude = printer.extrude

    def extrude(head, mm, op):
        real_extrude(head, mm, op)
        raise RuntimeError("after submission")
    monkeypatch.setattr(printer, "extrude", extrude)
    with pytest.raises(RuntimeError):
        stage(rig, "pair", mm=3)
    st = status(rig)
    assert st["attempted"][-1] == {"id": "qualify#1:pair:3:ext", "motor": "ext", "mm": 3, "outcome": "uncertain",
                                   "kind": "step"}
    assert st["extruder_mm"] == 3 and st["stage"] == "stopped"
    # Cleanup and its retract are refused; the extruder length stays counted.
    assert not stage(rig, "cleanup", confirm=True).ok


def test_a_definite_rejection_drops_the_provisional_attempt_and_an_abort_before_issue_records_none(rig, monkeypatch):
    positioned(rig)
    unit, coord = rig["unit"], rig["coord"]
    monkeypatch.setattr(unit, "feed", lambda slot, mm, t, op: OpResult(False, op, "unit refused"))
    out = stage(rig, "advance", mm=5)
    assert not out.ok and "was not issued: unit refused" in out.reason
    st = status(rig)
    assert st["ace_positioning_mm"] == 5 and all(a["outcome"] == "done" for a in st["attempted"])
    assert [a["id"] for a in st["attempted"]] == ["qualify#1:begin:1:edge:0", "qualify#1:advance:2:ace"]
    monkeypatch.undo()
    # An abort pending when the stage reaches its primitive: `_motion` refuses before calling it, so
    # nothing was submitted and nothing is recorded (the trial is stopped either way).
    real_revalidate = coord.revalidate

    calls = []

    def revalidate(trial, op, need_temp):
        why = real_revalidate(trial, op, need_temp)
        calls.append(op)
        if len(calls) == 2:                                            # the check right before the ACE retract
            coord.request_abort("operator pressed stop")               # lands after it, before the primitive
        return why
    monkeypatch.setattr(coord, "revalidate", revalidate)
    out = stage(rig, "cleanup", confirm=True)
    assert not out.ok and "was not issued: aborted" in out.reason and out.state == "stopped"
    assert [a["id"] for a in status(rig)["attempted"]] == ["qualify#1:begin:1:edge:0", "qualify#1:advance:2:ace"]
    assert coord.operation_manager.abort_reason() == ""


def test_the_edge_feed_and_the_cleanup_retract_are_provisional_as_well(rig, monkeypatch):
    unit = rig["unit"]
    real_feed = unit.feed

    def feed(slot, mm, timeout, op):
        real_feed(slot, mm, timeout, op)
        raise RuntimeError("after submission")
    monkeypatch.setattr(unit, "feed", feed)
    out = begin(rig)
    assert not out.ok and "after submission" in out.reason
    st = status(rig)
    assert st["attempted"] == [{"id": "qualify#1:begin:1:edge:0", "motor": "ace", "mm": 1000, "outcome": "uncertain",
                                "kind": "edge"}]
    assert st["ace_positioning_mm"] == 0 and st["stage"] == "stopped"
    assert stage(rig, "abort").ok
    recover_closes(rig)
    rig["loaded"].set("h0", HeadLoad.empty(Evidence.TOOLHEAD_SENSOR))
    rig["printer"].set_sensor("h0", False)
    monkeypatch.setattr(unit, "feed", real_feed)
    positioned(rig, trial=2)
    assert stage(rig, "stop", trial=2).ok
    real_retract = unit.retract

    def retract(slot, mm, timeout, op):
        real_retract(slot, mm, timeout, op)
        raise RuntimeError("after submission")
    monkeypatch.setattr(unit, "retract", retract)
    with pytest.raises(RuntimeError):
        stage(rig, "cleanup", trial=2, confirm=True)
    st = status(rig)
    assert st["attempted"][-1] == {"id": "qualify#2:cleanup:4:ace", "motor": "ace", "mm": 900, "outcome": "uncertain",
                                   "kind": "retract"}
    assert not stage(rig, "cleanup", trial=2, confirm=True).ok


def test_the_motion_barrier_runs_before_every_revalidation_and_before_any_feed(rig, monkeypatch):
    """Finding 3: `gcode_position` is the commanded endpoint; the barrier has to RETURN before position,
    mount and temperature are read, and before the ACE is started."""
    printer, unit = rig["printer"], rig["unit"]
    order = []
    real_settle, real_feed, real_at_park = printer.settle_motion, unit.feed, printer.at_park
    printer.settle_motion = lambda: (order.append("barrier"), real_settle())[1]
    printer.at_park = lambda head: (order.append("position"), real_at_park(head))[1]
    monkeypatch.setattr(unit, "feed", lambda *a: (order.append("feed"), real_feed(*a))[1])
    assert begin(rig).ok
    assert order == ["barrier", "position", "feed"]                    # after select and park, before the edge feed
    order.clear()
    assert stage(rig, "advance", mm=5).ok
    assert order == ["barrier", "position", "feed"]
    order.clear()
    assert stage(rig, "pair", mm=3).ok
    assert order == ["barrier", "position", "feed", "barrier", "position"]   # again before the extruder half
    assert printer.settle_calls == 4


def test_a_failing_barrier_refuses_the_move_and_keeps_the_trial_motion_uncertain(rig):
    printer, unit, coord = rig["printer"], rig["unit"], rig["coord"]
    positioned(rig)
    printer.settle_result = (False, "the motion barrier is still failing (MCU 'mcu' shutdown)")
    moves = len(unit.moves)
    out = stage(rig, "advance", mm=5)
    assert not out.ok and out.state == "stopped"
    assert "the printer's motion barrier did not complete (the motion barrier is still failing" in out.reason
    assert len(unit.moves) == moves
    assert coord.operation_manager.motion_hold_reasons() == {"qualify#1:advance:3": "the motion barrier is still failing (MCU 'mcu' shutdown)"}
    assert status(rig)["ace_positioning_mm"] == 5 and not status(rig)["attempted"][-1]["outcome"] == "uncertain"
    out = stage(rig, "cleanup", confirm=True)
    assert not out.ok and "motion state is uncertain after qualify#1:advance:3" in out.reason
    assert stage(rig, "stop").ok and held(rig) == TRIAL_KEYS
    report = coord.recover()
    assert any("cannot verify that motion stopped" in q for q in report.questions)
    assert any("trial 1 (stopped) stays held" in q for q in report.questions) and held(rig) == TRIAL_KEYS
    printer.verify_motion_stopped = lambda: (True, "")
    report = coord.recover()
    assert any("closed qualification trial 1" in a for a in report.applied) and held(rig) == []


def test_begin_refuses_a_unit_that_reconnected_during_select_or_park(rig, monkeypatch):
    """Codex's shape: the unit drops and comes back while the head is parking. The disconnect cancels
    the park's wait (the trial is stopped with no feed); a reconnect that lands between park and the
    pre-feed revalidation is caught by C1's unit check instead."""
    unit, printer = rig["unit"], rig["printer"]
    real_park = printer.park

    def park(head, op):
        unit.disconnect()
        unit.reconnect()
        return real_park(head, op)
    monkeypatch.setattr(printer, "park", park)
    out = begin(rig)
    assert not out.ok and out.state == "stopped" and unit.moves == []
    assert stage(rig, "abort").ok
    recover_closes(rig)
    rig["loaded"].set("h0", HeadLoad.empty(Evidence.TOOLHEAD_SENSOR))
    printer.set_sensor("h0", False)
    monkeypatch.setattr(printer, "park", real_park)
    real_quiet = printer.quiet_sensor
    printer.quiet_sensor = lambda head: (unit.disconnect(), unit.reconnect(), real_quiet(head))[2]
    out = begin(rig)
    assert not out.ok and out.state == "stopped" and unit.moves == []
    assert "unit ace0 reconnected or changed identity since begin (session 3, frozen 2)" in out.reason


def test_an_abort_or_a_unit_reconnect_that_lands_while_the_barrier_runs_is_seen_after_it(rig, monkeypatch):
    """Addendum (a): the barrier yields to the reactor, so the abort flag and the unit's session are
    re-read after it returns, before anything is issued."""
    printer, unit, coord = rig["printer"], rig["unit"], rig["coord"]
    positioned(rig)
    real_settle = printer.settle_motion

    def settle_then_abort():
        r = real_settle()
        coord.request_abort("operator pressed stop")           # reaches the running stage
        return r
    printer.settle_motion = settle_then_abort
    moves = len(unit.moves)
    out = stage(rig, "advance", mm=5)
    assert not out.ok and out.state == "stopped" and "aborted while the motion barrier ran" in out.reason
    assert len(unit.moves) == moves and coord.operation_manager.abort_reason() == ""
    assert status(rig)["ace_positioning_mm"] == 5                  # nothing recorded for the refused step
    printer.settle_motion = lambda: (unit.disconnect(), unit.reconnect(), real_settle())[2]
    out = stage(rig, "cleanup", confirm=True)
    assert not out.ok and "unit ace0 reconnected or changed identity since begin (session 2, frozen 1)" in out.reason
    assert len(unit.moves) == moves


def test_barrier_uncertainty_is_keyed_under_the_trial_and_resolved_before_its_release(rig):
    """Addendum (b): the hold names the trial's op id (stage op, owned by the trial); recovery re-runs
    the barrier and releases the trial's reservations only once it returns."""
    printer, coord = rig["printer"], rig["coord"]
    positioned(rig)
    printer.settle_result = (False, "the motion barrier is still failing")
    out = stage(rig, "advance", mm=5)
    assert not out.ok
    trial = coord.current_trial()
    (key, why), = coord.operation_manager.motion_hold_reasons().items()
    assert key == "qualify#1:advance:3" and key.startswith(trial.op + ":") and trial.owns(key)
    assert coord.operation_manager.motion_submission_status()[key] == "qualify#1:advance:3:settle"
    assert stage(rig, "abort").ok
    order = []
    printer.verify_motion_stopped = lambda: (order.append("barrier"), (True, ""))[1]
    real_release = coord.operation_manager.reservations.release
    coord.operation_manager.reservations.release = lambda op: (order.append("release %s" % op), real_release(op))[1]
    report = coord.recover()
    assert order[0] == "barrier" and "release qualify#1" in order
    assert order.index("barrier") < order.index("release qualify#1")
    assert any("confirmed the toolhead is idle after qualify#1:advance:3" in a for a in report.applied)
    assert coord.operation_manager.motion_hold_reasons() == {} and held(rig) == []


def test_a_settle_motion_that_disappears_mid_trial_refuses_the_next_move_with_the_toolhead_uncertain(rig, monkeypatch):
    """Fix round 2: a printer that cannot establish that motion settled is never treated as settled."""
    printer, unit, coord = rig["printer"], rig["unit"], rig["coord"]
    positioned(rig)
    monkeypatch.delattr(type(printer), "settle_motion")
    moves = len(unit.moves)
    out = stage(rig, "advance", mm=5)
    assert not out.ok and out.state == "stopped"
    assert "PrinterSim printer adapter cannot establish that motion settled (no settle_motion)" in out.reason
    assert len(unit.moves) == moves and status(rig)["ace_positioning_mm"] == 5
    assert coord.operation_manager.motion_hold_reasons() == {"qualify#1:advance:3": "the PrinterSim printer adapter cannot establish "
                                                              "that motion settled (no settle_motion)"}
    out = stage(rig, "cleanup", confirm=True)
    assert not out.ok and "motion state is uncertain after qualify#1:advance:3" in out.reason
    assert stage(rig, "abort").ok
    report = coord.recover()
    assert any("trial 1 (aborted) stays held" in q for q in report.questions) and held(rig) == TRIAL_KEYS
    printer.verify_motion_stopped = lambda: (True, "")
    recover_closes(rig)


def test_an_abort_set_during_settle_is_refused_before_the_primitive_with_no_attempt_left_behind(rig):
    printer, unit, coord = rig["printer"], rig["unit"], rig["coord"]
    positioned(rig)
    real_settle = printer.settle_motion
    printer.settle_motion = lambda: (coord.request_abort("operator pressed stop"), real_settle())[1]
    before = list(status(rig)["attempted"])
    out = stage(rig, "pair", mm=3)
    assert not out.ok and out.state == "stopped" and "aborted while the motion barrier ran" in out.reason
    assert status(rig)["attempted"] == before                          # no provisional entry was ever made
    assert not any(m[3].startswith("qualify#1:pair") for m in unit.moves) and printer.extrudes == []
    assert coord.operation_manager.abort_reason() == "" and coord.operation_manager.motion_hold_reasons() == {}


# ================================================================== fix round 3: extruder uncertainty holds the printer


@pytest.mark.parametrize("how", ["raise", "timeout", "shutdown"])
def test_an_extruder_half_step_without_action_done_holds_printer_motion_until_the_barrier_returns(rig, monkeypatch, how):
    coord, printer = rig["coord"], rig["printer"]
    positioned(rig)
    printer.extrude_s = 1000
    if how == "raise":
        original = printer.extrude
        monkeypatch.setattr(printer, "extrude", lambda h, mm, op: (original(h, mm, op), (_ for _ in ()).throw(RuntimeError("after submission")))[1])
        with pytest.raises(RuntimeError):
            stage(rig, "pair", mm=3)
    elif how == "timeout":
        coord.config.action_timeout_s = 0.2
        out = stage(rig, "pair", mm=3)
        assert not out.ok and "ended without motion evidence" not in out.reason and "uncertain" in out.reason
    else:
        printer.fail_next("extrude", reason="the printer shut down before the move completed", motion="unknown")
        printer.extrude_s = 0.1
        out = stage(rig, "pair", mm=3)
        assert not out.ok
    trial = coord.current_trial()
    assert trial.state == "stopped" and trial.uncertain and trial.extruder_mm == 3
    assert list(coord.operation_manager.motion_hold_reasons()) == ["qualify#1:pair:3"] and coord.operation_manager.motion_submission_status()["qualify#1:pair:3"] == "qualify#1:pair:3:ext"
    assert stage(rig, "abort").ok
    printer.verify_motion_stopped = lambda: (False, "still moving")
    report = coord.recover()
    assert any("still moving" in q for q in report.questions) and any("trial 1 (aborted) stays held" in q for q in report.questions)
    assert coord.operation_manager.reservations.holder("printer:motion") == "qualify#1" and coord.current_trial() is not None
    printer.verify_motion_stopped = lambda: (True, "")
    recover_closes(rig)
    assert coord.operation_manager.reservations.all() == {} and coord.operation_manager.motion_hold_reasons() == {}


def test_a_cleanup_retract_that_raises_or_times_out_holds_printer_motion_too(rig, monkeypatch):
    coord, printer = rig["coord"], rig["printer"]
    paired(rig)
    assert stage(rig, "stop").ok
    printer.extrude_s = 1000
    coord.config.action_timeout_s = 0.2
    out = stage(rig, "cleanup", confirm=True)
    assert not out.ok and out.state == "stopped"
    assert status(rig)["attempted"][-1] == {"id": "qualify#1:cleanup:5:ext", "motor": "ext", "mm": 8,
                                            "outcome": "uncertain", "kind": "retract"}
    assert coord.operation_manager.motion_hold_reasons() == {"qualify#1:cleanup:5": "retract of 8 mm ended without motion evidence (timeout)"}
    assert stage(rig, "abort").ok
    printer.verify_motion_stopped = lambda: (False, "still moving")
    coord.recover()
    assert coord.operation_manager.reservations.holder("printer:motion") == "qualify#1"
    printer.verify_motion_stopped = lambda: (True, "")
    recover_closes(rig)


def test_a_late_action_done_for_the_held_half_step_clears_the_hold_and_nothing_else_does(rig):
    coord, printer, clock = rig["coord"], rig["printer"], rig["clock"]
    positioned(rig)
    printer.extrude_s = 5.0
    coord.config.action_timeout_s = 0.2
    assert not stage(rig, "pair", mm=3).ok
    assert "qualify#1:pair:3" in coord.operation_manager.motion_hold_reasons()
    clock.advance(6.0)                                                 # the extruder's own ACTION_DONE arrives late
    assert coord.operation_manager.motion_hold_reasons() == {}                                # the barrier for THAT submission completed
    assert coord.current_trial().uncertain and coord.operation_manager.reservations.holder("printer:motion") == "qualify#1"
    assert stage(rig, "abort").ok
    recover_closes(rig)


def test_an_action_failed_whose_barrier_completed_raises_no_hold_but_a_silent_one_does(rig):
    """The adapter's ACTION_FAILED always says what it knows about motion: "stopped" is a completed
    barrier (no hold); no `motion` field at all is silence, which is not evidence, so the hold stands."""
    coord, printer = rig["coord"], rig["printer"]
    positioned(rig)
    printer.fail_next("extrude", reason="Move exceeds maximum extrusion", motion="stopped")
    out = stage(rig, "pair", mm=3)
    assert not out.ok and coord.operation_manager.motion_hold_reasons() == {} and coord.current_trial().uncertain
    assert stage(rig, "abort").ok
    recover_closes(rig)
    rig["loaded"].set("h0", HeadLoad.empty(Evidence.TOOLHEAD_SENSOR))
    printer.set_sensor("h0", False)
    positioned(rig, trial=2)
    printer.fail_next("extrude", reason="Move exceeds maximum extrusion")     # no motion field: silence
    assert not stage(rig, "pair", trial=2, mm=3).ok
    assert coord.operation_manager.motion_hold_reasons() == {"qualify#2:pair:3": "extrude of 3 mm ended without motion evidence "
                                                          "(Move exceeds maximum extrusion)"}


def test_correlated_stopped_evidence_on_a_failed_half_step_needs_no_barrier_at_recovery(rig):
    """Round 3 refinement: an ACTION_FAILED for THAT submission carrying motion="stopped" proves the
    adapter's barrier completed. The filament attempt is still uncertain, but the trial goes
    stop -> abort -> recover with no barrier requirement at all."""
    coord, printer = rig["coord"], rig["printer"]
    positioned(rig)
    printer.fail_next("extrude", reason="Move exceeds maximum extrusion", motion="stopped")
    out = stage(rig, "pair", mm=3)
    assert not out.ok and out.state == "stopped"
    assert "qualify#1:pair:3:ext" in coord.operation_manager.stopped_submissions()                 # the correlated evidence was kept
    assert coord.operation_manager.motion_hold_reasons() == {} and coord.operation_manager.motion_submission_status() == {}
    st = status(rig)
    assert st["attempted"][-1] == {"id": "qualify#1:pair:3:ext", "motor": "ext", "mm": 3, "outcome": "uncertain",
                                   "kind": "step"}
    assert not stage(rig, "cleanup", confirm=True).ok                   # uncertain filament: only stop/abort
    assert stage(rig, "stop").ok and stage(rig, "abort").ok
    barriers = []
    printer.verify_motion_stopped = lambda: (barriers.append(True), (False, "would fail if asked"))[1]
    recover_closes(rig)
    assert barriers == [] and coord.operation_manager.reservations.all() == {}


def test_stopped_evidence_from_another_session_or_an_older_action_never_clears_or_prevents_the_hold(rig):
    from openace.interfaces.types import Event, EventKind
    coord, printer, clock = rig["coord"], rig["printer"], rig["clock"]
    positioned(rig)
    printer.extrude_s = 1000
    coord.config.action_timeout_s = 0.2
    assert not stage(rig, "pair", mm=3).ok
    assert coord.operation_manager.motion_submission_status()["qualify#1:pair:3"] == "qualify#1:pair:3:ext"
    # A "stopped" ACTION_FAILED for an OLDER submission of the same stage (the park is index 0 of begin,
    # but here the ACE half's stop is not a printer submission; use a fresh printer op id that is not the
    # held submission) and one from a PREVIOUS printer session for the held id: neither clears it.
    coord.on_printer_event(Event(EventKind.ACTION_DONE, "printer", printer._session - 1, 10 ** 6,
                                 "qualify#1:pair:3:ext", {"op": "extrude", "motion": "stopped"}))
    coord.on_printer_event(Event(EventKind.ACTION_DONE, "printer", printer._session, 10 ** 6,
                                 "qualify#1:begin:1:park", {"op": "park", "motion": "stopped"}))
    assert coord.operation_manager.motion_hold_reasons() == {"qualify#1:pair:3": "extrude of 3 mm ended without motion evidence (timeout)"}
    # The held submission's OWN completion, in the right session, clears it.
    clock.advance(1001.0)
    assert coord.operation_manager.motion_hold_reasons() == {}


# D15: supervised reverse pairs, never credit nominal tip shaping or repeat a partial pair.
def reverse_ready(rig, limit=133):
    p = rig['printer']
    p._active = 'h0'
    # Use the simulator's public selection control before entry, not a trial move.
    p.select_head('h0', 'operator')
    rig['clock'].advance(3)
    p.set_sensor('h0', True)
    # Reverse tests control inlet evidence explicitly; a 1 mm command does not prove clearance.
    rig['unit']._printer = None
    p._temps['h0'] = [250.0, 250.0]
    rig['loaded'].mark_unknown('h0')
    out = stage(rig, 'unload_begin', unit='ace0', slot=0, temp=250, limit=limit, confirm=True)
    assert out.ok, out.reason
    return out


def test_reverse_entry_freezes_target_separately_and_never_credits_tip_shaping(rig):
    reverse_ready(rig)
    st = status(rig)
    assert st['mode'] == 'reverse' and st['reverse_temp'] == 250
    assert st['frozen']['nozzle_temp'] == 210
    assert st['reverse_limit'] == 133 and st['reverse_totals'] == {'ace': 0, 'ext': 0}
    assert not rig['unit'].moves and not rig['printer'].retracts
    assert held(rig) == TRIAL_KEYS


def test_reverse_first_mm_one_then_five_single_stop_and_exact_order(rig):
    reverse_ready(rig)
    assert not stage(rig, 'unload_pair', trial=1, mm=5).ok
    order = []
    p, u = rig['printer'], rig['unit']
    retract, ace = p.retract, u.retract
    p.retract = lambda h, n, op: (order.append(('ext', n)), retract(h, n, op))[1]
    u.retract = lambda slot, n, seconds, op: (order.append(('ace', n)), ace(slot, n, seconds, op))[1]
    for n in (1, 5):
        before = len([c for c in u.calls if c[0] == 'stop'])
        out = stage(rig, 'unload_pair', trial=1, mm=n)
        assert out.ok, out.reason
        assert len([c for c in u.calls if c[0] == 'stop']) == before + 1
    assert order == [('ext', 1), ('ace', 1), ('ext', 5), ('ace', 5)]
    assert status(rig)['reverse_totals'] == {'ace': 6, 'ext': 6}
    assert not any(p.quieted.values())
    assert rig['loaded'].get('h0').state == 'unknown'


@pytest.mark.parametrize('mm', [0, -1, 1.5, True, 6])
def test_reverse_mm_bounds_without_submission(rig, mm):
    reverse_ready(rig)
    assert not stage(rig, 'unload_pair', trial=1, mm=mm).ok
    assert not rig['unit'].moves and not rig['printer'].retracts


def test_reverse_limit_and_forward_stages_refused(rig):
    reverse_ready(rig, limit=1)
    assert stage(rig, 'unload_pair', trial=1, mm=1).ok
    assert not stage(rig, 'unload_pair', trial=1, mm=1).ok
    for name in ('advance', 'pair', 'assist_begin', 'cleanup'):
        assert not stage(rig, name, trial=1, mm=1, confirm=True).ok
    assert stage(rig, 'stop', trial=1).ok
    assert not stage(rig, 'cleanup', trial=1, confirm=True).ok
    assert stage(rig, 'abort', trial=1).ok
    rig['coord'].recover()
    assert not held(rig) and rig['coord'].current_trial() is None


@pytest.mark.parametrize('change', ['temperature', 'park', 'mount', 'session', 'job'])
def test_reverse_change_between_halves_never_issues_ace(rig, change):
    reverse_ready(rig)
    p, u, c = rig['printer'], rig['unit'], rig['coord']
    real = p.retract
    def retract(h, n, op):
        result = real(h, n, op)
        if change == 'temperature':
            p._temps[h] = [240, 240]
        elif change == 'park':
            p.at_park_result = (False, 'moved')
        elif change == 'mount':
            p.mounted_override[h] = False
        elif change == 'session':
            u.disconnect()
        else:
            c.qualification_guard = lambda: 'print started'
        return result
    p.retract = retract
    out = stage(rig, 'unload_pair', trial=1, mm=1)
    if change == 'temperature':
        assert out.ok, out  # D17: completed extruder half does not thermally gate its ACE take-up.
        assert len(u.moves) == 1 and status(rig)['reverse_totals'] == {'ace': 1, 'ext': 1}
        assert not stage(rig, 'unload_pair', trial=1, mm=1).ok  # the NEXT extruder still refuses.
        return
    assert not out.ok and out.state == 'stopped'
    assert not u.moves
    assert status(rig)['reverse_totals']['ext'] == 1
    assert held(rig) == TRIAL_KEYS and not any(p.quieted.values())
    assert not stage(rig, 'unload_pair', trial=1, mm=1).ok


def test_reverse_exception_keeps_attempt_and_printer_hold_until_barrier(rig):
    reverse_ready(rig)
    def retract(*args):
        raise RuntimeError('submitted then raised')
    rig['printer'].retract = retract
    with pytest.raises(RuntimeError):
        stage(rig, 'unload_pair', trial=1, mm=1)
    assert status(rig)['attempted'][0]['outcome'] == 'uncertain'
    assert rig['coord'].operation_manager.motion_hold_reasons()
    rig['printer'].settle_result = (False, 'still moving')
    # Recovery uses verify_motion_stopped, not the entry settle test control.
    rig['printer'].verify_motion_stopped = lambda: (False, 'still moving')
    rig['coord'].recover()
    assert held(rig) == TRIAL_KEYS
    rig['printer'].verify_motion_stopped = lambda: (True, '')
    rig['coord'].recover()
    assert not held(rig)


def test_reverse_finish_needs_clear_and_assessment_then_resolve(rig):
    reverse_ready(rig)
    assert not stage(rig, 'unload_finish', trial=1, confirm=False).ok
    rig['printer'].set_sensor('h0', False)
    out = stage(rig, 'unload_finish', trial=1, confirm=True)
    assert out.ok, out.reason
    assert out.state == 'cleaned' and rig['loaded'].get('h0').state == 'unknown'
    assert rig['unit'].moves[0][:3] == ('retract', 0, rig['coord'].config.retract_mm)
    assert stage(rig, 'resolve', trial=1, confirm=True, result='clear').ok
    assert rig['loaded'].get('h0').verified_empty and not held(rig)


@pytest.mark.parametrize('present', [True, None])
def test_reverse_finish_refuses_present_or_unavailable(rig, present):
    reverse_ready(rig)
    rig['printer'].set_sensor('h0', present)
    assert not stage(rig, 'unload_finish', trial=1, confirm=True).ok
    assert not rig['unit'].moves and not rig['printer'].retracts


def test_reverse_entry_refuses_envelope_overrun_and_out_of_range_temp(rig):
    for temp, limit in ((250, 134), (301, 100), (100, 100)):
        rig['loaded'].mark_unknown('h0')
        rig['printer'].set_sensor('h0', True)
        out = stage(rig, 'unload_begin', unit='ace0', slot=0, temp=temp, limit=limit, confirm=True)
        assert not out.ok and not held(rig)


@pytest.mark.parametrize('failure', ['raise', 'reject', 'disconnect'])
def test_reverse_ace_failure_preserves_completed_extruder_and_bounds(rig, failure):
    reverse_ready(rig)
    u = rig['unit']
    original = u.retract
    def retract(slot, mm, seconds, op):
        if failure == 'reject':
            return OpResult(False, op, 'not sent')
        if failure == 'disconnect':
            result = original(slot, mm, seconds, op)
            u.disconnect()
            return result
        raise RuntimeError('ACE write uncertainty')
    u.retract = retract
    if failure == 'raise':
        with pytest.raises(RuntimeError):
            stage(rig, 'unload_pair', trial=1, mm=1)
    else:
        assert not stage(rig, 'unload_pair', trial=1, mm=1).ok
    st = status(rig)
    assert st['stage'] == 'stopped' and st['reverse_totals']['ext'] == 1
    assert st['reverse_totals']['ace'] == (0 if failure == 'reject' else 1)
    assert held(rig) == TRIAL_KEYS
    assert not stage(rig, 'unload_pair', trial=1, mm=1).ok


def test_reverse_barrier_failure_before_first_move_holds_resources(rig):
    reverse_ready(rig)
    rig['printer'].settle_result = (False, 'shutdown or unfinished moves')
    assert not stage(rig, 'unload_pair', trial=1, mm=1).ok
    assert rig['coord'].operation_manager.motion_hold_reasons() and held(rig) == TRIAL_KEYS
    assert not rig['unit'].moves and not rig['printer'].retracts


def test_reverse_quiet_failure_restores_without_retract(rig):
    reverse_ready(rig)
    rig['printer'].fail_next('quiet_sensor', reason='cancel delayed pause failed')
    assert not stage(rig, 'unload_pair', trial=1, mm=1).ok
    assert not rig['unit'].moves and not rig['printer'].retracts
    assert not any(rig['printer'].quieted.values())


def test_reverse_stop_then_abort_does_not_reopen_via_stale_trial(rig):
    reverse_ready(rig)
    assert not stage(rig, 'unload_pair', trial=0, mm=1).ok
    assert stage(rig, 'stop', trial=1).ok
    assert stage(rig, 'stop', trial=1).ok
    assert stage(rig, 'abort', trial=1).ok
    rig['coord'].recover()
    assert not stage(rig, 'unload_pair', trial=1, mm=1).ok


def test_reverse_begin_confirms_known_assist_off_before_borrowing_lease(rig):
    from types import SimpleNamespace
    c, u = rig['coord'], rig['unit']
    u.declare(assist=AssistCaps(kind=ASSIST_BUFFER, required_while_loading=True))
    assert c.select_tool(0).ok
    owner = c.buffer_owners['h0']['id']
    assert c.operation_manager.reservations.holder('unit:ace0') == owner
    reverse_ready(rig)
    assert 'h0' not in c.buffer_owners
    assert c.operation_manager.reservations.holder('unit:ace0') == 'qualify#1'


def test_reverse_begin_unconfirmed_assist_off_keeps_obligation(rig):
    from types import SimpleNamespace
    c, u, p = rig['coord'], rig['unit'], rig['printer']
    u.declare(assist=AssistCaps(kind=ASSIST_BUFFER, required_while_loading=True))
    assert c.select_tool(0).ok
    rig['loaded'].mark_unknown('h0')
    p._temps['h0'] = [250, 250]
    u.assist = lambda slot, enabled, op, **_kw: OpResult(False, op, 'refused')
    out = stage(rig, 'unload_begin', unit='ace0', slot=0, temp=250, limit=133, confirm=True)
    assert not out.ok
    assert c.stop_pending.get('ace0') and c.operation_manager.reservations.holder('unit:ace0') is not None


@pytest.mark.parametrize('present', [None])
def test_reverse_entry_needs_available_unknown_head(rig, present):
    rig['loaded'].mark_unknown('h0')
    rig['printer'].set_sensor('h0', present)
    out = stage(rig, 'unload_begin', unit='ace0', slot=0, temp=250, limit=133, confirm=True)
    assert not out.ok and not held(rig)


@pytest.mark.parametrize('presence', [False, None])
def test_reverse_no_more_pairs_when_inlet_clears_or_is_unavailable(rig, presence):
    reverse_ready(rig)
    rig['printer'].set_sensor('h0', presence)
    assert not stage(rig, 'unload_pair', trial=1, mm=1).ok
    assert not rig['unit'].moves and not rig['printer'].retracts


# D16: independently budgeted, explicitly commanded extra ACE retracts.
def cleaned_reverse(rig, ace_limit=200):
    p = rig['printer']
    p.select_head('h0', 'operator')
    rig['clock'].advance(3)
    p._temps['h0'] = [250., 250.]
    p.set_sensor('h0', False)
    rig['unit']._printer = None
    rig['loaded'].mark_unknown('h0')
    out = stage(rig, 'unload_begin', unit='ace0', slot=0, temp=250, limit=133,
                ace_limit=ace_limit, confirm=True)
    assert out.ok and out.state == 'cleaned', out.reason
    return out


def test_d16_clear_entry_no_motion_and_independent_budget(rig):
    cleaned_reverse(rig, 1000)
    st = status(rig)
    assert st['entry_inlet'] is False and st['extra_ace_budget']['limit_mm'] == 1000
    assert st['finish_commanded_mm'] == 0 and not rig['unit'].moves
    assert not rig['printer'].retracts and rig['loaded'].get('h0').state == 'unknown'
    assert not stage(rig, 'unload_pair', trial=1, mm=1).ok
    assert not stage(rig, 'unload_finish', trial=1, confirm=True).ok


def test_d16_explicit_single_commands_budget_exhaustion_no_refill(rig):
    cleaned_reverse(rig, 205)
    u = rig['unit']
    for mm in (5, 200):
        stops = len([c for c in u.calls if c[0] == 'stop'])
        assert stage(rig, 'unload_more', trial=1, mm=mm).ok
        assert len([c for c in u.calls if c[0] == 'stop']) == stops + 1
    assert [m[2] for m in u.moves] == [5, 200]
    assert status(rig)['extra_ace_budget'] == dict(limit_mm=205, attempted_mm=205, completed_mm=205, remaining_mm=0)
    assert not stage(rig, 'unload_more', trial=1, mm=1).ok
    assert not stage(rig, 'unload_begin', unit='ace0', slot=0, temp=250, limit=133, ace_limit=1000, confirm=True).ok
    assert stage(rig, 'resolve', trial=1, result='clear', confirm=True).ok


@pytest.mark.parametrize('mm', [0, -1, 201, 1.5, True])
def test_d16_per_command_bounds(rig, mm):
    cleaned_reverse(rig, 1000)
    assert not stage(rig, 'unload_more', trial=1, mm=mm).ok
    assert not rig['unit'].moves and status(rig)['extra_ace_budget']['remaining_mm'] == 1000


@pytest.mark.parametrize('limit', [0, -1, 1001, 1.5, True])
def test_d16_entry_budget_bounds(rig, limit):
    out = stage(rig, 'unload_begin', unit='ace0', slot=0, temp=250, limit=133, ace_limit=limit, confirm=True)
    assert not out.ok and 'ACE_LIMIT' in out.reason
    assert rig['coord'].current_trial() is None


@pytest.mark.parametrize('reading', [True, None])
@pytest.mark.parametrize('when', ['before', 'after'])
def test_d16_fresh_inlet_both_sides_no_budget_refund_after_motion(rig, reading, when):
    cleaned_reverse(rig)
    p, u = rig['printer'], rig['unit']
    if when == 'before':
        p.set_sensor('h0', reading)
    else:
        real = u.retract
        u.retract = lambda *a: (p.set_sensor('h0', reading), real(*a))[1]
    out = stage(rig, 'unload_more', trial=1, mm=5)
    assert not out.ok and out.state == 'stopped' and held(rig) == TRIAL_KEYS
    assert status(rig)['extra_ace_budget']['attempted_mm'] == (0 if when == 'before' else 5)
    assert not any(p.quieted.values())


def test_d16_entry_changed_during_barrier_does_not_switch_mode(rig):
    cleaned_reverse(rig)
    assert stage(rig, 'abort', trial=1).ok
    rig['coord'].recover()
    rig['loaded'].mark_unknown('h0')
    p = rig['printer']
    real = p.settle_motion
    p.settle_motion = lambda: (p.set_sensor('h0', True), real())[1]
    out = stage(rig, 'unload_begin', unit='ace0', slot=0, temp=250, limit=133, confirm=True)
    assert not out.ok and out.state == 'stopped' and 'changed' in out.reason
    assert not rig['unit'].moves


@pytest.mark.parametrize('failure', ['reject', 'exception', 'disconnect'])
def test_d16_failed_submission_accounting(rig, failure):
    cleaned_reverse(rig)
    u = rig['unit']
    real = u.retract
    def retract(*a):
        if failure == 'reject':
            return OpResult(False, a[-1], 'not submitted')
        if failure == 'exception':
            raise RuntimeError('uncertain write')
        result = real(*a)
        u.disconnect()
        return result
    u.retract = retract
    if failure == 'exception':
        with pytest.raises(RuntimeError):
            stage(rig, 'unload_more', trial=1, mm=5)
    else:
        assert not stage(rig, 'unload_more', trial=1, mm=5).ok
    assert status(rig)['extra_ace_budget']['attempted_mm'] == (0 if failure == 'reject' else 5)
    assert held(rig) == TRIAL_KEYS


def test_d16_finish_never_consumes_or_resets_more_budget(rig):
    reverse_ready(rig)
    rig['printer'].set_sensor('h0', False)
    assert stage(rig, 'unload_finish', trial=1, confirm=True).ok
    assert status(rig)['finish_commanded_mm'] == rig['coord'].config.retract_mm
    assert status(rig)['extra_ace_budget']['remaining_mm'] == 200
    assert stage(rig, 'unload_more', trial=1, mm=5).ok
    assert not stage(rig, 'unload_finish', trial=1, confirm=True).ok
    assert status(rig)['extra_ace_budget']['remaining_mm'] == 195


def test_d16_timeout_retains_attempt_and_old_trial_cannot_continue(rig):
    cleaned_reverse(rig)
    u = rig['unit']
    u.retract = lambda slot, mm, seconds, op: OpResult(True, op)  # accepted; never completes
    assert not stage(rig, 'unload_more', trial=1, mm=5).ok
    assert status(rig)['extra_ace_budget']['attempted_mm'] == 5
    assert status(rig)['extra_ace_budget']['completed_mm'] == 0
    rig['coord'].recover()
    assert not stage(rig, 'unload_more', trial=1, mm=5).ok


def test_d16_clear_entry_rejects_verified_empty_without_forget(rig):
    rig['printer'].set_sensor('h0', False)
    out = stage(rig, 'unload_begin', unit='ace0', slot=0, temp=250, limit=133, confirm=True)
    assert not out.ok and 'unknown' in out.reason and not held(rig)
