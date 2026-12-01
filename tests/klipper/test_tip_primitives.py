"""TIP-01 step 3: the adapter's tip-shaping primitives on the Klipper fake (T2 exact lines, one
save/restore pair; T6 heating and settling)."""
import pytest

from openace.domain import tip_recipe as tr
from openace.interfaces.types import EventKind
from tests.klipper.test_zr_ultra_printer import build_rig


@pytest.fixture
def rig(tmp_path):
    made = build_rig(tmp_path)
    gcode = made["printer"].lookup_object("gcode")
    made["checkpoints"] = []
    gcode.register_command("_OPENACE_TIP_CHECKPOINT", lambda gcmd: made["checkpoints"].append(1))
    yield made
    made["adapter"].stop()


def _segment_moves(segment):
    return [(m.e, m.f, m.dwell_s) for m in segment.moves]


def test_segment_lines_are_exact_with_checkpoints_between_moves(rig):
    pla = tr.profile_from_class(tr.load_recipe(), "pla")
    segs = tr.segments(pla)
    lines = rig["adapter"].tip_segment_lines(_segment_moves(segs[1]))
    assert lines == ["M83", "G92 E0", "M220 S100", "M221 S100",
                     "G1 E-35 F3300", "_OPENACE_TIP_CHECKPOINT", "G1 E-5 F25", "_OPENACE_TIP_CHECKPOINT",
                     "G1 E-100 F1500", "M400"]
    soft = tr.segments(tr.profile_from_class(tr.load_recipe(), "soft"))[1]
    assert rig["adapter"].tip_segment_lines(_segment_moves(soft))[4:6] == ["G1 E-27 F2700",
                                                                             "_OPENACE_TIP_CHECKPOINT"]
    assert "G1 E-5.5 F40" in rig["adapter"].tip_segment_lines(_segment_moves(soft))


@pytest.mark.parametrize("cls", tr.CLASSES)
def test_a_whole_class_runs_with_one_save_and_one_restore(rig, cls):
    """T2: one SAVE_GCODE_STATE NAME=_openace_tip, each segment's lines, one RESTORE at the end, no
    outer state inside, and no fan or dwell lines for v1."""
    adapter, move = rig["adapter"], rig["printer"].lookup_object("gcode_move")
    profile = tr.profile_from_class(tr.load_recipe(), cls)
    move.log[:] = []
    assert adapter.save_tip_state("h0", "op") == (True, "")
    for i, seg in enumerate(tr.segments(profile)):
        assert adapter.run_tip_segment("h0", _segment_moves(seg), "op:tip:%d" % i).ok
    assert adapter.restore_tip_state("h0", "op") == (True, "")
    log = move.log
    assert log[0] == "SAVE_GCODE_STATE NAME=_openace_tip" and log[-1] == "RESTORE_GCODE_STATE NAME=_openace_tip"
    assert sum(1 for l in log if "GCODE_STATE" in l) == 2 and not any("_openace_outer" in l for l in log)
    commanded = [m["E"] for m in move.moves]
    assert commanded == [m.e for m in tr.moves_of(profile)]
    assert not any(l.startswith(("M106", "M107", "G4")) for l in log)
    done = [e for e in rig["events"] if e.kind == EventKind.ACTION_DONE and e.data["op"] == "tip_segment"]
    assert len(done) == len(tr.segments(profile))


def test_a_checkpoint_that_raises_fails_the_segment_after_its_barrier(rig):
    printer, adapter = rig["printer"], rig["adapter"]
    gcode = printer.lookup_object("gcode")

    def stop(gcmd):
        raise gcmd.error("openace: stopped")
    gcode.register_command("_OPENACE_TIP_CHECKPOINT", None)
    gcode.register_command("_OPENACE_TIP_CHECKPOINT", stop)
    waits = printer.lookup_object("toolhead").waits
    with pytest.raises(Exception):
        # a plain command error (not an owned interruption) keeps its identity
        adapter.run_tip_segment("h0", [(-35, 3000, 0), (-5, 50, 0)], "op:tip:1")
    assert printer.lookup_object("toolhead").waits > waits
    failed = [e for e in rig["events"] if e.kind == EventKind.ACTION_FAILED]
    assert failed and failed[-1].data["op"] == "tip_segment" and failed[-1].data["submitted"] is True


def test_segment_refused_on_the_wrong_head(rig):
    result = rig["adapter"].run_tip_segment("h1", [(-5, 300, 0)], "op")
    assert not result.ok and "Head 2 is not the active head" in result.reason and "h1" not in result.reason


def test_restore_is_skipped_after_a_shutdown(rig):
    rig["adapter"].save_tip_state("h0", "op")
    rig["printer"].invoke_shutdown("test")
    ok, why = rig["adapter"].restore_tip_state("h0", "op")
    assert not ok and "shut down" in why
    assert not any("RESTORE" in l for l in rig["printer"].lookup_object("gcode_move").log)


def test_tip_limits_read_the_extruder_section_and_the_load_geometry(rig):
    limits, why = rig["adapter"].tip_limits("h0")
    assert why == "" and limits.label == "Head 1"
    assert limits.max_extrude_only_distance == 1000 and limits.load_mm == 100 and limits.capture_mm == 23
    assert limits.min_extrude_temp == 175


def test_tip_limits_name_what_is_missing(tmp_path):
    rig = build_rig(tmp_path, capture_mm={"h0": 0, "h1": 23})
    try:
        limits, why = rig["adapter"].tip_limits("h0")
        assert limits is None and "capture distance is not set" in why
    finally:
        rig["adapter"].stop()


# ------------------------------------------------------------------ T6 heating
def _heater(rig, name="extruder"):
    return rig["printer"].lookup_object("heaters").heater(name)


def test_heating_uses_the_physical_primitive_and_waits_to_settle(rig):
    adapter, host = rig["adapter"], rig["host"]
    log = rig["printer"].lookup_object("gcode_move").log
    start = rig["reactor"].monotonic()
    assert adapter.heat_and_settle("h0", 250, "op:tip:heat").ok
    assert host.heater_primitive.calls[-1] == (0, 250.0, False)
    assert not any(l.startswith("M109") for l in log)
    done = [e for e in rig["events"] if e.kind == EventKind.ACTION_DONE and e.data["op"] == "tip_heat"]
    assert done and done[-1].data["target"] == 250
    assert abs(_heater(rig).current - 250) <= 2
    assert rig["reactor"].monotonic() - start >= 3.0          # held in band for the settle time


def test_cooling_waits_for_the_drop(rig):
    """PETG shapes at 235 after printing at 250: the wait covers a drop too."""
    heaters = rig["printer"].lookup_object("heaters")
    heaters.set_temperature("extruder", 250, False)
    heaters._advance_temperatures(10.0)
    heaters.ramp_c_per_s = 1.0
    start = rig["reactor"].monotonic()
    assert rig["adapter"].heat_and_settle("h0", 235, "op:tip:heat", timeout_s=180).ok
    assert abs(_heater(rig).current - 235) <= 2
    assert rig["reactor"].monotonic() - start >= 13 + 3


def test_a_stop_during_heating_ends_it_as_stopped(rig):
    calls = []

    def abort():
        calls.append(1)
        return "stopped by the operator" if len(calls) > 3 else ""
    rig["printer"].lookup_object("heaters").ramp_c_per_s = 0.5
    assert rig["adapter"].heat_and_settle("h0", 250, "op:tip:heat", abort_check=abort).ok
    failed = [e for e in rig["events"] if e.kind == EventKind.ACTION_FAILED]
    assert failed[-1].data["op"] == "tip_heat" and failed[-1].data.get("stopped") is True


def test_a_timeout_fails_it(rig):
    rig["printer"].lookup_object("heaters").ramp_c_per_s = 0.1
    assert rig["adapter"].heat_and_settle("h0", 250, "op:tip:heat", timeout_s=5).ok
    failed = [e for e in rig["events"] if e.kind == EventKind.ACTION_FAILED]
    assert failed[-1].data["op"] == "tip_heat" and "did not settle at 250 C within 5 s" in failed[-1].data["reason"]
    assert not failed[-1].data.get("stopped")


# ------------------------------------------------------------------ T13 print state
def _print_state(rig):
    gcode = rig["printer"].lookup_object("gcode")
    for line in ("M82", "M221 S95", "M220 S90", "G92 E100", "G1 E105 F1800"):
        gcode.run(line)
    return rig["printer"].lookup_object("gcode_move").get_status()


def _shape(rig, profile, fail_at=None, how=None):
    adapter = rig["adapter"]
    gcode = rig["printer"].lookup_object("gcode")
    assert adapter.save_tip_state("h0", "op") == (True, "")
    try:
        for i, seg in enumerate(tr.segments(profile)):
            if i == fail_at:
                gcode.register_command("_OPENACE_TIP_CHECKPOINT", None)
                if how == "stop":
                    def stop(gcmd):
                        raise rig["adapter"].ActionInterrupted("openace: stopped")
                    gcode.register_command("_OPENACE_TIP_CHECKPOINT", stop)
                else:
                    def broken(gcmd):
                        raise rig["adapter"].ActionInterrupted("extruder error")
                    gcode.register_command("_OPENACE_TIP_CHECKPOINT", broken)
            adapter.run_tip_segment("h0", _segment_moves(seg), "op:tip:%d" % i)
            if i == fail_at:
                break
    finally:
        assert adapter.restore_tip_state("h0", "op") == (True, "")


@pytest.mark.parametrize("outcome", ["done", "stopped", "failed"])
def test_t13_an_m82_print_keeps_its_e_mode_position_and_factors(rig, outcome):
    before = _print_state(rig)
    assert before["absolute_extrude"] is True and before["e_gcode"] == 105
    move = rig["printer"].lookup_object("gcode_move")
    move.log[:] = []
    pla = tr.profile_from_class(tr.load_recipe(), "pla")
    _shape(rig, pla, fail_at=None if outcome == "done" else 1, how=outcome)
    after = move.get_status()
    for key in ("absolute_extrude", "absolute_coordinates", "speed_factor", "extrude_factor", "e_gcode"):
        assert after[key] == before[key], key
    states = [l for l in move.log if "GCODE_STATE" in l]
    assert states[0] == "SAVE_GCODE_STATE NAME=_openace_tip"
    assert states[-1] == "RESTORE_GCODE_STATE NAME=_openace_tip"      # the restore is the last one
    assert not any("_openace_outer" in l for l in states)
    # the moves themselves ran relative, at 100 % flow and speed
    tip_moves = move.moves[1:]
    assert all(not m["absolute_extrude"] and m["extrude_factor"] == 1 and m["speed_factor"] == 1
               for m in tip_moves)
