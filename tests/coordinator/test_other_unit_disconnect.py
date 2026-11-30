"""Hardware, 2026-11-29: a USB hub reset dropped ACE B's link for a moment while ACE A was pulling
filament back during a swap on Head 2. Every wait in progress was cancelled, so ACE A's reverse
ended "cancelled" and the swap failed at unload, although nothing it used had gone away. A link
lost on one unit must not cancel an operation that uses only other units."""


def test_a_swap_on_one_unit_survives_another_unit_dropping_its_link(rig2):
    coord, clock, units = rig2["coord"], rig2["clock"], rig2["units"]
    assert coord.select_tool(0).ok                     # Head 1 holds ace0 slot 0
    # Swap Head 1 to ace0 slot 1; ace1 (which feeds only h1) drops its link mid-swap.
    clock.schedule(clock.now() + 1.0, units["ace1"].disconnect)
    out = coord.select_tool(1)
    assert out.ok, (out.stage, out.reason)
    assert rig2["loaded"].get("h0").destination.slot == 1


def test_a_swap_that_uses_the_lost_unit_still_stops(rig2):
    coord, clock, units = rig2["coord"], rig2["clock"], rig2["units"]
    assert coord.select_tool(0).ok
    clock.schedule(clock.now() + 1.0, units["ace0"].disconnect)
    out = coord.select_tool(1)
    assert not out.ok


def test_a_swap_that_will_load_from_the_lost_unit_stops_before_emptying_the_head(rig2):
    """Review: a swap reserves both units when it opens but records a slot only just before it moves
    one. Its incoming unit dropping must still end it at once, with the old filament left loaded,
    not after pulling the old filament out (a pause with an empty head)."""
    from openace.model.topology import Destination
    coord, clock, units, default = rig2["coord"], rig2["clock"], rig2["units"], rig2["default"]
    outgoing = default.tools_using(Destination("h1", "ace0", 2))[0]
    incoming = default.tools_using(Destination("h1", "ace1", 0))[0]
    assert coord.select_tool(outgoing).ok
    clock.schedule(clock.now() + 1.0, units["ace1"].disconnect)
    out = coord.select_tool(incoming)
    assert not out.ok
    assert rig2["loaded"].get("h1").destination == Destination("h1", "ace0", 2)
    assert rig2["loaded"].get("h1").state != "empty", rig2["loaded"].get("h1")
