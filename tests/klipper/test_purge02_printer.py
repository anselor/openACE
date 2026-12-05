"""PURGE-02 §A/§E on the printer side: the push and the purge are separate calls of openACE's own purge
macro, every purge call passes PUSH=0, the step-down prime, and the old-macro fallback."""
import logging

import pytest

from openace.interfaces.types import EventKind
from tests.klipper.test_zr_ultra_printer import kinds, rig, rig_factory   # noqa: F401  (fixtures)


def staged(rig):
    """openACE's own rev-2 macro: it declares `openace_push_mm`."""
    macro = rig["printer"].lookup_object("gcode_macro _OPENACE_ZRU_PURGE")
    macro.variables["openace_push_mm"] = 0
    return macro


def params(macro):
    return [(c.get("PUSH"), c.get("PURGE")) for c in macro.calls]


def test_the_push_and_the_purge_are_separate_calls_and_the_purge_passes_push_0(rig):
    macro = staged(rig)
    steps = []
    assert rig["adapter"].finish_load("h0", 200.0, "op:fin", push_mm=37.0, on_step=steps.append).ok
    assert params(macro) == [("37.00", "0"), ("0", "200.0")]
    assert steps == ["push", "purge"]
    assert len(rig["printer"].lookup_object("gcode_macro WIPE_NOZZLE").calls) == 1


def test_an_unmeasured_head_pushes_load_mm_and_says_so_once(rig, caplog):
    macro = staged(rig)
    with caplog.at_level(logging.INFO):
        assert rig["adapter"].finish_load("h0", 50.0, "op:a").ok
        assert rig["adapter"].finish_load("h0", 50.0, "op:b").ok
    assert params(macro)[0] == ("100.00", "0")
    said = [r.getMessage() for r in caplog.records if "load length not measured" in r.getMessage()]
    assert said == ["openace: Head 1: load length not measured; using 100 mm"]


def test_stepping_down_sets_t_new_waits_then_primes_the_minimum(rig):
    macro = staged(rig)
    heaters = rig["printer"].lookup_object("heaters")
    order = []
    macro.on_call = lambda gcmd: order.append(("purge", gcmd.get("PURGE"),
                                               heaters.lookup_heater("extruder").target))
    assert rig["adapter"].finish_load("h0", 300.0, "op:fin", push_mm=40.0, step_down_c=190.0,
                                      prime_mm3=15.0).ok
    assert params(macro) == [("40.00", "0"), ("0", "300.0"), ("0", "15.0")]
    assert order[1][2] == 210.0 and order[2][2] == 190.0          # whole purge hot, prime at T_new
    assert abs(heaters.lookup_heater("extruder").current - 190.0) <= 1.0


def test_an_old_or_custom_macro_gets_one_call_and_no_step_down(rig, caplog):
    macro = rig["printer"].lookup_object("gcode_macro _OPENACE_ZRU_PURGE")   # no openace_push_mm
    with caplog.at_level(logging.INFO):
        assert rig["adapter"].finish_load("h0", 200.0, "op:a", push_mm=37.0, step_down_c=190.0).ok
        assert rig["adapter"].finish_load("h0", 200.0, "op:b", push_mm=37.0).ok
    assert params(macro) == [(None, "200.0"), (None, "200.0")]
    assert rig["printer"].lookup_object("heaters").lookup_heater("extruder").target == 210.0
    said = [r for r in caplog.records if "PUSH" in r.getMessage()]
    assert len(said) == 1


def test_the_reported_extrusion_is_the_sum_of_the_calls_and_names_the_push(rig):
    macro = staged(rig)
    macro.variables["openace_extruded_mm"] = -1

    def run(gcmd):
        macro.variables["openace_extruded_mm"] = float(gcmd.get("PUSH")) + float(gcmd.get("PURGE")) / 2.405
    macro.on_call = run
    assert rig["adapter"].finish_load("h0", 240.5, "op:fin", push_mm=37.0).ok
    done = kinds(rig["events"], EventKind.ACTION_DONE)[-1].data
    assert abs(done["extrusion"]["extruded_mm"] - 137.0) < 1e-6
    assert done["extrusion"]["pushed_mm"] == 37.0


def test_a_failure_after_the_push_reports_the_push(rig):
    macro = staged(rig)
    macro.variables["openace_extruded_mm"] = -1

    def run(gcmd):
        if gcmd.get("PUSH") != "0":
            macro.variables["openace_extruded_mm"] = float(gcmd.get("PUSH"))
            return
        macro.variables["openace_extruded_mm"] = 0
        raise RuntimeError("purge refused")
    macro.on_call = run
    with pytest.raises(RuntimeError, match="purge refused"):
        rig["adapter"].finish_load("h0", 100.0, "op:fin", push_mm=37.0)
    failed = kinds(rig["events"], EventKind.ACTION_FAILED)[-1].data
    assert failed["extrusion"]["pushed_mm"] == 37.0 and failed["extrusion"]["extruded_mm"] == 37.0


def test_capabilities_and_preflight_carry_sensor_to_nozzle(rig_factory):
    from openace.interfaces.printer import PrinterHead, PrinterHeads
    rig = rig_factory()
    adapter = rig["adapter"]
    adapter.heads = PrinterHeads([PrinterHead("h0", "extruder", 0, "filament_switch_sensor filament0", 62),
                                  PrinterHead("h1", "extruder1", 1, "filament_switch_sensor filament1", 2000)])
    assert adapter.capabilities().heads["h0"].sensor_to_nozzle_mm == 62
    assert not any("sensor_to_nozzle_mm" in p for p in adapter.preflight_load("h0", 210, 50.0))
    assert any("sensor_to_nozzle_mm" in p for p in adapter.preflight_load("h1", 210, 50.0))


def test_the_configured_length_reaches_the_heads_capabilities(tmp_path, monkeypatch):
    """`[openace_head] sensor_to_nozzle_mm` is read like capture_mm and offered as a capability."""
    from tests.klipper import test_full_extra as full
    marker = "capture_mm: 10\n\n[openace_head h1]"
    assert marker in full.CFG
    monkeypatch.setattr(full, "CFG", full.CFG.replace(marker, "capture_mm: 10\nsensor_to_nozzle_mm: 62\n\n"
                                                              "[openace_head h1]"))
    r = full.Rig(tmp_path)
    try:
        heads = r.obj.printer_actions.capabilities().heads
        assert heads["h0"].sensor_to_nozzle_mm == 62 and heads["h1"].sensor_to_nozzle_mm == 80   # target value
    finally:
        r.close()


def test_the_zr_ultra_ships_80_mm_its_grip_to_nozzle_length(rig_factory):
    """80 mm = WM+ 55 mm default + 25 (openACE DIRECT_PRIME_MM), confirmed by the 2026-12-05 Head 4
    measurement (~78 mm sensor to first plastic). A configured `sensor_to_nozzle_mm` overrides it."""
    from openace.interfaces.printer import PrinterHead, PrinterHeads
    rig = rig_factory()
    adapter = rig["adapter"]
    assert adapter.SENSOR_TO_NOZZLE_MM == adapter.DIRECT_PRIME_MM == 80
    assert adapter.capabilities().heads["h0"].sensor_to_nozzle_mm == 80
    adapter.heads = PrinterHeads([PrinterHead("h0", "extruder", 0, "filament_switch_sensor filament0", 62),
                                  PrinterHead("h1", "extruder1", 1, "filament_switch_sensor filament1")])
    caps = adapter.capabilities().heads
    assert caps["h0"].sensor_to_nozzle_mm == 62 and caps["h1"].sensor_to_nozzle_mm == 80


# ---- review fix: a step-down that does not finish is not a load failure


def assert_done_with_step_down_note(rig, reason_fragment):
    assert not kinds(rig["events"], EventKind.ACTION_FAILED)
    done = kinds(rig["events"], EventKind.ACTION_DONE)[-1].data
    assert done["op"] == "finish_load"
    assert done["step_down"]["done"] is False and reason_fragment in done["step_down"]["reason"]
    return done


def test_a_step_down_that_cannot_cool_still_completes_the_load(rig, monkeypatch):
    macro = staged(rig)
    monkeypatch.setattr(rig["adapter"], "_step_down", lambda head, target: "cooling failed")
    assert rig["adapter"].finish_load("h0", 300.0, "op:fin", push_mm=40.0, step_down_c=190.0,
                                      prime_mm3=15.0).ok
    assert params(macro) == [("40.00", "0"), ("0", "300.0")]                 # no prime
    assert len(rig["printer"].lookup_object("gcode_macro WIPE_NOZZLE").calls) == 1
    assert_done_with_step_down_note(rig, "cooling failed")


def test_a_failed_prime_after_the_step_down_still_completes_the_load(rig):
    macro = staged(rig)

    def run(gcmd):
        if gcmd.get("PURGE") == "15.0":
            raise rig["adapter"].ActionInterrupted("prime refused")
    macro.on_call = run
    assert rig["adapter"].finish_load("h0", 300.0, "op:fin", push_mm=40.0, step_down_c=190.0,
                                      prime_mm3=15.0).ok
    assert len(rig["printer"].lookup_object("gcode_macro WIPE_NOZZLE").calls) == 1
    assert_done_with_step_down_note(rig, "prime refused")


def test_a_stop_during_the_step_down_stops_without_a_load_failure(rig, monkeypatch):
    staged(rig)
    adapter = rig["adapter"]

    def interrupted(head, target):
        adapter.abort_check = lambda: "stop pressed"
        return "stopped while Head 1 cooled to 190"
    monkeypatch.setattr(adapter, "_step_down", interrupted)
    assert adapter.finish_load("h0", 300.0, "op:fin", push_mm=40.0, step_down_c=190.0, prime_mm3=15.0).ok
    assert not rig["printer"].lookup_object("gcode_macro WIPE_NOZZLE").calls   # a stop moves nothing more
    assert_done_with_step_down_note(rig, "stopped")
