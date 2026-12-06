"""Adopting a newly attached unit as ONE commit: registration, name and slot assignments together,
or nothing (owner, 2026-11-28: the screen's adoption is one page and one ADOPT press)."""
import copy
import json

import pytest

from openace.model.topology import DEFAULT_UNIT_SLOTS, Destination
from tests.klipper.fake_klippy import FakeCommandError
from tests.klipper.test_zero_unit_runtime import manual_printer  # noqa: F401


def said(r):
    return [line for line in r.gcode.responses if isinstance(line, str)]


def live(r):
    """Everything an adoption may change, as plain data."""
    store = r.obj.store
    return {"units": sorted(store.topology.units), "wiring": dict(store.topology.wiring),
            "tools": dict(store.default_map.assigned()), "names": dict(store.unit_names),
            "letters": dict(store.unit_letters), "registrations": copy.deepcopy(store.registrations),
            "revision": store.config_revision, "runtimes": sorted(r.obj.units),
            "saved": repr(r.printer.lookup_object("save_variables").allVariables)}


def test_adopt_registers_names_and_assigns_in_one_revision_step(manual_printer, tmp_path):
    state = tmp_path / "adopt.cfg"
    r = manual_printer(state_path=state)
    r.run("OPENACE_MAP_TOOL TOOL=0 HEAD=h2")                    # T0 is taken by a hand-fed head
    revision = r.obj.store.config_revision
    state_revision = r.obj.state_revision
    result = r.obj.tool_maps.adopt_unit(revision, {
        "usb_serial": "ABSENT_0", "name": "Dry box",
        "slots": [{"slot": 3, "head": "h1"}, {"slot": 0, "head": "h3"}, {"slot": 2, "head": None},
                  {"slot": 1, "head": "h3"}]})
    json.dumps(result)
    detail = result.pop("detail")
    assert detail.startswith("ACE A adopted (ace0): A1 -> Head 4") and "unavailable" in detail
    assert result == {"ok": True, "state": "committed", "reason": "", "code": "",
                      "config_revision": revision + 1, "unit": "ace0"}
    store = r.obj.store
    assert store.config_revision == revision + 1                # one step, not two
    assert r.obj.state_revision == state_revision + 1
    assert store.unit_letters == {"ace0": "A"} and store.unit_names == {"ace0": "Dry box"}
    assert store.registrations["ace0"]["usb_serial"] == "ABSENT_0"
    # Lowest free tool numbers, in slot order, skipping the one already in use.
    assert store.default_map.assigned() == {
        0: Destination("h2", None, None), 1: Destination("h3", "ace0", 0),
        2: Destination("h3", "ace0", 1), 3: Destination("h1", "ace0", 3)}
    assert store.topology.wiring == {("ace0", 0): "h3", ("ace0", 1): "h3", ("ace0", 3): "h1"}
    assert "ace0" in r.obj.units                                # activated like OPENACE_UNIT_ADD's unit
    ui = r.obj._ui_content()
    json.dumps(ui)
    assert [(u["id"], u["label"]) for u in ui["units"]] == [("ace0", "A")]

    second = r.obj.tool_maps.adopt_unit(store.config_revision, {"usb_path": "/dev/absent-1", "name": "",
                                                                "slots": []})
    assert second["ok"] and second["unit"] == "ace1" and second["config_revision"] == revision + 2
    assert store.unit_letters == {"ace0": "A", "ace1": "B"}
    assert store.unit_names == {"ace0": "Dry box"}              # no custom name stored for an empty one
    assert store.registrations["ace1"]["usb_path"] == "/dev/absent-1"
    assert len(store.default_map.assigned()) == 4               # nothing assigned for ace1

    restored = manual_printer(state_path=state)                 # the one document holds all of it
    assert restored.obj.store.unit_letters == {"ace0": "A", "ace1": "B"}
    assert restored.obj.store.unit_names == {"ace0": "Dry box"}
    assert restored.obj.store.default_map.assigned() == store.default_map.assigned()


def test_adopt_takes_the_lowest_free_id_and_the_detected_generation(manual_printer, monkeypatch):
    from openace.transport.discovery import PortCandidate
    r = manual_printer()
    r.run("OPENACE_UNIT_ADD UNIT=ace1 USB_SERIAL=ABSENT_1")
    candidate = PortCandidate("/dev/ttyACM0", "1209", "0001", "ace",
                              by_path="/dev/serial/by-path/usb-test", serial_number="SN")
    monkeypatch.setattr(r.obj.runtime, "discover", lambda *args: [candidate])
    monkeypatch.setattr(r.obj.runtime.UnitRuntime, "open", lambda self, *args, **kwargs: None)
    # This ACE 1 answers identification with no firmware UID (identification is covered in
    # test_unit_is_its_uid*.py); the stubbed port never answers, so say what it would.
    monkeypatch.setattr(r.obj, "_identify_for_adoption", lambda serial, path: ("", None))
    result = r.obj.tool_maps.adopt_unit(r.obj.store.config_revision, {"usb_serial": "SN"})
    assert result["ok"] and result["unit"] == "ace0"            # ace1 is taken; ace0 is the lowest free
    assert r.obj.store.unit_letters == {"ace1": "A", "ace0": "B"}
    assert r.obj.store.registrations["ace0"]["generation"] == "ace"
    assert r.obj.store.topology.units["ace0"].generation == "ace"
    rows = r.obj._editor_content()["candidates"]
    assert [(row["usb_serial"], row["claimed_by"], row["label"]) for row in rows] == [("SN", "ace0", "B")]


def test_a_failed_save_leaves_everything_as_it_was(manual_printer, monkeypatch):
    r = manual_printer()
    r.run("OPENACE_UNIT_ADD UNIT=ace0 USB_SERIAL=ABSENT_0")
    r.run("OPENACE_ASSIGN_SLOT UNIT=ace0 SLOT=0 HEAD=h0")
    before, state_revision = live(r), r.obj.state_revision
    sv = r.printer.lookup_object("save_variables")
    writes = []

    def fail(gcmd):
        writes.append(gcmd)
        raise OSError("disk full")
    monkeypatch.setattr(sv, "cmd_SAVE_VARIABLE", fail)
    result = r.obj.tool_maps.adopt_unit(before["revision"], {
        "usb_serial": "ABSENT_1", "name": "Dry box", "slots": [{"slot": 0, "head": "h1"}]})
    assert len(writes) == 1                                     # ONE save was attempted, and it failed
    assert result["ok"] is False and result["state"] == "refused" and result["code"] == "refused"
    assert "persist failed" in result["reason"] and result["unit"] is None
    assert result["config_revision"] == before["revision"]
    assert live(r) == before and r.obj.state_revision == state_revision
    assert "ace1" not in r.obj.units and "ace1" not in r.obj.store.topology.units


REFUSALS = [
    ("serial already claimed", {"usb_serial": "ABSENT_0", "slots": []}, "already uses usb_serial"),
    ("unknown head", {"usb_serial": "NEW", "slots": [{"slot": 0, "head": "h9"}]}, "not a configured head"),
    ("slot out of range", {"usb_serial": "NEW", "slots": [{"slot": DEFAULT_UNIT_SLOTS, "head": "h1"}]},
     "does not exist"),
    ("unassigned slot out of range", {"usb_serial": "NEW", "slots": [{"slot": 9, "head": None}]},
     "does not exist"),
    ("duplicate slot row", {"usb_serial": "NEW", "slots": [{"slot": 1, "head": "h1"}, {"slot": 1, "head": None}]},
     "named twice"),
    ("both keys", {"usb_serial": "NEW", "usb_path": "/dev/x"}, "usb_serial or usb_path"),
    ("no key", {"name": "x"}, "usb_serial or usb_path"),
    ("name not text", {"usb_serial": "NEW", "name": 5}, "must be text"),
    ("not a mapping", ["NEW"], "must be a mapping"),
]


@pytest.mark.parametrize("request_, needle", [(row[1], row[2]) for row in REFUSALS],
                         ids=[row[0] for row in REFUSALS])
def test_a_refused_adoption_changes_nothing(manual_printer, monkeypatch, request_, needle):
    r = manual_printer()
    r.run("OPENACE_UNIT_ADD UNIT=ace0 USB_SERIAL=ABSENT_0")
    before = live(r)
    sv = r.printer.lookup_object("save_variables")
    monkeypatch.setattr(sv, "cmd_SAVE_VARIABLE",
                        lambda gcmd: pytest.fail("a refused adoption must not write"))
    result = r.obj.tool_maps.adopt_unit(before["revision"], request_)
    json.dumps(result)
    assert (result["ok"], result["state"], result["code"], result["unit"]) == (False, "refused", "refused", None)
    assert needle in result["reason"]
    assert result["config_revision"] == before["revision"] and live(r) == before


def test_stale_revision_and_busy_are_refused_before_anything_is_built(manual_printer, monkeypatch):
    r = manual_printer()
    before = live(r)
    build = r.obj._unit_settings_editor
    r.obj._unit_settings_editor = lambda: pytest.fail("nothing may be built for this refusal")
    request = {"usb_serial": "NEW", "slots": [{"slot": 0, "head": "h1"}]}
    r.obj.operation = "a load"
    busy = r.obj.tool_maps.adopt_unit(before["revision"], request)
    assert (busy["ok"], busy["code"], busy["unit"]) == (False, "busy", None) and "in progress" in busy["reason"]
    r.obj.operation = None
    r.obj._unit_settings_editor = build
    monkeypatch.setattr(r.obj.runtime, "discover",
                        lambda *args: pytest.fail("a stale adoption must not look for the device"))
    for stale in (before["revision"] + 1, before["revision"] - 1, None, str(before["revision"])):
        result = r.obj.tool_maps.adopt_unit(stale, request)
        assert (result["ok"], result["state"], result["code"], result["unit"]) == (
            False, "refused", "stale_revision", None)
        assert result["config_revision"] == before["revision"]
    assert live(r) == before


def test_the_command_form_parses_slots_and_answers_with_labels(manual_printer):
    r = manual_printer()
    r.run("OPENACE_UNIT_ADD UNIT=ace0 USB_SERIAL=ABSENT_0")
    revision = r.obj.store.config_revision
    r.run('OPENACE_UNIT_ADOPT USB_SERIAL=ABSENT_1 NAME="Dry box" SLOTS=h3,h3,none,h0')
    line = [text for text in said(r) if "adopted" in text][-1]
    assert line.startswith("openace: ACE B adopted (ace1): B1 -> Head 4, B2 -> Head 4, B3 unassigned, "
                           "B4 -> Head 1")
    store = r.obj.store
    assert store.config_revision == revision + 1 and store.unit_names == {"ace1": "Dry box"}
    assert store.topology.wiring == {("ace1", 0): "h3", ("ace1", 1): "h3", ("ace1", 3): "h0"}

    r.run("OPENACE_UNIT_ADOPT USB_PATH=/dev/absent-2 SLOTS=,h1")          # empty = unassigned; rest too
    line = [text for text in said(r) if "adopted" in text][-1]
    assert line.startswith("openace: ACE C adopted (ace2): C1 unassigned, C2 -> Head 2, C3 unassigned, "
                           "C4 unassigned")
    assert store.unit_names == {"ace1": "Dry box"} and store.registrations["ace2"]["usb_path"] == "/dev/absent-2"

    r.run("OPENACE_UNIT_ADOPT USB_SERIAL=ABSENT_3")                       # no SLOTS at all
    assert store.unit_letters["ace3"] == "D"
    assert not [d for d in store.default_map.assigned().values() if d.unit == "ace3"]


def test_the_command_form_refuses_without_changing_anything(manual_printer):
    r = manual_printer()
    r.run("OPENACE_UNIT_ADD UNIT=ace0 USB_SERIAL=ABSENT_0")
    before = live(r)
    for command, match in (
            ("OPENACE_UNIT_ADOPT", "needs USB_SERIAL or USB_PATH"),
            ("OPENACE_UNIT_ADOPT USB_SERIAL=A USB_PATH=/dev/b", "needs USB_SERIAL or USB_PATH"),
            ("OPENACE_UNIT_ADOPT USB_SERIAL=NEW UNIT=ace4", "unknown setting"),
            ("OPENACE_UNIT_ADOPT USB_SERIAL=ABSENT_0", r"ACE A \(ace0\) already uses usb_serial ABSENT_0"),
            ("OPENACE_UNIT_ADOPT USB_SERIAL=NEW SLOTS=h9", "not a configured head"),
            ("OPENACE_UNIT_ADOPT USB_SERIAL=NEW SLOTS=h0,h0,h0,h0,h0", "slot 5 does not exist"),
            ("OPENACE_UNIT_ADOPT USB_SERIAL=NEW EXPECT_SESSION=not-this-one", "earlier session")):
        with pytest.raises(FakeCommandError, match=match):
            r.run(command)
    assert live(r) == before


def test_candidates_say_how_many_slots_and_the_feature_is_advertised(manual_printer, monkeypatch):
    from openace.transport.discovery import PortCandidate
    r = manual_printer()
    found = [PortCandidate("/dev/ttyACM0", "1209", "0001", "ace2", by_path="/dev/serial/by-path/a",
                           serial_number="CLAIMED"),
             PortCandidate("/dev/ttyACM1", "1209", "0001", "ace", by_path="/dev/serial/by-path/b",
                           serial_number="FREE")]
    monkeypatch.setattr(r.obj.runtime, "discover", lambda *args: found)
    monkeypatch.setattr(r.obj.runtime.UnitRuntime, "open", lambda self, *args, **kwargs: None)
    r.run("OPENACE_UNIT_ADD UNIT=ace0 USB_SERIAL=CLAIMED SLOTS=2")
    r.run("OPENACE_UNIT_SCAN")
    editor = r.obj._editor_content()
    json.dumps(editor)
    rows = {row["usb_serial"]: row for row in editor["candidates"]}
    assert rows["FREE"]["claimed_by"] is None
    assert rows["FREE"]["slots"] == DEFAULT_UNIT_SLOTS and type(rows["FREE"]["slots"]) is int
    assert rows["CLAIMED"]["claimed_by"] == "ace0" and rows["CLAIMED"]["slots"] == 2   # its registered count
    assert "adopt_unit" in r.obj._ui_content()["features"]


def test_a_print_in_progress_is_busy_and_a_failed_rescan_after_the_save_is_not_an_error(manual_printer, monkeypatch):
    """Independent review, 2026-11-28: an active print was refused with the generic code, and an
    exception from the USB re-scan after a successful save reached the caller as a failure although the
    unit was already saved."""
    r = manual_printer()
    host = r.obj
    rev = host.store.config_revision
    host.job_active = True
    out = host.tool_maps.adopt_unit(rev, {"usb_serial": "ABSENT_9", "slots": []})
    assert out["state"] == "refused" and out["code"] == "busy" and out["unit"] is None
    assert host.store.config_revision == rev
    host.job_active = False

    def boom():
        raise RuntimeError("usb listing failed")
    monkeypatch.setattr(host, "_refresh_candidates", boom)
    out = host.tool_maps.adopt_unit(rev, {"usb_serial": "ABSENT_9", "slots": []})
    assert out["ok"] and out["state"] == "committed" and out["unit"] in host.store.topology.units
    assert out["detail"].startswith("ACE ") and "adopted" in out["detail"]
