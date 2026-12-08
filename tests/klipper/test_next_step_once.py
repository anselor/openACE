"""RB-25C §3.0.4: a reason that already ends with its next step is not given a second one (hardware
2026-12-07: "... Check A4's spool and tube, then try again. Try again.")."""
import pytest

from openace.coordinator.select import Outcome
from tests.klipper.fake_klippy import FakeCommandError
from tests.klipper.test_full_extra import rig  # noqa: F401
from tests.klipper.test_plain_stop_and_success import booted


@pytest.mark.parametrize("reason", [
    "ace0:3 met resistance about 170 mm on. Check ace0:3's spool and tube, then try again",
    "ace0:3 met resistance about 170 mm on. Check ace0:3's spool and tube, then try again.",
])
def test_unload_failure_says_try_again_once(rig, reason):
    r = booted(rig)
    r.obj.routing.unload = lambda head, to_unit: Outcome(False, "unload", reason, "unload-1")
    with pytest.raises(FakeCommandError) as excinfo:
        r.run("OPENACE_UNLOAD HEAD=h0")
    text = str(excinfo.value)
    assert text.lower().count("try again") == 1, text


def test_a_reason_without_a_next_step_still_gets_one(rig):
    r = booted(rig)
    r.obj.routing.unload = lambda head, to_unit: Outcome(False, "unload", "ace0:0 did not move back", "unload-1")
    with pytest.raises(FakeCommandError) as excinfo:
        r.run("OPENACE_UNLOAD HEAD=h0")
    assert str(excinfo.value).endswith("Try again."), str(excinfo.value)


def test_a_failed_load_does_not_repeat_its_next_step(rig):
    r = booted(rig)
    r.obj.routing.select = lambda tool, d, **kw: Outcome(False, "feed", "it stopped 70 mm out; check its tube, "
                                                          "then try again", "s-1")
    with pytest.raises(FakeCommandError) as excinfo:
        r.run("OPENACE_SELECT TOOL=0")
    assert str(excinfo.value).lower().count("try again") == 1, str(excinfo.value)


def test_the_binding_saves_and_reads_routes_through_the_distance_write(rig):
    """RB-25C: clear_mm/reach_mm go through the same persist-first write as the distances (one private reach)."""
    from openace.model.topology import Destination
    r = booted(rig)
    c = r.obj.coordinator
    d = Destination("h0", "ace0", 0)
    fp = c._slot_fingerprint(d)
    c.config.save_slot_distances(d, fp, None, 1650)
    c.config.save_slot_routes(d, fp, 1200, 1300)
    assert c.config.read_slot_routes(d, fp) == (1200, 1300)
    assert c.config.read_slot_distances(d, fp) == (None, 1650)       # the rest-anchored value is kept
