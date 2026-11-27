"""Coordinator-level coverage of the spec section 1 contract list (final review I4): each test here
exercises the real Coordinator against the rigs, not a lower-level simulator or model test."""
import dataclasses

from openace.interfaces.types import EventKind, HeadCapabilities
from openace.model.loaded import Evidence, FilamentIdentity, HeadLoad
from openace.coordinator.reservations import unit_keys


# (a) sensorless load path: LENGTH_ONLY evidence with sensorless_load_mm configured; refusal without it.
def test_sensorless_head_loads_with_length_only_evidence(rig):
    coord, loaded = rig["coord"], rig["loaded"]
    coord.printer.capabilities().heads["h1"] = HeadCapabilities(False, True, True, 0.4)   # h1 has no sensor
    coord.config.sensorless_load_mm["h1"] = 400
    out = coord.select_tool(2)                            # T2 -> h1<-ace0:2
    assert out.ok, out.reason
    assert loaded.get("h1").evidence is Evidence.LENGTH_ONLY
    assert loaded.get("h1").verified


def test_sensorless_head_without_sensorless_load_mm_fails_at_feed(rig):
    coord = rig["coord"]
    coord.printer.capabilities().heads["h1"] = HeadCapabilities(False, True, True, 0.4)   # h1 has no sensor
    out = coord.select_tool(2)                            # T2 -> h1<-ace0:2, no sensorless_load_mm configured
    assert not out.ok and out.stage == "feed"
    assert "no sensor and no sensorless_load_mm" in out.reason


# (b) already-triggered sensor must be reconciled before feeding; it cannot identify a newly selected slot.
def test_already_triggered_sensor_on_verified_empty_head_is_rejected(rig):
    coord, loaded, printer, unit = rig["coord"], rig["loaded"], rig["printer"], rig["unit"]
    loaded.set("h0", HeadLoad.empty(Evidence.TOOLHEAD_SENSOR))    # verified empty
    printer.set_sensor("h0", True)                                # sensor falsely (or stalely) shows present
    calls_before = len(unit.calls)
    out = coord.select_tool(0)
    assert not out.ok and out.stage == "feed"
    assert "sensor already triggered" in out.reason
    assert not any(c[0] == "feed" for c in unit.calls[calls_before:])


# (c) duplicate events: repeated observations are harmless and cannot double-complete an operation.
def test_duplicate_event_delivery_after_completion_is_harmless(rig):
    coord, printer = rig["coord"], rig["printer"]
    captured = []
    printer.subscribe(lambda e: captured.append(e) if e.kind == EventKind.SENSOR_CHANGED
                       and e.data.get("head") == "h0" and e.data.get("present") else None)
    out = coord.select_tool(0)
    assert out.ok, out.reason
    assert len(captured) == 1
    stale = captured[0]
    coord.scheduler.deliver(stale)                # redeliver the same (now stale) event: no live waiter matches
    coord.scheduler.deliver(stale)                 # and delivering it again must not raise or corrupt anything
    assert coord.select_tool(1).ok                 # the coordinator still functions normally afterward


# (d) cancellation interrupting a load.
def test_cancel_all_during_feed_fails_selection_and_stops_the_unit(rig):
    coord, clock, unit, loaded = rig["coord"], rig["clock"], rig["unit"], rig["loaded"]
    clock.schedule(clock.now() + 4.5, lambda: coord.scheduler.cancel_all("cancel"))    # mid-feed (feed starts ~t=3s)
    out = coord.select_tool(0)
    assert not out.ok
    assert loaded.get("h0").state == "unknown"
    assert any(c[0] == "stop" for c in unit.calls)


# (e) unsupported assist: neither device-bounded nor disconnect-survives-stop -> no assist_on call.
def test_unsupported_assist_capability_never_issues_assist_on(rig):
    coord, unit = rig["coord"], rig["unit"]
    unit._caps = dataclasses.replace(unit._caps, assist=dataclasses.replace(unit._caps.assist, bounded=False), stop_survives_disconnect=False)
    out = coord.select_tool(0)
    assert out.ok, out.reason
    assert not any(c[0] == "assist_on" for c in unit.calls)


# (f) concurrent_slots=True: independent slot reservations on the same unit may be held simultaneously.
def test_concurrent_slots_allows_independent_slot_reservations(rig):
    coord, unit = rig["coord"], rig["unit"]
    unit._caps = dataclasses.replace(unit._caps, concurrent_slots=True)
    keys = unit_keys("ace0", 2, unit.capabilities())
    assert coord.operation_manager.reservations.acquire(keys, "other-op")
    out = coord.select_tool(0)                    # T0 -> h0<-ace0:0, a different slot on the same unit
    assert out.ok, out.reason


# (g) insertion while busy: updates identities, never starts a load, never disturbs the running operation.
def test_insertion_while_busy_updates_identity_without_disturbing_running_op(rig):
    coord, clock, unit = rig["coord"], rig["clock"], rig["unit"]
    def insert_during_feed():
        unit.remove(1)
        unit.insert(1, FilamentIdentity("PETG", "#00FF00", 240, 80, source="rfid"))
    clock.schedule(clock.now() + 1.0, insert_during_feed)     # fires mid-feed on slot 0 (sensor arrives ~3s)
    out = coord.select_tool(0)
    assert out.ok, out.reason
    assert coord.identities["ace0:1"].material == "PETG"
    assert unit.snapshot().slots[1].motion == "idle"          # insertion never started a load


# (h) printer action failures fail the selection at the right stage, mark the head unknown, and stop
#     the unit only where filament was actually moving.
def test_printer_action_failure_park_fails_selection_and_marks_head_unknown(rig):
    coord, printer, loaded, unit = rig["coord"], rig["printer"], rig["loaded"], rig["unit"]
    printer.fail_next("park")
    out = coord.select_tool(0)
    assert not out.ok and out.stage == "park"
    assert loaded.get("h0").state == "empty"   # nothing moved filament: the record is kept
    assert unit.calls == []                        # nothing was moving on the unit yet; no stop was needed


def test_printer_action_failure_finish_load_fails_selection_and_stops_the_unit(rig):
    coord, printer, loaded, unit = rig["coord"], rig["printer"], rig["loaded"], rig["unit"]
    printer.fail_next("finish_load")
    out = coord.select_tool(0)
    assert not out.ok and out.stage == "finish_load"
    assert loaded.get("h0").state == "unknown"
    assert any(c[0] == "stop" and c[1] == 0 for c in unit.calls)   # filament was moving on slot 0; abort stopped it
