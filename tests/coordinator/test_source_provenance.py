"""Load provenance is exclusive per head.

Operator, 2026-09-24: a head may offer both an ACE tool and a manual tool, but "in practice openACE would
generally not treat it as swappable if manually loaded." Whatever filament is in a head belongs to exactly
one destination, and changing the KIND of source needs a person.

Before this, both mixed transitions went wrong silently (confirmed by Codex against the code):

  * hand-fed in the head, ACE tool selected -- the hand-fed filament was ignored as "nothing to retract",
    and ACE filament would have been fed into an occupied head;
  * ACE in the head, manual tool selected -- a present sensor was read as proof of the manual source, and
    the ACE filament was relabelled as hand-fed.

The rig: h0 is fed by ace0 slots 0 and 1 (T0, T1), h1 by slots 2 and 3 (T2, T3), h2 is hand-fed (T4).
"""
from openace.model.loaded import Evidence, FilamentIdentity, HeadLoad
from openace.model.topology import Destination

PLA = FilamentIdentity("PLA", "#00A651", 210, 60)


def moves(rig):
    return list(rig["unit"].moves)


def test_hand_fed_filament_is_not_swapped_for_ace_filament(rig):
    """Selecting an ACE tool on a head holding hand-fed filament refuses BEFORE any motion."""
    rig["printer"].set_sensor("h0", True)
    rig["loaded"].set("h0", HeadLoad.loaded(Destination("h0"), PLA, Evidence.TOOLHEAD_SENSOR))
    before = moves(rig)
    out = rig["coord"].select_tool(0)                            # T0 = h0 <- ace0:0
    # RB-28 P4: freed (tip shape and one extruder reverse) and the person asked to pull it out; no
    # ACE filament moves into the head.
    assert not out.ok and out.stage == "hand_loaded", out
    assert "hand-loaded filament" in out.reason and "Pull it out of head h0" in out.reason
    assert "OPENACE_" not in out.reason
    assert moves(rig) == before, "ACE filament moved"
    assert rig["loaded"].get("h0").destination == Destination("h0"), "the hand-fed record was changed"


def test_ace_filament_is_not_relabelled_as_hand_fed(rig):
    """Selecting the manual tool on a head holding ACE filament refuses, and the record still says ACE."""
    ace = Destination("h2", "ace0", 0)
    rig["printer"].set_sensor("h2", True)
    rig["loaded"].set("h2", HeadLoad.loaded(ace, PLA, Evidence.TOOLHEAD_SENSOR))
    out = rig["coord"].select_tool(4)                            # T4 = h2, by hand
    # RB-28 P4: the ACE filament is unloaded first (here it cannot be: h2 has no route from ace0:0),
    # and it is never recorded as hand-fed.
    assert not out.ok
    assert rig["loaded"].get("h2").destination != Destination("h2"), "the ACE filament was relabelled as hand-fed"


def test_the_same_hand_fed_tool_again_is_confirmed_not_refused(rig):
    """A head already holding its own hand-fed filament is not in conflict with itself."""
    rig["printer"].set_sensor("h2", True)
    assert rig["coord"].select_tool(4).ok
    assert rig["coord"].select_tool(4).ok
    assert rig["loaded"].get("h2").destination == Destination("h2")


def test_an_ace_to_ace_swap_on_one_head_is_normal_hub_work(rig):
    """Two ACE slots merging into one head is exactly what the hub is for. That is not a conflict."""
    assert rig["coord"].select_tool(0).ok                        # h0 <- ace0:0
    out = rig["coord"].select_tool(1)                            # h0 <- ace0:1
    assert "loaded by hand" not in (out.reason or "") and "OPENACE_UNLOAD" not in (out.reason or "")


def test_job_submission_refuses_the_same_way_without_moving(rig):
    """The submission preflight used to return early for direct destinations and build an unload recipe
    for a hand-fed load it cannot unload. It now says the same thing the runtime says, before either."""
    rig["printer"].set_sensor("h0", True)
    rig["loaded"].set("h0", HeadLoad.loaded(Destination("h0"), PLA, Evidence.TOOLHEAD_SENSOR))
    before = moves(rig)
    problems = rig["coord"].preflight_destination(Destination("h0", "ace0", 0), 210)
    assert any("hand-loaded filament" in p for p in problems)
    assert not any("departing" in p for p in problems), "an unload recipe was built for hand-fed filament"

    ace = Destination("h2", "ace0", 0)
    rig["loaded"].set("h2", HeadLoad.loaded(ace, PLA, Evidence.TOOLHEAD_SENSOR))
    problems = rig["coord"].preflight_destination(Destination("h2"), 210)
    assert any("unload it first" in p for p in problems), "a direct destination skipped the check"
    assert moves(rig) == before, "a preflight moved filament"
