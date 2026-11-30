"""Unit letters and slot labels through the Klipper layer: commands, answers and published objects."""
import json

import pytest

from openace.model.topology import Destination
from tests.klipper.fake_klippy import FakeCommandError
from tests.klipper.test_zero_unit_runtime import manual_printer  # noqa: F401


def said(r):
    return [line for line in r.gcode.responses if isinstance(line, str)]


def has(r, start):
    """An answer that begins with `start` (a unit that is not plugged in adds why it is unavailable)."""
    return any(line.startswith(start) for line in said(r))


def test_registration_answers_with_the_letter_and_letters_survive_restart_and_removal(manual_printer, tmp_path):
    state = tmp_path / "labels.cfg"
    r = manual_printer(state_path=state)
    r.run("OPENACE_UNIT_ADD UNIT=ace0 USB_SERIAL=ABSENT_0")
    r.run("OPENACE_UNIT_ADD UNIT=ace1 USB_SERIAL=ABSENT_1")
    assert has(r, "openace: ACE A registered (ace0)") and has(r, "openace: ACE B registered (ace1)")
    assert r.obj.store.unit_letters == {"ace0": "A", "ace1": "B"}

    restored = manual_printer(state_path=state)
    assert restored.obj.store.unit_letters == {"ace0": "A", "ace1": "B"}
    restored.run("OPENACE_UNIT_REMOVE UNIT=A")                            # the letter names the unit
    assert has(restored, "openace: ACE A removed (ace0)")
    assert restored.obj.store.unit_letters == {"ace1": "B"}               # B stays B

    again = manual_printer(state_path=state)
    assert again.obj.store.unit_letters == {"ace1": "B"}
    again.run("OPENACE_UNIT_ADD UNIT=ace5 USB_SERIAL=ABSENT_5")
    assert has(again, "openace: ACE A registered (ace5)")             # the freed letter is reused
    assert again.obj.store.unit_letters == {"ace1": "B", "ace5": "A"}


def test_commands_accept_letters_and_existing_forms_keep_working(manual_printer):
    r = manual_printer()
    r.run("OPENACE_UNIT_ADD UNIT=ace0 USB_SERIAL=ABSENT_0")
    r.run("OPENACE_UNIT_ADD UNIT=ace1 USB_SERIAL=ABSENT_1")
    r.run("OPENACE_ASSIGN_SLOT SLOT=B2 HEAD=h0")                          # the label alone
    assert "openace: B2 -> Head 1" in said(r)
    assert Destination("h0", "ace1", 1) in r.obj.store.default_map.assigned().values()
    r.run("OPENACE_ASSIGN_SLOT UNIT=b SLOT=2 HEAD=h0")                    # a letter with a 0-based slot
    assert Destination("h0", "ace1", 2) in r.obj.store.default_map.assigned().values()
    r.run("OPENACE_ASSIGN_SLOT UNIT=ace1 SLOT=3 HEAD=h0")                 # unchanged
    assert Destination("h0", "ace1", 3) in r.obj.store.default_map.assigned().values()
    r.run("OPENACE_ASSIGN_SLOT UNIT=ace1 SLOT=b4 HEAD=none")              # label agreeing with UNIT
    assert "openace: B4 unassigned" in said(r)
    assert Destination("h0", "ace1", 3) not in r.obj.store.default_map.assigned().values()
    with pytest.raises(FakeCommandError, match="SLOT=B2 names a slot of ACE B, but UNIT=ace0 was also given"):
        r.run("OPENACE_ASSIGN_SLOT UNIT=ace0 SLOT=B2 HEAD=h0")
    r.run("OPENACE_RENAME_UNIT UNIT=B NAME=Garage")
    assert r.obj.store.unit_names == {"ace1": "Garage"} and "openace: ACE B named 'Garage'" in said(r)
    r.run("OPENACE_SET_FILAMENT SLOT=A1 MATERIAL=PLA COLOR=FF0000 TEMP=210")
    assert r.obj.store.identities["ace0:0"].material == "PLA"
    # An error names the unit by its label, and the letter still names the unit on the way in.
    with pytest.raises(FakeCommandError) as refused:
        r.run("OPENACE_UNIT_REMOVE UNIT=B")
    assert "ACE B is still mapped by" in str(refused.value) and "ace1" not in str(refused.value)
    # UNIT_ADD's UNIT is the id of a unit that does not exist yet: a letter there is not looked up.
    with pytest.raises(FakeCommandError, match=r"ACE A \(ace0\) is already registered"):
        r.run("OPENACE_UNIT_ADD UNIT=ace0 USB_SERIAL=OTHER")


def test_the_published_objects_carry_the_labels(manual_printer, monkeypatch):
    from openace.transport.discovery import PortCandidate
    r = manual_printer()
    r.run("OPENACE_UNIT_ADD UNIT=ace0 USB_SERIAL=ABSENT_0")
    r.run("OPENACE_UNIT_ADD UNIT=ace1 USB_SERIAL=ABSENT_1")
    r.run("OPENACE_UNIT_REMOVE UNIT=ace0")
    candidate = PortCandidate("/dev/ttyACM0", "1209", "0001", "ace2",
                              by_path="/dev/serial/by-path/usb-test", serial_number="SN")
    monkeypatch.setattr(r.obj.runtime, "discover", lambda *args: [candidate])
    r.run("OPENACE_UNIT_SCAN")
    editor = r.obj._editor_content()
    json.dumps(editor)
    assert editor["units"]["ace1"]["label"] == "B"
    assert [row["label"] for row in editor["candidates"]] == ["A"]        # what it would get if adopted now
    revision = editor["revision"]
    r.run("OPENACE_UNIT_ADD UNIT=ace7 USB_SERIAL=ABSENT_7")
    editor = r.obj._editor_content()
    assert editor["units"]["ace7"]["label"] == "A" and editor["revision"] != revision
    status = r.obj.get_status(0)
    json.dumps(status)
    assert {u["id"]: u["label"] for u in status["units"]} == {"ace1": "B", "ace7": "A"}
    ui = r.obj._ui_content()
    json.dumps(ui)
    assert {u["id"]: u["label"] for u in ui["units"]} == {"ace1": "B", "ace7": "A"}
    assert [s["label"] for s in ui["units"][0]["slots"]][:2] == ["B1", "B2"]
    assert "labels" in ui["features"]


def test_console_lines_name_a_slot_by_its_label(manual_printer):
    r = manual_printer()
    r.run("OPENACE_UNIT_ADD UNIT=ace0 USB_SERIAL=ABSENT_0")
    r.run("OPENACE_UNIT_ADD UNIT=ace1 USB_SERIAL=ABSENT_1")
    r.run("OPENACE_RENAME_UNIT UNIT=ace1 NAME=Garage")                    # a name never replaces the letter
    assert r.obj._slot_label(Destination("h0", "ace1", 1)) == "B2"
    r.obj.note_spool_spent("h0", Destination("h0", "ace0", 0))
    assert said(r)[-1].startswith("openace: the spool in A1 ran out; printing continues")
    assert r.obj._say("ace1:1: connection lost on h0") == "B2: connection lost on Head 1"
    assert r.obj._relabel("unit ace1 is still disconnected") == "ACE B is still disconnected"



def test_a_requested_stop_is_not_printed_as_an_error_and_recovery_lines_are_readable(manual_printer):
    """Hardware, 2026-11-28: one Stop printed "!! openace: stopped" four times (Klipper prints the
    unwinding exception once per nested macro), and recovery printed "released reservations of
    select-17" and "h1: ... from h1<-ace0:0"."""
    import types
    r = manual_printer()
    host = r.obj
    printed = []
    gcode = types.SimpleNamespace(_respond_error=printed.append)
    fake = types.SimpleNamespace(gcode=gcode)
    type(host)._quiet_requested_stop(fake)
    gcode._respond_error("openace: stopped")
    gcode._respond_error("openace: something real")
    assert printed == ["openace: something real"]
    type(host)._quiet_requested_stop(fake)                 # installing twice does not nest
    gcode._respond_error("openace: stopped")
    assert printed == ["openace: something real"]
    said = []
    gcmd = types.SimpleNamespace(respond_info=said.append)
    host._report_recovery(gcmd, ["released reservations of select-17", "confirmed all slots stopped on ace0",
                                 "h0: an interrupted change left filament in the tube"])
    assert len(said) == 1 and "Head 1" in said[0] and "h0" not in said[0]


def test_a_stop_mark_ends_with_the_operation_it_stopped(manual_printer):
    """Review of a3aa381: a Stop pressed during a jog left the mark set, and a later real unload
    failure was then worded "The filament change was stopped"."""
    r = manual_printer()
    host = r.obj
    host.operation = "jog h0"
    host.abort_operation("stop pressed")
    assert host.__dict__.get("_stopped_by_operator") is True and host.coordinator.operator_stop is True
    host.operation = None                                   # the stopped operation ends: still readable
    assert host.__dict__.get("_stopped_by_operator") is True
    host.operation = "unload h0"                            # the next one begins without it
    assert "_stopped_by_operator" not in host.__dict__ and host.coordinator.operator_stop is False
    host.operation = None


def test_the_scoped_stop_carries_a_pause_intent_to_the_coordinator(manual_printer):
    r = manual_printer()
    host = r.obj
    host.operation = "select T1"
    host.progress.operation = {"id": "oa-test-1"}
    host.progress.running = lambda: True
    assert host.stop_operation("oa-other", "x", "pause")["accepted"] is False     # not the one running
    assert host.stop_operation("oa-test-1", "pause pressed", "pause")["accepted"] is True
    assert host.coordinator.operator_stop == "pause" and host.__dict__.get("_stop_intent") == "pause"
    host.operation = None
    host.operation = "select T2"                         # the next operation starts without it
    assert "_stop_intent" not in host.__dict__ and host.coordinator.operator_stop is False
    host.operation = None


def test_a_unit_with_no_description_publishes_an_empty_name_never_its_id(manual_printer, tmp_path):
    """Owner, 2026-11-29: the unit editor's name field showed "ace0". The name is an added description
    ("ACE A - left"); with none it is empty in both the screen status and the editor."""
    r = manual_printer(state_path=tmp_path / "names.cfg")
    r.run("OPENACE_UNIT_ADD UNIT=ace0 USB_SERIAL=ABSENT_0")
    assert r.obj._editor_content()["units"]["ace0"]["name"] == ""
    assert [u["name"] for u in r.obj._ui_content()["units"]] == [""]
    r.obj.store.unit_names["ace0"] = "left"
    assert r.obj._editor_content()["units"]["ace0"]["name"] == "left"
    assert [u["name"] for u in r.obj._ui_content()["units"]] == ["left"]
