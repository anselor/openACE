"""The capture phase (hw fixes round 2, D6) and what surrounds it: every load number checked before
anything moves (R-preflight), the head-scoped sensor quiet (R-runout), and the park reason.

After the sensor-guided feed stops on the inlet edge the filament is still short of the gear nip, so
the ACE and the extruder alternate whole-millimetre steps -- never both at once -- until `capture_mm`
has been pushed. Each half-step is an existing primitive with its own submission id, and the commanded
relative displacement between the two motors never exceeds `capture_step_mm`.
"""
import dataclasses

import pytest

from openace.coordinator.select import Coordinator
from openace.interfaces.types import EventKind, HeadCapabilities, OpResult
from openace.model.loaded import Evidence, FilamentIdentity, HeadLoad
from openace.protocol import v2 as p2
from tests.klipper.test_runtime_reactor import runtime_rig            # noqa: F401  (pytest fixture)


def timeline_of(rig, monkeypatch):
    """One ordered record of every motion primitive the coordinator issues, across both interfaces:
    ("ace", mm, op_id) for a unit feed, ("stop", op_id) for a unit stop, ("ext", mm, op_id) for an
    extruder half-step. Ordering across the two sims is what the sequential contract is about."""
    unit, printer = rig["unit"], rig["printer"]
    timeline = []
    real_feed, real_stop, real_extrude = unit.feed, unit.stop, printer.extrude

    def feed(slot, mm, timeout, op):
        timeline.append(("ace", mm, op))
        return real_feed(slot, mm, timeout, op)

    def stop(slot, op):
        timeline.append(("stop", op))
        return real_stop(slot, op)

    def extrude(head, mm, op):
        timeline.append(("ext", mm, op))
        return real_extrude(head, mm, op)
    monkeypatch.setattr(unit, "feed", feed)
    monkeypatch.setattr(unit, "stop", stop)
    monkeypatch.setattr(printer, "extrude", extrude)
    return timeline


def capture_part(timeline):
    return [t for t in timeline if ":capture:" in t[-1]]


def with_caps(rig, **changes):
    caps = rig["coord"].printer.capabilities().heads
    caps["h0"] = dataclasses.replace(caps["h0"], **changes)
    return caps["h0"]


# ================================================================== the steps


@pytest.mark.parametrize("capture_mm,step,expected", [
    (23, 5, [5, 5, 5, 5, 3]),
    (10, 5, [5, 5]),
    (3, 5, [3]),
    (25, 5, [5, 5, 5, 5, 5]),
    (7, 10, [7]),
    (1, 1, [1]),
])
def test_capture_steps_are_whole_millimetres_with_the_remainder_last_and_never_zero(capture_mm, step, expected):
    steps = Coordinator.capture_steps(capture_mm, step)
    assert steps == expected
    assert sum(steps) == capture_mm and 0 not in steps and max(steps) <= step


def test_unmeasured_capture_uses_one_bounded_command_and_semantic_completion(rig):
    unit, coord = rig['unit'], rig['coord']
    unit.declare(measures_travel=False)
    destination = rig['default'].get(0)
    coord.operation_manager.ensure('capture-unmeasured', destination.head, 'capture-test')
    before = len(unit.moves)
    result = coord._capture_feed(unit, destination, 'capture-unmeasured', 5)
    assert result.ok and result.reason == '' and len(result.attempts) == 1
    assert unit.moves[before:] == [('feed', 0, 5, 'capture-unmeasured')]


def test_capture_stop_uses_live_stop_confirm_timeout(rig, monkeypatch):
    coord, unit = rig["coord"], rig["unit"]
    coord.config.stop_confirm_s = .41
    original = coord.motion_executor.stop
    seen = []

    def stop(source, slot, token, **kwargs):
        seen.append(kwargs.get("timeout_s"))
        return original(source, slot, token, **kwargs)

    monkeypatch.setattr(coord.motion_executor, "stop", stop)
    destination = rig["default"].get(0)
    coord.operation_manager.ensure("capture-live-timeout", destination.head, "capture-test")
    result = coord._capture_feed(unit, destination, "capture-live-timeout", 5)
    assert result.ok, result.reason
    assert seen and set(seen) == {.41}


def test_capture_alternates_ace_step_confirmed_stop_extruder_step_with_the_remainder_last(rig, monkeypatch):
    """23 mm in 5 mm steps: ACE 5, stop, extruder 5 ... ACE 3, stop, extruder 3. Both motors are
    commanded the SAME integer each step, every half-step carries its own submission id, and the
    total is `capture_mm`."""
    timeline = timeline_of(rig, monkeypatch)
    out = rig["coord"].select_tool(0)
    assert out.ok, out.reason
    steps = capture_part(timeline)
    expected = []
    for i, mm in enumerate([5, 5, 5, 5, 3]):
        expected += [("ace", mm, "select-1:capture:%d:ace" % i),
                     ("stop", "select-1:capture:%d:ace:stop" % i),
                     ("ext", mm, "select-1:capture:%d:ext" % i)]
    assert steps == expected
    ids = [t[-1] for t in steps]
    assert len(set(ids)) == len(ids)
    # The capture comes AFTER the edge stop and BEFORE finish_load; what the unit was commanded agrees.
    assert timeline.index(("stop", "select-1:edge:0:stop")) < timeline.index(steps[0])
    assert [m[2] for m in rig["unit"].moves if ":capture:" in m[3]] == [5, 5, 5, 5, 3]
    assert [e[1] for e in rig["printer"].extrudes] == [5, 5, 5, 5, 3]
    calls = [c[0] for c in rig["printer"].calls]
    assert calls.index("finish_load") > len(calls) - 1 - calls[::-1].index("extrude")


def test_the_encoded_lengths_on_the_emulators_wire_are_the_steps(runtime_rig):
    """Through the real ACE 2 driver, the real codec and the stateful emulated device: the feed to the
    sensor, then 5,5,5,5,3 as the device DECODED them, each under its own submission."""
    r = runtime_rig()
    r["coordinator"].config.adaptive_probe_mode = 'feed'   # this test pins the plain-feed wire lengths
    out = r["coordinator"].select_tool(0)
    assert out.ok, out
    feeds = [(length, mode) for _index, length, mode, _speed in r["device"].moves if mode == p2.FEED_MODE_FEED]
    assert feeds == [(50, p2.FEED_MODE_FEED)] + [(mm, p2.FEED_MODE_FEED) for mm in (5, 5, 5, 5, 3)]
    assert [e[1] for e in r["printer"].extrudes] == [5, 5, 5, 5, 3]
    assert [e[2] for e in r["printer"].extrudes] == ["select-1:capture:%d:ext" % i for i in range(5)]
    assert r["loaded"].get("h0").state == "loaded" and r["loaded"].get("h0").verified
    assert r["coordinator"].operation_manager.reservations.held_by(out.op_id) == []


def test_readiness_is_rechecked_before_the_first_step(rig, monkeypatch):
    """Preflight cannot know the temperature a head will have after park; the heater is re-checked
    right before the first extrusion, and a head that drifted is brought back first."""
    coord, printer, unit = rig["coord"], rig["printer"], rig["unit"]
    temps_at_extrude = []
    real_stop, real_extrude = unit.stop, printer.extrude

    def stop(slot, op):
        r = real_stop(slot, op)
        if op == "select-1:edge:0:stop":                    # the edge stop: the heater drifts right here
            printer._temps["h0"][0] = 150.0
            printer._heat_start.pop("h0", None)
        return r

    def extrude(head, mm, op):
        temps_at_extrude.append(printer.snapshot().temps[head][0])
        return real_extrude(head, mm, op)
    monkeypatch.setattr(unit, "stop", stop)
    monkeypatch.setattr(printer, "extrude", extrude)
    out = coord.select_tool(0)
    assert out.ok, out.reason
    assert len(temps_at_extrude) == 5 and all(abs(t - 210) < coord.config.ready_band_c for t in temps_at_extrude)
    reheats = [c for c in printer.calls if c[0] == "set_temp" and c[2] == "select-1:capture_heat"]
    assert len(reheats) == 1


def test_a_head_that_cannot_reach_temperature_fails_at_capture_before_any_step(rig, monkeypatch):
    coord, printer, unit = rig["coord"], rig["printer"], rig["unit"]
    coord.config.heat_timeout_s = 2.0
    real_stop = unit.stop

    def stop(slot, op):
        r = real_stop(slot, op)
        if op == "select-1:edge:0:stop":
            printer._rate = 0.001                          # the heater all but stops heating
            printer._temps["h0"][0] = 150.0
            printer._heat_start.pop("h0", None)
        return r
    monkeypatch.setattr(unit, "stop", stop)
    out = coord.select_tool(0)
    assert not out.ok and out.stage == "capture" and "before capture step 0" in out.reason
    assert printer.extrudes == [] and not any(c[0] == "finish_load" for c in printer.calls)


# ================================================================== failure on a middle step


def assert_failed_at_capture(rig, out, extrudes_issued):
    printer, loaded = rig["printer"], rig["loaded"]
    assert not out.ok and out.stage == "capture", out
    assert "capture step 2" in out.reason
    assert len(printer.extrudes) == extrudes_issued
    assert not any(c[0] == "finish_load" for c in printer.calls)        # no purge, no wipe
    assert loaded.get("h0").state == "unknown"
    assert printer.sensor_calls[-1] == ("restore", "h0")


def test_ace_rejection_of_a_middle_step_fails_at_capture_with_no_extrusion(rig, monkeypatch):
    coord, unit = rig["coord"], rig["unit"]
    real_feed = unit.feed

    def feed(slot, mm, timeout, op):
        if op == "select-1:capture:2:ace":
            return OpResult(False, op, "unit refused")
        return real_feed(slot, mm, timeout, op)
    monkeypatch.setattr(unit, "feed", feed)
    out = coord.select_tool(0)
    assert_failed_at_capture(rig, out, extrudes_issued=2)
    assert "ACE half" in out.reason and "unit refused" in out.reason
    assert coord.operation_manager.reservations.held_by(out.op_id) == []                  # stop confirmed by abort


def test_ace_fault_on_a_middle_step_fails_at_capture(rig, monkeypatch):
    coord, unit = rig["coord"], rig["unit"]
    real_feed = unit.feed

    def feed(slot, mm, timeout, op):
        if op == "select-1:capture:2:ace":
            unit.set_fault(slot, "stuck_error")
        return real_feed(slot, mm, timeout, op)
    monkeypatch.setattr(unit, "feed", feed)
    out = coord.select_tool(0)
    assert_failed_at_capture(rig, out, extrudes_issued=2)
    assert "stuck_error" in out.reason
    assert unit.snapshot().slots[0].motion == "idle" and coord.operation_manager.reservations.held_by(out.op_id) == []


def test_ace_timeout_on_a_middle_step_fails_at_capture_within_the_step_bound(rig, monkeypatch):
    coord, unit, clock = rig["coord"], rig["unit"], rig["clock"]
    real_feed = unit.feed
    started = {}

    def feed(slot, mm, timeout, op):
        if op == "select-1:capture:2:ace":
            started["at"] = clock.now()
            assert timeout == coord.config.capture_step_timeout_s
            return real_feed(slot, 10 ** 6, timeout, op)              # a step that never finishes in time
        return real_feed(slot, mm, timeout, op)
    monkeypatch.setattr(unit, "feed", feed)
    out = coord.select_tool(0)
    assert_failed_at_capture(rig, out, extrudes_issued=2)
    assert "timeout" in out.reason
    assert clock.now() - started["at"] < coord.config.capture_step_timeout_s + 5.0


def test_disconnect_on_a_middle_step_fails_at_capture_and_keeps_the_reservation(rig, monkeypatch):
    coord, unit, clock = rig["coord"], rig["unit"], rig["clock"]
    real_feed = unit.feed

    def feed(slot, mm, timeout, op):
        r = real_feed(slot, mm, timeout, op)
        if op == "select-1:capture:2:ace":
            clock.schedule(clock.now() + 0.01, unit.disconnect)
        return r
    monkeypatch.setattr(unit, "feed", feed)
    out = coord.select_tool(0)
    assert_failed_at_capture(rig, out, extrudes_issued=2)
    assert coord.stop_pending.get("ace0") is True
    assert "unit:ace0" in coord.operation_manager.reservations.held_by(out.op_id)


def test_extruder_action_failed_on_a_middle_step_keeps_printer_motion_reserved(rig, monkeypatch):
    """The barrier that failed is the only thing that could say the toolhead is idle, so the
    `printer:motion` reservation stays held through `_motion_uncertain` until a barrier returns."""
    coord, printer = rig["coord"], rig["printer"]
    real_extrude = printer.extrude

    def extrude(head, mm, op):
        if op == "select-1:capture:2:ext":
            printer.fail_next("extrude", reason="the motion barrier failed (MCU 'mcu' shutdown)",
                              motion="unknown")
        return real_extrude(head, mm, op)
    monkeypatch.setattr(printer, "extrude", extrude)
    out = coord.select_tool(0)
    assert_failed_at_capture(rig, out, extrudes_issued=3)
    assert "extruder half" in out.reason and "motion barrier failed" in out.reason
    held = coord.operation_manager.reservations.held_by(out.op_id)
    assert "printer:motion" in held and "head:h0" in held
    assert out.op_id in coord.operation_manager.motion_hold_reasons()
    assert coord.stop_pending.get("ace0") is False                       # the ACE itself was confirmed stopped
    report = coord.recover("h0")
    assert not report.ok and any("verify that motion stopped" in q for q in report.waiting)
    assert "printer:motion" in coord.operation_manager.reservations.held_by(out.op_id)


def test_an_extruder_failure_with_a_completed_barrier_releases_the_printer(rig, monkeypatch):
    coord, printer = rig["coord"], rig["printer"]
    real_extrude = printer.extrude

    def extrude(head, mm, op):
        if op == "select-1:capture:2:ext":
            printer.fail_next("extrude", reason="Move exceeds maximum extrusion")
        return real_extrude(head, mm, op)
    monkeypatch.setattr(printer, "extrude", extrude)
    out = coord.select_tool(0)
    assert_failed_at_capture(rig, out, extrudes_issued=3)
    assert "Move exceeds maximum extrusion" in out.reason
    assert coord.operation_manager.reservations.held_by(out.op_id) == []


def test_an_abort_between_half_steps_is_seen_before_the_next_one_is_issued(rig, monkeypatch):
    """The flag is checked before EVERY half-step: an abort that lands after the ACE half's stop was
    confirmed (synchronously, so no wait is left to notice it) stops the extruder half from being
    issued at all."""
    coord, unit, printer = rig["coord"], rig["unit"], rig["printer"]
    real_stop = unit.stop

    def stop(slot, op):
        r = real_stop(slot, op)
        if op == "select-1:capture:1:ace:stop":
            coord.request_abort("operator pressed stop")
        return r
    monkeypatch.setattr(unit, "stop", stop)
    out = coord.select_tool(0)
    assert not out.ok and out.stage == "capture"
    assert "aborted before the extruder half of capture step 1" in out.reason
    assert [e[2] for e in printer.extrudes] == ["select-1:capture:0:ext"]   # step 1's extruder half never issued
    assert not any(m[3] == "select-1:capture:2:ace" for m in unit.moves)
    assert not any(c[0] == "finish_load" for c in printer.calls)
    assert rig["loaded"].get("h0").state == "unknown"
    assert coord.operation_manager.abort_reason() == "" and coord.operation_manager.reservations.held_by(out.op_id) == []
    assert printer.sensor_calls[-1] == ("restore", "h0")


def test_an_abort_landing_before_an_ace_half_step_is_seen_too(rig, monkeypatch):
    coord, unit, printer = rig["coord"], rig["unit"], rig["printer"]
    real_extrude = printer.extrude

    def extrude(head, mm, op):
        r = real_extrude(head, mm, op)
        if op == "select-1:capture:1:ext":
            # Lands while the extruder half is running; `_action`'s post-completion check sees it.
            coord.request_abort("operator pressed stop")
        return r
    monkeypatch.setattr(printer, "extrude", extrude)
    out = coord.select_tool(0)
    assert not out.ok and out.stage == "capture"
    assert not any(m[3] == "select-1:capture:2:ace" for m in unit.moves)
    assert len(printer.extrudes) == 2


# ================================================================== preflight (R-preflight)


def assert_refused_before_selection(rig, out, *fragments):
    assert not out.ok and out.stage == "preflight", out
    for fragment in fragments:
        assert fragment in out.reason, (fragment, out.reason)
    assert not any(c[0] in ("select_head", "park", "set_temp") for c in rig["printer"].calls)
    assert rig["unit"].calls == []
    assert rig["coord"].operation_manager.reservations.held_by(out.op_id) == []


def test_capture_mm_unset_is_refused_at_preflight_naming_the_option(rig):
    with_caps(rig, capture_mm=0)
    out = rig["coord"].select_tool(0)
    assert_refused_before_selection(rig, out, "[openace_head h0] capture_mm", "set capture_mm for head h0 in [openace_head h0]")


@pytest.mark.parametrize("bad", [0, 11, -1, 2.5, True, float("nan")])
def test_a_capture_step_outside_1_to_10_or_not_whole_is_refused_at_preflight(rig, bad):
    with_caps(rig, capture_step_mm=bad)
    out = rig["coord"].select_tool(0)
    assert_refused_before_selection(rig, out, "[openace_head h0] capture_step_mm", "1..10")


def test_a_configured_step_below_the_qualified_step_is_allowed(rig):
    with_caps(rig, capture_step_mm=2)
    out = rig["coord"].select_tool(0)
    assert out.ok, out.reason
    assert [e[1] for e in rig["printer"].extrudes] == [2] * 11 + [1]


def test_an_adapter_without_extrude_refuses_loads_on_a_head_with_capture_mm(rig, monkeypatch):
    monkeypatch.setattr(rig["printer"], "extrude", None)
    out = rig["coord"].select_tool(0)
    assert_refused_before_selection(rig, out, "PrinterSim printer adapter has no extrude", "head h0")


def test_a_purge_volume_that_is_not_a_finite_non_negative_number_is_refused(rig, monkeypatch):
    coord = rig["coord"]
    assert coord.select_tool(0).ok
    coord.config.print_active = lambda: True                             # PURGE-02: the print's table
    coord.expectations.set_print_filaments([{"material": "PLA", "color": "000000"},
                                            {"material": "PLA", "color": "280000"}])
    from openace.model.expectations import FlushTable                  # PURGE-03: the table's entry
    coord.expectations.set_purge_volumes([[0, 1], [1, 0]])
    monkeypatch.setattr(FlushTable, "entry", lambda self, block, a, b: float("nan"))
    rig["printer"].calls.clear(); rig["unit"].calls.clear()
    out = coord.select_tool(1)                                           # same-head swap, table by filament
    assert_refused_before_selection(rig, out, "purge volume nan for head h0")


def test_a_cold_first_load_passes_preflight_and_heats(rig):
    printer = rig["printer"]
    assert printer.snapshot().temps["h0"] == (25.0, 0.0)
    out = rig["coord"].select_tool(0)
    assert out.ok, out.reason
    assert abs(printer.snapshot().temps["h0"][0] - 210) < rig["coord"].config.ready_band_c


def test_a_target_below_min_extrude_temp_is_refused_before_selection(rig):
    rig["identities"]["ace0:0"] = FilamentIdentity("PLA", "#FF0000", 150, 60)
    out = rig["coord"].select_tool(0)
    assert_refused_before_selection(rig, out, "load target 150 C for head h0 is below min_extrude_temp 170 C")


def test_a_load_with_no_temperature_is_refused_before_selection(rig, monkeypatch):
    rig["identities"]["ace0:0"] = FilamentIdentity("PLA", "#FF0000", 0, 60)
    monkeypatch.setattr(rig["printer"], "preflight_load", None)          # the coordinator's own check
    out = rig["coord"].select_tool(0)
    assert_refused_before_selection(rig, out, "no load temperature for head h0", "OPENACE_SET_FILAMENT")


def test_preflight_does_not_apply_capture_rules_to_direct_heads(rig):
    coord = rig["coord"]
    caps = coord.printer.capabilities().heads
    caps["h2"] = HeadCapabilities(True, True, True, 0.4)                 # direct head: nothing to capture
    out = coord.select_tool(4)
    assert out.ok, out.reason


# ================================================================== sensor quiet (R-runout)


def test_the_sensor_is_quieted_after_park_and_restored_after_finish_load(rig):
    coord, printer, unit = rig["coord"], rig["printer"], rig["unit"]
    order = []
    real_park, real_finish = printer.park, printer.finish_load
    real_quiet, real_restore = printer.quiet_sensor, printer.restore_sensor
    real_feed = unit.feed
    printer.park = lambda head, op: (order.append("park"), real_park(head, op))[1]
    printer.finish_load = lambda head, purge, op, **k: (order.append("finish_load"), real_finish(head, purge, op, **k))[1]
    printer.quiet_sensor = lambda head: (order.append("quiet"), real_quiet(head))[1]
    printer.restore_sensor = lambda head: (order.append("restore"), real_restore(head))[1]
    unit.feed = lambda slot, mm, t, op: (order.append("feed"), real_feed(slot, mm, t, op))[1]
    out = coord.select_tool(0)
    assert out.ok, out.reason
    assert order[:3] == ["park", "quiet", "feed"]
    assert order[-2:] == ["finish_load", "restore"]
    assert order.count("quiet") == 1 and order.count("restore") == 1
    assert printer.quieted == {"h0": False}


def test_a_quiet_that_fails_stops_the_operation_before_any_feed_and_still_restores(rig):
    coord, printer, unit = rig["coord"], rig["printer"], rig["unit"]
    printer.fail_next("quiet_sensor", reason="sensor 'filament_switch_sensor filament0' cannot be found")
    out = coord.select_tool(0)
    assert not out.ok and out.stage == "quiet"
    assert "could not quiet the runout sensor of head h0" in out.reason and "cannot be found" in out.reason
    assert any(c[0] == "park" for c in printer.calls)
    assert not any(c[0] == "feed" for c in unit.calls)
    assert printer.sensor_calls == [("quiet", "h0"), ("restore", "h0")]   # a partial setup is restored too
    assert rig["loaded"].get("h0").state == "empty"   # nothing moved filament: the record is kept


@pytest.mark.parametrize("break_it", ["feed", "extrude", "finish_load", "abort", "tip_segment"])
def test_restore_runs_on_every_failure_path(rig, monkeypatch, break_it):
    coord, printer, unit, clock = rig["coord"], rig["printer"], rig["unit"], rig["clock"]
    if break_it == "tip_segment":
        assert coord.select_tool(0).ok
        printer.sensor_calls.clear()
        printer.fail_next("tip_segment")
        out = coord.select_tool(1)                                       # same-head swap: unload first
    else:
        if break_it == "feed":
            unit.filament_reaches_head_at_mm[0] = 5000
        elif break_it == "extrude":
            printer.fail_next("extrude")
        elif break_it == "finish_load":
            printer.fail_next("finish_load")
        elif break_it == "abort":
            clock.schedule(clock.now() + 4.0, lambda: coord.request_abort("stop"))
        out = coord.select_tool(0)
    assert not out.ok
    assert printer.sensor_calls == [("quiet", "h0"), ("restore", "h0")]


def test_restore_runs_when_the_flow_raises(rig, monkeypatch):
    coord, printer = rig["coord"], rig["printer"]

    def boom(head, purge_mm3, op_id, **kwargs):
        raise RuntimeError("printer exploded during finish_load")
    monkeypatch.setattr(printer, "finish_load", boom)
    with pytest.raises(RuntimeError):
        coord.select_tool(0)
    assert printer.sensor_calls == [("quiet", "h0"), ("restore", "h0")]


def test_a_restore_failure_is_appended_to_the_reported_reason_never_raised(rig):
    coord, printer = rig["coord"], rig["printer"]
    printer.restore_result = (False, "sensor filament0 left disabled by shutdown")
    printer.fail_next("finish_load")
    out = coord.select_tool(0)
    assert not out.ok and out.stage == "finish_load"
    assert out.reason.startswith("finish_load failed; runout sensor of head h0 was not restored: sensor filament0")
    assert coord.last_error == out.reason
    # On the success path the note rides on the Outcome's reason (the one place a note can go).
    rig["loaded"].set("h0", HeadLoad.empty(Evidence.TOOLHEAD_SENSOR))
    printer.set_sensor("h0", False)
    out = coord.select_tool(0)
    assert out.ok and "runout sensor of head h0 was not restored" in out.reason


def test_a_printer_without_quiet_or_restore_is_not_asked(rig, monkeypatch):
    coord, printer = rig["coord"], rig["printer"]
    monkeypatch.setattr(printer, "quiet_sensor", None)
    monkeypatch.setattr(printer, "restore_sensor", None)
    out = coord.select_tool(0)
    assert out.ok, out.reason
    assert printer.sensor_calls == []


# ================================================================== park reason (D5)


def test_a_park_failure_carries_the_adapters_evidence(rig):
    coord, printer = rig["coord"], rig["printer"]
    evidence = "head h0 is no longer mounted after park: dock switch 'filament_switch_sensor docked0' reads True: tool is in its dock"
    printer.fail_next("park", reason=evidence)
    out = coord.select_tool(0)
    assert not out.ok and out.stage == "park"
    assert out.reason == "park did not complete: " + evidence
    assert printer.sensor_calls == []                                    # quiet comes after a park that succeeded
    assert rig["unit"].calls == []


def test_a_park_failure_without_a_reason_keeps_the_plain_message(rig):
    printer = rig["printer"]
    printer.fail_next("park")
    out = rig["coord"].select_tool(0)
    assert not out.ok and out.stage == "park" and out.reason == "park did not complete"


def test_capture_events_are_correlated_by_their_own_submission_ids(rig):
    """Nothing in the capture is matched by pattern: each half-step's id is registered at
    submission and the ACTION_DONE it produces names the same id (R46)."""
    printer, coord = rig["printer"], rig["coord"]
    seen = []
    printer.subscribe(lambda e: seen.append(e) if e.kind == EventKind.ACTION_DONE and e.data.get("op") == "extrude" else None)
    assert coord.select_tool(0).ok
    assert [e.op_id for e in seen] == ["select-1:capture:%d:ext" % i for i in range(5)]
    assert [e.data["mm"] for e in seen] == [5, 5, 5, 5, 3]


def test_unload_heat_wait_has_heat_budget_and_next_load_restores_target(rig, monkeypatch):
    c, printer, clock = rig["coord"], rig["printer"], rig["clock"]
    assert c.select_tool(0).ok
    original = printer.heat_and_settle
    def slow_heat(head, target, op, **kwargs):
        # A synchronous heater wait yields to the reactor beyond the old action-only deadline.
        clock.advance(c.config.action_timeout_s + 1)
        return original(head, target, op, **kwargs)
    monkeypatch.setattr(printer, "heat_and_settle", slow_heat)
    out = c.select_tool(1)
    assert out.ok, out.reason
    assert printer.snapshot().temps["h0"][1] == 210.


@pytest.mark.parametrize('observations,success,requests', [([3],True,[5]),([0,0],False,[5,5])])
def test_capture_measured_target_finishes_before_extruder_or_stops(rig,monkeypatch,observations,success,requests):
    from tests.coordinator.rig_helpers import observed_unit
    from openace.model.topology import Destination
    c,u,p=rig['coord'],rig['unit'],rig['printer']
    observed_unit(u,rig['clock'])
    u.observed_feed=[dict(decoder_mm=n,motor_length_mm=m,motor_steps=int(m*12.34855))
                     for n,m in zip(observations,requests)]
    caps=with_caps(rig,capture_mm=5,capture_step_mm=5)
    p._temps['h0'] = [210., 210.]
    c.operation_manager.ensure('capture-progress','h0')
    c.operation_manager.track_slot('capture-progress','ace0',0)
    timeline=timeline_of(rig,monkeypatch)
    result=c._capture(u,Destination('h0','ace0',0),caps,210,'capture-progress')
    assert (result is None)==success
    assert [e[1] for e in timeline if e[0]=='ace']==requests
    extrudes=[i for i,e in enumerate(timeline) if e[0]=='ext']
    if success:
        assert len(extrudes)==1 and extrudes[0]>max(i for i,e in enumerate(timeline) if e[0]=='stop')
    else:
        assert not extrudes and 'consecutive no-progress' in result.reason
