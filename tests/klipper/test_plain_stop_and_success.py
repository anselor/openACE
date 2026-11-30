"""What a person reads after a load, and after a stop outside a print (hardware 2026-11-29: an idle Load
stopped through openace/abort left "The filament change was stopped. Press Resume to continue the
print." on the screen, and a load said "openace: T6 -> h3<-ace1:0 (purge unknown: no provenance)")."""
import pytest

from openace.coordinator.select import Outcome
from tests.klipper.test_full_extra import rig  # noqa: F401
from tests.klipper.fake_klippy import FakeCommandError


def booted(rig):
    r = rig()
    r.setup_map()
    return r


def responses(r):
    return list(r.printer.lookup_object("gcode").responses)


def stop_during_the_load(r, stop):
    toolhead = r.printer.lookup_object("toolhead")
    original = toolhead.wait_moves
    seen = []

    def wait_then_stop():
        original()
        if not seen:
            seen.append(stop())
    toolhead.wait_moves = wait_then_stop
    return seen


def test_a_load_says_which_slot_went_into_which_head(rig, caplog):
    r = booted(rig)
    before = len(responses(r))
    r.run("OPENACE_SELECT TOOL=0")
    said = responses(r)[before:]
    assert "openace: A1 loaded into Head 1" in said, said
    assert not [line for line in said if "T0 ->" in line], said


def test_the_purge_note_goes_to_the_log_only(rig, caplog):
    import logging
    r = booted(rig)
    r.obj.routing.select = lambda tool, d, **kw: Outcome(True, "done", "purge unknown: no provenance", "s-1")
    before = len(responses(r))
    with caplog.at_level(logging.INFO):
        r.run("OPENACE_SELECT TOOL=0")
    said = responses(r)[before:]
    assert "openace: A1 loaded into Head 1" in said and not [x for x in said if "provenance" in x], said
    assert "purge unknown: no provenance" in caplog.text


def test_a_hand_fed_tool_says_the_head_was_selected(rig):
    r = booted(rig)
    r.obj.routing.select = lambda tool, d, **kw: Outcome(True, "done", "", "s-1")
    before = len(responses(r))
    r.run("OPENACE_SELECT TOOL=2")
    said = responses(r)[before:]
    assert "openace: Head 2 selected (hand-fed)" in said, said


@pytest.mark.parametrize("scoped", [False, True])
def test_a_stop_outside_a_print_says_the_head_was_not_loaded_and_leaves_no_pause(rig, scoped):
    r = booted(rig)
    webhooks = r.printer.lookup_object("webhooks")
    request = {"reason": "stop pressed"}
    if scoped:
        request["id"] = "load-1"
    seen = stop_during_the_load(r, lambda: webhooks.call("openace/abort", request))
    with pytest.raises(FakeCommandError) as excinfo:
        r.run("OPENACE_SELECT TOOL=0 ID=load-1")
    assert seen and seen[0]["aborting"] is True
    assert str(excinfo.value) == "openace: Stopped. Head 1 was not loaded."
    row = r.obj.progress.content()["operation"]
    assert row["result"] == "stopped" and row["message"] == "Stopped. Head 1 was not loaded."
    assert not getattr(r.obj.coordinator, "paused", None)
    assert r.obj._ui_content()["attention"] is None


def test_a_stopped_unload_outside_a_print_says_the_head_was_not_unloaded(rig):
    r = booted(rig)

    def unload(head, to_unit):
        r.obj.abort_operation("stop pressed")
        return Outcome(False, "unload", "aborted: stop pressed", "unload-1")
    r.obj.routing.unload = unload
    with pytest.raises(FakeCommandError) as excinfo:
        r.run("OPENACE_UNLOAD HEAD=h0")
    assert str(excinfo.value) == "openace: Stopped. Head 1 was not unloaded."
    row = r.obj.progress.content()["operation"]
    assert row["result"] == "stopped" and row["message"] == "Stopped. Head 1 was not unloaded."


def test_a_stop_during_an_idle_swaps_pull_back_leaves_no_attention(rig):
    """The hardware case: the coordinator had recorded its stop as a pause ("Press Resume to continue
    the print"), and the screen kept showing it with nothing to resume."""
    r = booted(rig)
    r.run("OPENACE_SELECT TOOL=0")
    c = r.obj.coordinator
    c.config.path_clear_mm["ace0:0"] = 100
    r.device.insert(1, material='PLA')
    r.run("OPENACE_SET_FILAMENT HEAD=h0 UNIT=ace0 SLOT=1 MATERIAL=PLA TEMP=210")
    assert r.wait(lambda: r.obj.units['ace0'].driver.snapshot().slots[1].present is True)
    webhooks = r.printer.lookup_object("webhooks")
    original = c._automatic_unload

    def stopped_unload(*args, **kwargs):
        webhooks.call("openace/abort", {"reason": "stop pressed"})
        return original(*args, **kwargs)
    c._automatic_unload = stopped_unload
    with pytest.raises(FakeCommandError) as excinfo:
        r.run("OPENACE_SELECT TOOL=1")
    assert str(excinfo.value) == "openace: Stopped. Head 1 was not loaded."
    row = r.obj.progress.content()["operation"]
    assert row["result"] == "stopped" and row["message"] == "Stopped. Head 1 was not loaded."
    assert not getattr(c, "paused", None)
    assert r.obj._ui_content()["attention"] is None


def test_a_failed_unload_says_so_in_plain_words(rig):
    """Owner rule 7 (review round 3): no internal ids, no command names; outside a print "Try again"."""
    r = booted(rig)
    r.obj.routing.unload = lambda head, to_unit: Outcome(False, "unload", "ace0:0 did not move back", "unload-1")
    with pytest.raises(FakeCommandError) as excinfo:
        r.run("OPENACE_UNLOAD HEAD=h0")
    assert str(excinfo.value) == "openace: Head 1 could not be unloaded: A1 did not move back. Try again."


def test_a_failed_load_outside_a_print_says_so_in_plain_words(rig):
    r = booted(rig)
    r.obj.routing.select = lambda tool, d, **kw: Outcome(False, "feed", "it stopped 70 mm out", "s-1")
    with pytest.raises(FakeCommandError) as excinfo:
        r.run("OPENACE_SELECT TOOL=0")
    text = str(excinfo.value)
    assert "OPENACE_RECOVER" not in text and text.endswith("Try again.") and "Head 1" in text, text
