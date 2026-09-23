import pytest
from openace.model.topology import Head, Unit, Destination, Topology, TopologyError


def make_topology():
    heads = {
        "h0": Head("h0", "extruder", "ace"),
        "h1": Head("h1", "extruder1", "ace"),
        "h2": Head("h2", "extruder2", "direct"),
    }
    units = {"ace0": Unit("ace0", "ace2", "usb_serial:ABC123")}
    return Topology(heads, units)


def test_wire_creates_destinations():
    t = make_topology()
    t.wire("h0", "ace0", [0, 1])
    t.wire("h1", "ace0", [2, 3])
    assert Destination("h0", "ace0", 0) in t.destinations()
    assert Destination("h1", "ace0", 3) in t.destinations()
    assert Destination("h2") in t.destinations()  # direct head is a destination by itself


def test_slot_feeds_at_most_one_head():
    t = make_topology()
    t.wire("h0", "ace0", [0, 1])
    with pytest.raises(TopologyError, match="slot ace0:1 already feeds h0"):
        t.wire("h1", "ace0", [1, 2])


def test_wire_replaces_that_heads_slot_set_for_that_unit():
    t = make_topology()
    t.wire("h0", "ace0", [0, 1])
    t.wire("h0", "ace0", [0])
    assert not t.has_destination(Destination("h0", "ace0", 1))
    assert t.has_destination(Destination("h0", "ace0", 0))


def test_direct_head_cannot_be_wired():
    t = make_topology()
    with pytest.raises(TopologyError, match="h2 is a direct head"):
        t.wire("h2", "ace0", [0])


def test_slot_out_of_range_rejected():
    t = make_topology()
    with pytest.raises(TopologyError, match="slot 4 out of range"):
        t.wire("h0", "ace0", [4])


def test_unknown_head_or_unit_rejected():
    t = make_topology()
    with pytest.raises(TopologyError, match="unknown head h9"):
        t.wire("h9", "ace0", [0])
    with pytest.raises(TopologyError, match="unknown unit ace9"):
        t.wire("h0", "ace9", [0])


def test_more_than_four_heads_and_multiple_units():
    heads = {"h%d" % i: Head("h%d" % i, "extruder%d" % i if i else "extruder", "ace") for i in range(6)}
    units = {"ace0": Unit("ace0", "ace2", "usb_serial:A"), "ace1": Unit("ace1", "ace", "usb_path:1-1.3")}
    t = Topology(heads, units)
    for i in range(4):
        t.wire("h%d" % i, "ace0", [i])
    t.wire("h4", "ace1", [0, 1, 2])
    t.wire("h5", "ace1", [3])
    assert len(t.destinations()) == 8
    assert t.head_for_slot("ace1", 2) == "h4"
    assert heads["h5"].extruder_index == 5


def test_head_for_slot_and_unwire():
    t = make_topology()
    t.wire("h0", "ace0", [0, 1])
    assert t.head_for_slot("ace0", 1) == "h0"
    t.unwire("h0")
    assert t.head_for_slot("ace0", 1) is None
    assert Destination("h0") not in t.destinations()  # ace head with no slots is not a destination
