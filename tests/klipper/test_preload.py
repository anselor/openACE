"""PRELOAD-01 at the command: OPENACE_LOAD_DIRECT HEAD= GRIPPED= [ID=] [ORIGIN=preload], the screen's
one-call load of a hand-fed head it already gripped (docs/design/2026-12-06-preload-external-load.md)."""
import pytest

from openace.binding.ui_status import FEATURES
from openace.interfaces.types import EventKind, OpResult
from tests.klipper.fake_klippy import FakeCommandError
from tests.klipper.test_direct_load import DIRECT, boot, hand_tool


def ready(tmp_path, fail=None):
    """The real ZR-Ultra target, with the purge/wipe macros it would run stood in for: `finish_load`
    records its arguments and completes (or fails with `fail`)."""
    printer, obj = boot(tmp_path)
    gcode = printer.lookup_object("gcode")
    hand_tool(gcode)
    gcode.run("OPENACE_SET_FILAMENT HEAD=%s MATERIAL=PLA TEMP=215" % DIRECT)
    actions = obj.printer_actions
    actions.preflight = lambda names=(): []
    actions.preflight_load = lambda head, t, mm3, capture_mm=None: []
    actions.quiet_sensor = lambda head: (True, "")
    actions.restore_sensor = lambda head: (True, "")
    calls = []
    def finish_load(head, purge_mm3, op_id, push_mm=None, step_down_c=None, prime_mm3=None, on_step=None):
        calls.append({"head": head, "purge_mm3": purge_mm3, "push_mm": push_mm})
        if on_step is not None:
            on_step("push")
            on_step("purge")
        if fail:
            actions._emit(EventKind.ACTION_FAILED, op_id, {"op": "finish_load", "head": head, "reason": fail,
                                                           "motion": "stopped"})
            return OpResult(True, op_id)
        actions._emit(EventKind.ACTION_DONE, op_id, {"op": "finish_load", "head": head})
        return OpResult(True, op_id)
    actions.finish_load = finish_load
    return printer, obj, gcode, calls


def operation(obj):
    return obj.progress.content()["operation"]


def test_the_feature_is_published():
    assert "preload" in FEATURES


def test_a_gripped_head_is_loaded_in_one_call_and_reported(tmp_path):
    printer, obj, gcode, calls = ready(tmp_path)
    gcode.run("OPENACE_LOAD_DIRECT HEAD=%s GRIPPED=15 ID=wmp-7 ORIGIN=preload" % DIRECT)
    assert len(calls) == 1 and calls[0]["head"] == DIRECT
    assert calls[0]["push_mm"] == obj.printer_actions.capabilities().heads[DIRECT].sensor_to_nozzle_mm - 15
    load = obj.store.loaded.get(DIRECT)
    assert load.state == "loaded" and load.destination.is_direct
    op = operation(obj)
    assert op["kind"] == "load_direct" and op["origin"] == "preload" and op["id"] == "wmp-7"
    assert op["result"] == "complete" and op["head"] == DIRECT and op["source"] is None
    assert [p["key"] for p in op["phases"]] == ["position", "heat", "purge"]
    assert obj.operation is None
    assert printer.lookup_object("heaters").heater("extruder1").target != 215   # back to standby


def test_origin_is_absent_unless_the_call_says_preload(tmp_path):
    printer, obj, gcode, calls = ready(tmp_path)
    gcode.run("OPENACE_LOAD_DIRECT HEAD=%s GRIPPED=15" % DIRECT)
    op = operation(obj)
    assert "origin" not in op and op["id"].startswith("oa-") and op["result"] == "complete"


@pytest.mark.parametrize("extra, words", [("ORIGIN=screen", "ORIGIN"), ("DONE=1", "cannot be combined"),
                                          ("PRIME=10", "cannot be combined")])
def test_bad_combinations_are_refused_before_anything(tmp_path, extra, words):
    printer, obj, gcode, calls = ready(tmp_path)
    with pytest.raises(FakeCommandError, match=words):
        gcode.run("OPENACE_LOAD_DIRECT HEAD=%s GRIPPED=15 %s" % (DIRECT, extra))
    assert calls == [] and obj.store.loaded.get(DIRECT).state != "loaded"


@pytest.mark.parametrize("state", ["printing", "paused"])
def test_refused_in_a_print_running_or_paused(tmp_path, state):
    printer, obj, gcode, calls = ready(tmp_path)
    obj.job_active = True
    obj.lifecycle._print_state = lambda: state
    words = "while a print is running" if state == "printing" else "print's filament change"
    with pytest.raises(FakeCommandError, match=words):
        gcode.run("OPENACE_LOAD_DIRECT HEAD=%s GRIPPED=15" % DIRECT)
    assert calls == []


def test_a_clear_sensor_is_refused_in_labels_with_nothing_moved(tmp_path):
    printer, obj, gcode, calls = ready(tmp_path)
    printer.lookup_object("filament_switch_sensor filament1").filament_present = False
    obj.printer_actions.read_presence = lambda head: False
    with pytest.raises(FakeCommandError) as err:
        gcode.run("OPENACE_LOAD_DIRECT HEAD=%s GRIPPED=15" % DIRECT)
    said = str(err.value)
    assert "Head 2 reads no filament" in said and "h1" not in said
    assert calls == []
    assert operation(obj)["result"] == "failed"


def test_a_failed_purge_leaves_the_head_in_transit_and_says_so(tmp_path):
    printer, obj, gcode, calls = ready(tmp_path, fail="purge macro refused")
    with pytest.raises(FakeCommandError) as err:
        gcode.run("OPENACE_LOAD_DIRECT HEAD=%s GRIPPED=15" % DIRECT)
    assert "Head 2" in str(err.value) and "h1" not in str(err.value)
    load = obj.store.loaded.get(DIRECT)
    assert load.moving and load.destination.is_direct
    assert operation(obj)["result"] == "failed"
    assert obj.operation is None


def test_a_stop_by_id_during_the_push_is_reported_stopped(tmp_path):
    printer, obj, gcode, calls = ready(tmp_path)
    actions = obj.printer_actions
    def finish_load(head, purge_mm3, op_id, **k):
        calls.append(op_id)
        assert obj.stop_operation("wmp-9")["accepted"]
        actions._emit(EventKind.ACTION_DONE, op_id, {"op": "finish_load", "head": head})
        return OpResult(True, op_id)
    actions.finish_load = finish_load
    with pytest.raises(FakeCommandError):
        gcode.run("OPENACE_LOAD_DIRECT HEAD=%s GRIPPED=15 ID=wmp-9" % DIRECT)
    assert operation(obj)["result"] == "stopped"
    load = obj.store.loaded.get(DIRECT)
    assert load.moving and load.destination.is_direct


# ------------------------------------------------------------------ review of 9324cce


def standby_calls(obj):
    calls = []
    obj.heater.failed_standby = lambda gcmd, head, started: calls.append(("failed", head))
    obj.heater.idle_standby = lambda gcmd, prev, head, started: calls.append(("idle", head))
    return calls


def test_a_unit_fed_head_is_refused_in_labels(tmp_path):
    printer, obj, gcode, calls = ready(tmp_path)
    gcode.run("OPENACE_MAP_TOOL TOOL=0 HEAD=%s UNIT=ace0 SLOT=0" % DIRECT)
    heater = standby_calls(obj)
    with pytest.raises(FakeCommandError) as err:
        gcode.run("OPENACE_LOAD_DIRECT HEAD=%s GRIPPED=15" % DIRECT)
    assert "Head 2 is fed from ACE A; load it from its slot" in str(err.value)
    assert calls == [] and heater == []


@pytest.mark.parametrize("state", ["loaded", "in_transit"])
def test_a_unit_record_is_refused_without_internal_ids(tmp_path, state):
    from openace.model.loaded import Evidence, FilamentIdentity, HeadLoad
    from openace.model.topology import Destination
    printer, obj, gcode, calls = ready(tmp_path)
    d, ident = Destination(DIRECT, "ace0", 0), FilamentIdentity("PLA", "#FFFFFF", 210, 60)
    if state == "loaded":
        obj.store.loaded.set(DIRECT, HeadLoad.loaded(d, ident, Evidence.TOOLHEAD_SENSOR))
    else:
        obj.store.loaded.mark_in_transit(DIRECT, d, ident)
    heater = standby_calls(obj)
    with pytest.raises(FakeCommandError) as err:
        gcode.run("OPENACE_LOAD_DIRECT HEAD=%s GRIPPED=15" % DIRECT)
    said = str(err.value)
    assert "Head 2 holds filament from A1" in said and "unload it first" in said
    assert "h1" not in said and "ace0" not in said and "<-" not in said
    assert calls == [] and heater == []


def test_the_busy_refusal_is_plain(tmp_path):
    printer, obj, gcode, calls = ready(tmp_path)
    obj.operation = "unload h0"
    heater = standby_calls(obj)
    with pytest.raises(FakeCommandError, match="openACE is busy with another operation; try again when it finishes"):
        gcode.run("OPENACE_LOAD_DIRECT HEAD=%s GRIPPED=15" % DIRECT)
    assert heater == []


def test_refusals_say_head_numbers_and_leave_the_heater_alone(tmp_path):
    printer, obj, gcode, calls = ready(tmp_path)
    obj.printer_actions.read_presence = lambda head: False
    heater = standby_calls(obj)
    with pytest.raises(FakeCommandError) as err:
        gcode.run("OPENACE_LOAD_DIRECT HEAD=%s GRIPPED=99" % DIRECT)
    assert "GRIPPED" in str(err.value)
    with pytest.raises(FakeCommandError) as err:
        gcode.run("OPENACE_LOAD_DIRECT HEAD=%s GRIPPED=15" % DIRECT)
    assert "Head 2" in str(err.value) and "h1" not in str(err.value)
    assert heater == [] and calls == []


def test_standby_after_a_failure(tmp_path):
    printer, obj, gcode, calls = ready(tmp_path, fail="purge macro refused")
    heater = standby_calls(obj)
    with pytest.raises(FakeCommandError):
        gcode.run("OPENACE_LOAD_DIRECT HEAD=%s GRIPPED=15" % DIRECT)
    assert heater == [("failed", DIRECT)]


def test_standby_after_a_stop_during_heat(tmp_path):
    printer, obj, gcode, calls = ready(tmp_path)
    heater = standby_calls(obj)
    actions = obj.printer_actions
    original = actions.set_temp
    def set_temp(head, target, op_id):
        assert obj.stop_operation("wmp-11")["accepted"]
        return original(head, target, op_id)
    actions.set_temp = set_temp
    with pytest.raises(FakeCommandError, match="stopped"):
        gcode.run("OPENACE_LOAD_DIRECT HEAD=%s GRIPPED=15 ID=wmp-11" % DIRECT)
    assert operation(obj)["result"] == "stopped"
    assert calls == []                                       # nothing pushed
    assert obj.store.loaded.get(DIRECT).moving is False      # the record is as it was
    assert heater == [("failed", DIRECT)]


def test_standby_after_a_stop_during_the_push(tmp_path):
    printer, obj, gcode, calls = ready(tmp_path)
    heater = standby_calls(obj)
    actions = obj.printer_actions
    def finish_load(head, purge_mm3, op_id, **k):
        assert obj.stop_operation("wmp-12")["accepted"]
        actions._emit(EventKind.ACTION_DONE, op_id, {"op": "finish_load", "head": head})
        return OpResult(True, op_id)
    actions.finish_load = finish_load
    with pytest.raises(FakeCommandError):
        gcode.run("OPENACE_LOAD_DIRECT HEAD=%s GRIPPED=15 ID=wmp-12" % DIRECT)
    assert heater == [("failed", DIRECT)]


def test_standby_and_sensors_restored_when_the_purge_raises(tmp_path):
    printer, obj, gcode, calls = ready(tmp_path)
    heater = standby_calls(obj)
    sensors = []
    actions = obj.printer_actions
    actions.quiet_sensor = lambda head: (sensors.append(("quiet", head)), (True, ""))[1]
    actions.restore_sensor = lambda head: (sensors.append(("restore", head)), (True, ""))[1]
    def finish_load(head, purge_mm3, op_id, **k):
        raise RuntimeError("purge macro exploded")
    actions.finish_load = finish_load
    with pytest.raises(Exception, match="purge macro exploded"):
        gcode.run("OPENACE_LOAD_DIRECT HEAD=%s GRIPPED=15" % DIRECT)
    assert heater == [("failed", DIRECT)]
    assert sensors == [("quiet", DIRECT), ("restore", DIRECT)]
    assert operation(obj)["result"] == "failed" and obj.operation is None


def test_standby_after_success_is_the_idle_policy(tmp_path):
    printer, obj, gcode, calls = ready(tmp_path)
    heater = standby_calls(obj)
    gcode.run("OPENACE_LOAD_DIRECT HEAD=%s GRIPPED=15" % DIRECT)
    assert heater == [("idle", DIRECT)]
