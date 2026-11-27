from openace.interfaces.types import (Event, EventKind, OpResult, SlotSnapshot, UnitSnapshot,
                                      UnitCapabilities, PrinterSnapshot, HeadCapabilities, PrinterCapabilities)


def test_snapshots_and_events_are_plain_data():
    snap = UnitSnapshot("ace0", session=1, seq=10, connected=True,
                        slots=[SlotSnapshot(i, False, False, "idle", None) for i in range(4)], fault=None)
    assert snap.slots[3].index == 3 and snap.connected
    ev = Event(EventKind.SLOT_INSERTED, "ace0", 1, 11, None, {"slot": 2})
    assert ev.kind == "slot_inserted" and ev.data["slot"] == 2
    caps = UnitCapabilities(rfid=True, dryer=True, max_feed_mm=3000, max_feed_s=120.0,
                            concurrent_slots=False, stop_survives_disconnect=False)
    assert caps.slots == 4
    assert SlotSnapshot(0, True, True, "feeding", None).moving and not SlotSnapshot(0, True, True, "idle", None).moving
    pc = PrinterCapabilities({"h0": HeadCapabilities(True, True, True, 0.4)})
    assert pc.heads["h0"].nozzle == 0.4
    assert OpResult(True, "op1").ok
    ps = PrinterSnapshot(1, 2, "h0", {"h0": True}, {"h0": (25.0, 0.0)}, {"h0": None})
    assert ps.sensors["h0"] is None   # unknown sensor is explicit


def test_protocols_are_importable():
    from openace.interfaces.filament_unit import FilamentUnit
    from openace.interfaces.printer import Printer
    assert FilamentUnit is not None and Printer is not None


def test_unit_contract_defaults_declare_nothing_optional():
    """A unit that declares nothing gets the conservative contract: no observed travel, no assist, no
    speed override, no error recovery, no native park (docs/design/2026-09-28-unit-contract.md)."""
    from openace.interfaces.types import ASSIST_NONE, POSITION_UNKNOWN
    caps = UnitCapabilities(rfid=False, dryer=False, max_feed_mm=100, max_feed_s=10.0,
                            concurrent_slots=False, stop_survives_disconnect=False)
    assert not caps.measures_travel and caps.assist.kind == ASSIST_NONE and caps.speeds is None
    assert not caps.recovers_errors and not caps.park.native_unload and not caps.park.reports_parked
    assert caps.max_feed_chunk_mm is None and not caps.experimental
    assert SlotSnapshot(0, True, False, "idle", None).position == POSITION_UNKNOWN
    assert UnitSnapshot("u", 1, 1, True, [], None).device is None


def test_observation_is_measured_only_with_a_trusted_travel():
    from openace.interfaces.types import Observation, OBS_MEASURED, OBS_REJECTED, OBS_UNMEASURED
    assert Observation("u", 1, 0, "op", OBS_MEASURED, travel_mm=-12.5).measured
    assert not Observation("u", 1, 0, "op", OBS_MEASURED).measured            # no value, not measured
    assert not Observation("u", 1, 0, "op", OBS_UNMEASURED).measured
    assert not Observation("u", 1, 0, "op", OBS_REJECTED, travel_mm=5.0, reason="torn").measured


def test_stop_status_defaults_to_unknown_on_both_axes():
    from openace.interfaces.types import StopStatus, STOP_CONFIRMATION_UNKNOWN, STOP_DELIVERY_UNKNOWN
    status = StopStatus("u", 1, 2, "op")
    assert status.delivery == STOP_DELIVERY_UNKNOWN and status.confirmation == STOP_CONFIRMATION_UNKNOWN


def test_unit_protocols_are_importable():
    from openace.interfaces.filament_unit import ManagedUnit, UnitDriver
    assert ManagedUnit is not None and UnitDriver is not None
