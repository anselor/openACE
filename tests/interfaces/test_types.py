from openace.interfaces.types import (Event, EventKind, OpResult, SlotSnapshot, UnitSnapshot,
                                      UnitCapabilities, PrinterSnapshot, HeadCapabilities, PrinterCapabilities)


def test_snapshots_and_events_are_plain_data():
    snap = UnitSnapshot("ace0", session=1, seq=10, connected=True,
                        slots=[SlotSnapshot(i, False, False, "idle", None) for i in range(4)], fault=None)
    assert snap.slots[3].index == 3 and snap.connected
    ev = Event(EventKind.SLOT_INSERTED, "ace0", 1, 11, None, {"slot": 2})
    assert ev.kind == "slot_inserted" and ev.data["slot"] == 2
    caps = UnitCapabilities(feed_assist=True, rfid=True, dryer=True, max_feed_mm=3000, max_feed_s=120.0,
                            concurrent_slots=False, stop_survives_disconnect=False, assist_device_bounded=True)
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
