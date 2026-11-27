"""OPENACE_FEED_INFO: a read-only diagnostic that reports the ACE's per-slot feed counters."""
from tests.klipper.test_full_extra import Rig, rig                     # noqa: F401  (pytest fixture)


def test_the_driver_reads_the_devices_feed_counters_without_motion(rig):
    r = rig()
    r.setup_map()
    driver = r.obj.units["ace0"].driver
    moves_before = list(r.device.moves)
    got = {}
    driver.read_feed_counters(lambda rows, error: got.update(rows=rows, error=error))
    assert r.wait(lambda: "rows" in got)
    assert got["error"] == "" and isinstance(got["rows"], list) and len(got["rows"]) == 4
    assert all(key in got["rows"][0] for key in ("steps", "length", "decoder")), got["rows"][0]
    assert list(r.device.moves) == moves_before           # observation only


def test_the_command_reports_every_slots_counters(rig, monkeypatch):
    r = rig()
    driver = r.obj.units["ace0"].driver
    rows = [{"steps": 10 * i, "length": i, "decoder": i} for i in range(4)]
    monkeypatch.setattr(driver, "read_feed_counters", lambda on_done: on_done(rows, ""))
    gcode = r.printer.lookup_object("gcode")
    gcode.responses.clear()
    r.run("OPENACE_FEED_INFO UNIT=ace0")
    line = next(line for line in gcode.responses if "FEED_INFO" in line)
    assert "slot 0 steps=0 length=0 decoder=0" in line and "slot 3 steps=30 length=3 decoder=3" in line


def test_feed_info_on_an_unknown_unit_says_so(rig):
    r = rig()
    gcode = r.printer.lookup_object("gcode")
    gcode.responses.clear()
    r.run("OPENACE_FEED_INFO UNIT=nope")
    assert any("not connected" in line for line in gcode.responses)
