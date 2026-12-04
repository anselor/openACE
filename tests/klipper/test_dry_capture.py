"""DRY-02 §1.3: OPENACE_DRY_CAPTURE / OPENACE_DRY_CAPTURE_STOP through the whole extra.

The unit is the emulated ACE 2 on a pty (`ace0`, shown as "ACE A"). What it reports is the sim's
fiction; what is asserted is openACE's: the command's limits and words, the file, and the ends.
"""
import json
import os
import time

import pytest

from tests.klipper.fake_klippy import FakeCommandError
from tests.klipper.test_full_extra import rig, Rig  # noqa: F401


@pytest.fixture
def logs(tmp_path):
    folder = tmp_path / "logs"
    folder.mkdir()
    return folder


def with_log_file(r, monkeypatch, folder):
    monkeypatch.setattr(r.printer, "get_start_args", lambda: {"log_file": str(folder / "klippy.log")},
                        raising=False)


def responses(r):
    return r.printer.lookup_object("gcode").responses


def capture_files(folder):
    return sorted(p for p in os.listdir(str(folder)) if p.startswith("openace-dry-capture-"))


def lines(folder, name):
    with open(os.path.join(str(folder), name)) as handle:
        return [json.loads(line) for line in handle if line.strip()]


def run_for(r, seconds):
    reactor = r.printer.get_reactor()
    end = reactor.monotonic() + seconds
    while reactor.monotonic() < end:
        reactor.advance(0.25)
        time.sleep(0.002)


def no_ids(texts):
    return not any("ace0" in t or "ace1" in t for t in texts)


def test_the_capture_records_to_the_logs_folder_and_stops_in_words(rig, monkeypatch, logs):
    r = rig()
    with_log_file(r, monkeypatch, logs)
    r.run("OPENACE_DRY_CAPTURE UNIT=A MINUTES=5 INTERVAL=10")
    files = capture_files(logs)
    assert len(files) == 1 and files[0].startswith("openace-dry-capture-A-") and files[0].endswith(".jsonl")
    started = [t for t in responses(r) if "recording" in t]
    assert started == ["openACE: recording ACE A's dryer sensors every 10 s for 5 minutes to %s" % files[0]]
    run_for(r, 25)
    r.run("OPENACE_DRY_CAPTURE_STOP UNIT=A")
    records = lines(logs, files[0])
    assert records[0]["kind"] == "start" and records[0]["unit"] == "ACE A"
    samples = [x for x in records if x["kind"] == "sample"]
    assert samples and records[-1] == {"kind": "end", "reason": "stopped", "samples": len(samples)}
    assert "openACE: stopped recording ACE A; %d samples" % len(samples) in responses(r)
    assert no_ids(responses(r)) and "uid" not in json.dumps(records).lower()


def test_defaults_and_limits(rig, monkeypatch, logs):
    r = rig()
    with_log_file(r, monkeypatch, logs)
    for line in ("OPENACE_DRY_CAPTURE UNIT=A MINUTES=0", "OPENACE_DRY_CAPTURE UNIT=A MINUTES=1441",
                 "OPENACE_DRY_CAPTURE UNIT=A INTERVAL=9", "OPENACE_DRY_CAPTURE UNIT=A INTERVAL=601"):
        with pytest.raises(FakeCommandError):
            r.run(line)
    assert capture_files(logs) == []
    r.run("OPENACE_DRY_CAPTURE UNIT=A")
    assert any("every 20 s for 110 minutes" in t for t in responses(r))
    with pytest.raises(FakeCommandError) as second:
        r.run("OPENACE_DRY_CAPTURE UNIT=A")
    assert "ACE A is already recording its sensors" in str(second.value)
    r.run("OPENACE_DRY_CAPTURE_STOP UNIT=A")
    with pytest.raises(FakeCommandError) as none:
        r.run("OPENACE_DRY_CAPTURE_STOP UNIT=A")
    assert "ACE A is not recording" in str(none.value) and no_ids([str(none.value)])


def test_without_a_klipper_log_file_the_start_is_refused_in_words(rig, logs):
    r = rig()
    with pytest.raises(FakeCommandError) as refused:
        r.run("OPENACE_DRY_CAPTURE UNIT=A")
    assert "not writing a log file" in str(refused.value)


def test_a_name_clash_adds_a_number(rig, logs):
    r = rig()
    wall = time.time()
    first, name1 = r.obj._open_dry_capture(str(logs), "B", wall)
    second, name2 = r.obj._open_dry_capture(str(logs), "B", wall)
    third, name3 = r.obj._open_dry_capture(str(logs), "B", wall)
    for handle in (first, second, third):
        handle.close()
    assert name2 == name1[:-len(".jsonl")] + "-2.jsonl" and name3.endswith("-3.jsonl")
    assert name1.startswith("openace-dry-capture-B-%s" % time.strftime("%Y%m%d-", time.localtime(wall)))


def test_the_busy_note_is_added_while_the_unit_is_busy(rig, monkeypatch, logs):
    r = rig()
    with_log_file(r, monkeypatch, logs)
    driver = r.obj.units["ace0"].driver
    monkeypatch.setattr(driver, "has_active_operation", lambda: True)
    r.run("OPENACE_DRY_CAPTURE UNIT=A")
    assert any(t.endswith("ACE A is busy, so samples hold the status reading only until it is idle.")
               for t in responses(r))
    r.run("OPENACE_DRY_CAPTURE_STOP UNIT=A")


def test_a_write_failure_is_reported_once(rig, monkeypatch, logs):
    r = rig()
    with_log_file(r, monkeypatch, logs)

    class Broken:
        @staticmethod
        def dumps(*args, **kwargs):
            raise OSError("No space left on device")
    monkeypatch.setattr(r.module, "json", Broken)
    r.run("OPENACE_DRY_CAPTURE UNIT=A")
    ends = [t for t in responses(r) if "stopped recording" in t]
    assert ends == ["openACE: stopped recording ACE A (write failed); 0 samples"]
    assert not r.obj.units["ace0"].driver.sensor_log_running()
    run_for(r, 5)
    assert [t for t in responses(r) if "stopped recording" in t] == ends
    assert not any("recording ACE A's" in t for t in responses(r))


def test_a_shutdown_ends_the_log_and_closes_the_file_before_the_units_stop(rig, monkeypatch, logs):
    r = rig()
    with_log_file(r, monkeypatch, logs)
    r.run("OPENACE_DRY_CAPTURE UNIT=A MINUTES=5 INTERVAL=10")
    name = capture_files(logs)[0]
    seen = []
    original = r.obj._stop_units

    def stop_units(reason):
        seen.append((dict(r.obj._dry_captures), lines(logs, name)[-1]))
        return original(reason)
    monkeypatch.setattr(r.obj, "_stop_units", stop_units)
    order = []
    abort = r.obj._on_shutdown_abort
    monkeypatch.setattr(r.obj, "_on_shutdown_abort",
                        lambda reason: (order.append(("stops", list(r.obj._dry_captures))), abort(reason))[1])
    r.printer.send_event("klippy:shutdown")
    # The emergency stops are submitted first (the log still runs then), the log ends, then the units stop.
    assert order == [("stops", ["ace0"])]
    assert seen and seen[0][0] == {}
    assert seen[0][1]["kind"] == "end" and seen[0][1]["reason"] == "Klipper stopped"
    records = lines(logs, name)
    assert [x["kind"] for x in records].count("end") == 1
    assert any("stopped recording ACE A (Klipper stopped)" in t for t in responses(r))
