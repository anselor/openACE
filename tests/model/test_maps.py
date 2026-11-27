import pytest

from openace.model.maps import DefaultToolMap, JobMap, MapError, resolve
from openace.model.topology import Destination, Head, Topology, Unit


@pytest.fixture
def topo():
    return Topology({"h0": Head("h0", "extruder"), "h1": Head("h1", "extruder1"),
                     "h2": Head("h2", "extruder2")},
                    {"ace0": Unit("ace0", "ace2", "usb_serial:X")})


def test_assign_declares_route_without_prior_wiring(topo):
    m, d = DefaultToolMap(), Destination("h0", "ace0", 0)
    m.assign(0, d, topo)
    assert m.get(0) == d and topo.head_for_slot("ace0", 0) == "h0"


def test_assignment_validates_destination_and_global_no_fork(topo):
    m = DefaultToolMap()
    m.assign(0, Destination("h0", "ace0", 0), topo)
    with pytest.raises(MapError, match="cannot feed both"):
        m.assign(1, Destination("h1", "ace0", 0), topo)
    assert m.get(1) is None and topo.head_for_slot("ace0", 0) == "h0"
    with pytest.raises(MapError, match="out of range"):
        m.assign(1, Destination("h1", "ace0", 9), topo)


def test_alias_and_unassign_rebuild_routes(topo):
    m, d = DefaultToolMap(), Destination("h0", "ace0", 1)
    m.assign(0, d, topo)
    m.assign(5, d, topo)
    m.unassign(0, topo)
    assert topo.has_destination(d) and m.tools_using(d) == [5]
    m.unassign(5, topo)
    assert not topo.has_destination(d) and topo.wiring == {}


def test_direct_and_ace_assignments_on_same_head(topo):
    m = DefaultToolMap()
    m.assign(0, Destination("h0", "ace0", 0), topo)
    m.assign(4, Destination("h0"), topo)
    assert set(topo.destinations()) == {Destination("h0", "ace0", 0), Destination("h0")}


def test_tool_index_range(topo):
    with pytest.raises(MapError, match="tool 8 out of range"):
        DefaultToolMap(max_tools=8).assign(8, Destination("h2"), topo)


def test_job_map_freezes_destinations(topo):
    default = DefaultToolMap()
    default.assign(0, Destination("h0", "ace0", 0), topo)
    default.assign(1, Destination("h1", "ace0", 1), topo)
    job = JobMap.from_pairs([[0, 1]], default)
    default.unassign(1, topo)
    assert job.resolve(0) == Destination("h1", "ace0", 1)


def test_job_map_rejects_bad_pairs(topo):
    default = DefaultToolMap()
    default.assign(0, Destination("h0", "ace0", 0), topo)
    with pytest.raises(MapError, match="duplicate sliced tool 0"):
        JobMap.from_pairs([[0, 0], [0, 0]], default)
    with pytest.raises(MapError, match="virtual tool 9 is unassigned"):
        JobMap.from_pairs([[0, 9]], default)
    with pytest.raises(MapError, match="not an integer"):
        JobMap.from_pairs([[0, "1"]], default)


def test_resolve_prefers_job_then_default(topo):
    default = DefaultToolMap()
    d0, d1 = Destination("h0", "ace0", 0), Destination("h1", "ace0", 1)
    default.assign(0, d0, topo)
    default.assign(1, d1, topo)
    job = JobMap.from_pairs([[0, 1]], default)
    assert resolve(0, job, default) == d1 and resolve(1, job, default) == d1
    assert resolve(0, None, default) == d0
