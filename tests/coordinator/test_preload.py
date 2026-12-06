"""PRELOAD-01: a hand-fed head whose filament the screen already gripped is loaded in one call --
position, heat, push from the grip, purge at the purge position, wipe, record (design
docs/design/2026-12-06-preload-external-load.md)."""
import dataclasses

import pytest

from openace.domain.purge_rule import purge_rule
from openace.interfaces.types import OpResult
from openace.model.loaded import Evidence, FilamentIdentity, HeadLoad
from openace.model.topology import Destination

HEAD = "h2"            # the rig's hand-fed head: ABS #101010 at 250, sensor reads filament


def measured(rig, mm=80, head=HEAD):
    caps = rig["printer"].capabilities().heads
    caps[head] = dataclasses.replace(caps[head], sensor_to_nozzle_mm=mm)


def names(printer):
    return [call[0] for call in printer.calls]


def test_happy_path_positions_heats_pushes_from_the_grip_purges_and_records(rig):
    c, p = rig["coord"], rig["printer"]
    measured(rig)
    rig["loaded"].set(HEAD, HeadLoad.empty(Evidence.TOOLHEAD_SENSOR))
    steps = []
    c.config.progress = lambda event, value: steps.append((event, value))
    result = c.load_gripped(HEAD, 15, 0)
    assert result.ok, result.reason
    assert names(p) == ["select_head", "park", "set_temp", "finish_load"]
    assert p.extrudes == []                                  # never the PRIME= stepping
    assert p.last_finish["push_mm"] == 65                    # 80 - GRIPPED, not 80 - capture_mm
    expected = purge_rule(None, {"material": "ABS", "color": "101010"})["purge_mm3"]
    assert p.last_finish["purge_mm3"] == max(expected, c.config.purge_minimum_mm3)
    assert p.last_finish["temp"] == 250
    load = c.loaded.get(HEAD)
    assert load.state == "loaded" and load.destination == Destination(HEAD)
    assert load.evidence == Evidence.TOOLHEAD_SENSOR
    assert c.loaded.last_through(HEAD)["material"] == "ABS"
    assert p.sensor_calls == [("quiet", HEAD), ("restore", HEAD)]
    assert ("plan", ["position", "heat", "purge"]) in steps
    phases = [v for e, v in steps if e == "phase"]
    assert phases == ["position", "heat", "purge"]
    assert not c.operation_manager.statuses() and p.operation_s is None


def test_a_mounted_head_is_not_picked_up_again(rig):
    c, p = rig["coord"], rig["printer"]
    measured(rig)
    assert c.prepare_direct(HEAD, 250).ok
    p.calls.clear()
    assert c.load_gripped(HEAD, 15, 0).ok
    assert "select_head" not in names(p)
    assert names(p)[0] == "park" and names(p)[-1] == "finish_load"


def test_temp_override_is_the_new_temperature(rig):
    c, p = rig["coord"], rig["printer"]
    measured(rig)
    assert c.load_gripped(HEAD, 15, 230).ok
    assert p.last_finish["temp"] == 230


def test_unmeasured_head_pushes_the_macro_load_length(rig):
    c, p = rig["coord"], rig["printer"]
    assert c.load_gripped(HEAD, 15, 0).ok
    assert p.last_finish["push_mm"] is None


def test_a_hotter_last_filament_heats_high_and_steps_down(rig):
    c, p = rig["coord"], rig["printer"]
    measured(rig)
    rig["loaded"].commit_load(HEAD, HeadLoad.loaded(Destination(HEAD), FilamentIdentity("PC", "#FFFFFF", 280, 100),
                                                    Evidence.TOOLHEAD_SENSOR))
    rig["loaded"].set(HEAD, HeadLoad.empty(Evidence.TOOLHEAD_SENSOR))
    assert c.load_gripped(HEAD, 15, 0).ok
    assert p.last_finish["temp"] == 280
    assert p.last_finish["step_down_c"] == 250
    assert p.last_finish["prime_mm3"] == c.config.purge_minimum_mm3


# ------------------------------------------------------------------ refusals: nothing moves


def refused(rig, gripped=15, temp=0):
    c, p = rig["coord"], rig["printer"]
    before = c.loaded.get(HEAD)
    result = c.load_gripped(HEAD, gripped, temp)
    assert not result.ok
    assert p.calls == [] and p.sensor_calls == []
    assert c.loaded.get(HEAD) == before
    assert not c.operation_manager.statuses()
    return result.reason


def test_refused_when_the_sensor_reads_clear(rig):
    measured(rig)
    rig["printer"].set_sensor(HEAD, False)
    why = refused(rig)
    assert "reads no filament" in why and "may not be reporting" in why


def test_refused_when_the_sensor_cannot_be_read(rig):
    measured(rig)
    rig["printer"].read_presence = lambda head: None
    assert "cannot be read" in refused(rig)


@pytest.mark.parametrize("gripped", [-1, float("nan"), float("inf"), 80, 79.5])
def test_refused_for_a_grip_outside_the_push(rig, gripped):
    measured(rig)
    assert "GRIPPED" in refused(rig, gripped=gripped)


def test_a_grip_one_mm_short_of_the_nozzle_is_accepted(rig):
    measured(rig)
    assert rig["coord"].load_gripped(HEAD, 79, 0).ok
    assert rig["printer"].last_finish["push_mm"] == 1


@pytest.mark.parametrize("state", ["loaded", "in_transit", "uncertain"])
def test_refused_on_any_record_that_names_a_unit_slot(rig, state):
    measured(rig)
    d = Destination(HEAD, "ace0", 0)
    ident = FilamentIdentity("PLA", "#FFFFFF", 210, 60)
    if state == "loaded":
        rig["loaded"].set(HEAD, HeadLoad.loaded(d, ident, Evidence.TOOLHEAD_SENSOR))
    elif state == "in_transit":
        rig["loaded"].mark_in_transit(HEAD, d, ident)
    else:
        rig["loaded"].mark_uncertain(HEAD, d, moved=False, identity=ident)
    assert "unload it first" in refused(rig)


def test_refused_without_a_temperature(rig):
    measured(rig)
    rig["identities"][HEAD] = FilamentIdentity("ABS", "#101010", 0, 100)
    assert "no filament temperature" in refused(rig)


def test_refused_when_push_and_purge_do_not_fit_the_target(rig):
    measured(rig)
    rig["printer"].preflight_load = lambda head, t, mm3, capture_mm=None: (
        ["capture %r" % capture_mm] if capture_mm != 0 else ["too far"])
    assert "too far" in refused(rig)


def test_no_ace_capture_settings_are_required(rig):
    measured(rig)
    caps = rig["printer"].capabilities().heads
    caps[HEAD] = dataclasses.replace(caps[HEAD], capture_mm=0)
    rig["printer"].extrude = None
    assert rig["coord"].load_gripped(HEAD, 15, 0).ok


@pytest.mark.parametrize("state", ["in_transit", "uncertain", "loaded"])
def test_a_hand_fed_record_in_any_state_is_retried(rig, state):
    measured(rig)
    ident = rig["identities"][HEAD]
    if state == "in_transit":
        rig["loaded"].mark_in_transit(HEAD, Destination(HEAD), ident)
    elif state == "uncertain":
        rig["loaded"].mark_uncertain(HEAD, Destination(HEAD), moved=True, identity=ident)
    else:
        rig["loaded"].set(HEAD, HeadLoad.loaded(Destination(HEAD), ident, Evidence.TOOLHEAD_SENSOR))
    assert rig["coord"].load_gripped(HEAD, 15, 0).ok
    assert rig["loaded"].get(HEAD).state == "loaded"


# ------------------------------------------------------------------ failures and stops


def test_a_quiet_failure_leaves_the_record_untouched_and_pushes_nothing(rig):
    c, p = rig["coord"], rig["printer"]
    measured(rig)
    rig["loaded"].set(HEAD, HeadLoad.empty(Evidence.TOOLHEAD_SENSOR))
    p.fail_next("quiet_sensor", reason="sensor gone")
    result = c.load_gripped(HEAD, 15, 0)
    assert not result.ok
    assert "finish_load" not in names(p)
    assert c.loaded.get(HEAD).state == "empty"


def test_a_refused_in_transit_save_pushes_nothing(rig):
    c, p = rig["coord"], rig["printer"]
    measured(rig)
    rig["loaded"].mark_in_transit = lambda *a, **k: False
    result = c.load_gripped(HEAD, 15, 0)
    assert not result.ok and "could not be saved" in result.reason
    assert "finish_load" not in names(p)
    assert p.quieted.get(HEAD) is False                      # quieted, then restored on the way out


def test_filament_lost_before_the_push_pushes_nothing(rig):
    c, p = rig["coord"], rig["printer"]
    measured(rig)
    rig["loaded"].set(HEAD, HeadLoad.empty(Evidence.TOOLHEAD_SENSOR))
    original = p.set_temp
    def set_temp(head, target, op):
        p.set_sensor(HEAD, False)                            # slipped out while heating
        return original(head, target, op)
    p.set_temp = set_temp
    result = c.load_gripped(HEAD, 15, 0)
    assert not result.ok and "nothing was pushed" in result.reason
    assert "finish_load" not in names(p)
    assert c.loaded.get(HEAD).state == "empty"


def test_a_failed_push_leaves_the_head_in_transit(rig):
    c, p = rig["coord"], rig["printer"]
    measured(rig)
    rig["loaded"].set(HEAD, HeadLoad.empty(Evidence.TOOLHEAD_SENSOR))
    p.fail_next("finish_load", reason="purge macro refused")
    result = c.load_gripped(HEAD, 15, 0)
    assert not result.ok
    load = c.loaded.get(HEAD)
    assert load.moving and load.destination == Destination(HEAD)
    assert p.quieted.get(HEAD) is False


def test_a_sensor_flicker_during_the_purge_is_not_committed(rig):
    c, p = rig["coord"], rig["printer"]
    measured(rig)
    original = p.finish_load
    def flicker(head, *a, **k):
        p.set_sensor(HEAD, False)
        p.set_sensor(HEAD, True)
        return original(head, *a, **k)
    p.finish_load = flicker
    result = c.load_gripped(HEAD, 15, 0)
    assert not result.ok and "read clear" in result.reason
    load = c.loaded.get(HEAD)
    assert load.moving and load.destination == Destination(HEAD)


def test_an_abort_during_heat_leaves_the_record_unchanged(rig):
    c, p = rig["coord"], rig["printer"]
    measured(rig)
    rig["loaded"].set(HEAD, HeadLoad.empty(Evidence.TOOLHEAD_SENSOR))
    original = p.set_temp
    def set_temp(head, target, op):
        c.abort(op.split(":", 1)[0], "stopped by the operator", head)
        return original(head, target, op)
    p.set_temp = set_temp
    result = c.load_gripped(HEAD, 15, 0)
    assert not result.ok
    assert "finish_load" not in names(p)
    assert c.loaded.get(HEAD).state == "empty"


def test_an_abort_during_the_push_leaves_the_head_in_transit(rig):
    c, p = rig["coord"], rig["printer"]
    measured(rig)
    rig["loaded"].set(HEAD, HeadLoad.empty(Evidence.TOOLHEAD_SENSOR))
    def interrupted(head, purge_mm3, sub, **k):
        c.abort(sub.split(":", 1)[0], "stopped by the operator", head)
        return OpResult(True, sub)
    p.finish_load = interrupted
    result = c.load_gripped(HEAD, 15, 0)
    assert not result.ok
    load = c.loaded.get(HEAD)
    assert load.moving and load.destination == Destination(HEAD)
    assert not any(row.state == "active" for row in c.operation_manager.statuses())
    assert p.operation_s is None


def test_a_step_down_that_did_not_finish_still_loads(rig):
    c, p = rig["coord"], rig["printer"]
    measured(rig)
    p.finish_load_step_down = {"done": False, "target": 250, "reason": "timeout"}
    assert c.load_gripped(HEAD, 15, 0).ok
    assert c.loaded.get(HEAD).state == "loaded"


def test_a_unit_fed_head_is_refused(rig):
    measured(rig, head="h1")
    rig["printer"].set_sensor("h1", True)
    c, p = rig["coord"], rig["printer"]
    result = c.load_gripped("h1", 15, 210)
    assert not result.ok and "is fed from ace0; load it from its slot" in result.reason
    assert p.calls == []


def test_unreadable_sensor_texts_say_try_again_not_resume(rig):
    c, p = rig["coord"], rig["printer"]
    measured(rig)
    reads = iter([True])
    p.read_presence = lambda head: next(reads, None)            # readable at the check, then not
    result = c.load_gripped(HEAD, 15, 0)
    assert not result.ok and "cannot be read; check it, then try again" in result.reason
    assert "Resume" not in result.reason


def test_unreadable_at_the_commit_says_try_again(rig):
    c, p = rig["coord"], rig["printer"]
    measured(rig)
    original = p.finish_load
    def gone(head, *a, **k):
        p.read_presence = lambda h: None
        return original(head, *a, **k)
    p.finish_load = gone
    result = c.load_gripped(HEAD, 15, 0)
    assert not result.ok and "cannot be read; check it, then try again" in result.reason
    assert "Resume" not in result.reason


def test_an_exception_in_the_purge_restores_the_sensors(rig):
    c, p = rig["coord"], rig["printer"]
    measured(rig)
    def broken(head, *a, **k):
        raise RuntimeError("purge macro exploded")
    p.finish_load = broken
    with pytest.raises(RuntimeError):
        c.load_gripped(HEAD, 15, 0)
    assert p.sensor_calls == [("quiet", HEAD), ("restore", HEAD)]
    assert not any(row.state == "active" for row in c.operation_manager.statuses())


def test_the_coordinator_says_whether_the_operation_opened(rig):
    c, p = rig["coord"], rig["printer"]
    measured(rig)
    p.set_sensor(HEAD, False)
    assert not c.load_gripped(HEAD, 15, 0).ok and c.preload_opened is False
    p.set_sensor(HEAD, True)
    assert c.load_gripped(HEAD, 15, 0).ok and c.preload_opened is True
