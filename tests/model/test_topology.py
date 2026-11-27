import pytest

from openace.model.topology import Destination, Head, Topology, TopologyError, Unit


def make_topology():
    return Topology({"h0": Head("h0", "extruder"), "h1": Head("h1", "extruder1"),
                     "h2": Head("h2", "extruder2")},
                    {"ace0": Unit("ace0", "ace2", "usb_serial:ABC123")})


def test_routes_are_derived_from_complete_destination_set():
    t = make_topology()
    routes = [Destination("h0", "ace0", 0), Destination("h0", "ace0", 1), Destination("h2")]
    t.rebuild_routes(routes)
    assert t.wiring == {("ace0", 0): "h0", ("ace0", 1): "h0"}
    assert set(t.destinations()) == set(routes)


def test_aliases_deduplicate_but_source_cannot_fork_atomically():
    t = make_topology()
    same = Destination("h0", "ace0", 0)
    t.rebuild_routes([same, same])
    with pytest.raises(TopologyError, match="cannot feed both"):
        t.rebuild_routes([same, Destination("h1", "ace0", 0)])
    assert t.destinations() == [same]


@pytest.mark.parametrize("d, message", [
    (Destination("h9", "ace0", 0), "unknown head h9"),
    (Destination("h0", "ace9", 0), "unknown unit ace9"),
    (Destination("h0", "ace0", 4), "slot 4 out of range"),
    (Destination("h0", "ace0", None), "integer slot"),
])
def test_destination_validation(d, message):
    with pytest.raises(TopologyError, match=message):
        make_topology().rebuild_routes([d])


def test_manual_and_ace_tools_can_share_a_head():
    t = make_topology()
    direct, ace = Destination("h0"), Destination("h0", "ace0", 0)
    t.rebuild_routes([direct, ace])
    assert set(t.destinations()) == {direct, ace}
    assert t.head_for_slot("ace0", 0) == "h0"


def test_rebuild_replaces_the_entire_derived_view():
    t = make_topology()
    t.rebuild_routes([Destination("h0", "ace0", 0)])
    t.rebuild_routes([Destination("h1", "ace0", 2)])
    assert t.wiring == {("ace0", 2): "h1"}
    assert not t.has_destination(Destination("h0", "ace0", 0))
