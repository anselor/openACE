import pytest
from openace.model.topology import Head, Unit, Destination, Topology
from openace.model.maps import DefaultToolMap, JobMap, MapError, resolve


@pytest.fixture
def topo():
    t = Topology(
        {"h0": Head("h0", "extruder", "ace"), "h1": Head("h1", "extruder1", "ace"),
         "h2": Head("h2", "extruder2", "direct")},
        {"ace0": Unit("ace0", "ace2", "usb_serial:X")},
    )
    t.wire("h0", "ace0", [0, 1])
    t.wire("h1", "ace0", [2, 3])
    return t


def test_assign_requires_existing_destination(topo):
    m = DefaultToolMap()
    m.assign(0, Destination("h0", "ace0", 0), topo)
    with pytest.raises(MapError, match="not wired"):
        m.assign(1, Destination("h1", "ace0", 0), topo)


def test_many_tools_share_a_destination(topo):
    m = DefaultToolMap()
    d = Destination("h0", "ace0", 1)
    m.assign(0, d, topo)
    m.assign(5, d, topo)
    assert m.tools_using(d) == [0, 5]


def test_tool_index_range(topo):
    m = DefaultToolMap(max_tools=8)
    with pytest.raises(MapError, match="tool 8 out of range"):
        m.assign(8, Destination("h2"), topo)


def test_regenerate_head_major(topo):
    m = DefaultToolMap()
    m.regenerate(topo, "head_major")
    assert m.get(0) == Destination("h0", "ace0", 0)
    assert m.get(1) == Destination("h0", "ace0", 1)
    assert m.get(2) == Destination("h1", "ace0", 2)
    assert m.get(3) == Destination("h1", "ace0", 3)
    assert m.get(4) == Destination("h2")
    assert m.get(5) is None


def test_regenerate_unit_major(topo):
    # unit-major: T = unit_index*4 + slot, direct heads appended after all units
    m = DefaultToolMap()
    m.regenerate(topo, "unit_major")
    assert m.get(0) == Destination("h0", "ace0", 0)
    assert m.get(3) == Destination("h1", "ace0", 3)
    assert m.get(4) == Destination("h2")


def test_job_map_freezes_destinations(topo):
    default = DefaultToolMap()
    default.regenerate(topo, "head_major")
    job = JobMap.from_pairs([[0, 3], [1, 3], [2, 4]], default)
    default.unassign(3)  # later edit must not affect the frozen job
    assert job.resolve(0) == Destination("h1", "ace0", 3)
    assert job.resolve(1) == Destination("h1", "ace0", 3)
    assert job.resolve(2) == Destination("h2")


def test_job_map_rejects_bad_pairs(topo):
    default = DefaultToolMap()
    default.regenerate(topo, "head_major")
    with pytest.raises(MapError, match="duplicate sliced tool 0"):
        JobMap.from_pairs([[0, 1], [0, 2]], default)
    with pytest.raises(MapError, match="virtual tool 9 is unassigned"):
        JobMap.from_pairs([[0, 9]], default)
    with pytest.raises(MapError, match="not an integer"):
        JobMap.from_pairs([[0, "1"]], default)  # type: ignore[list-item]
    with pytest.raises(MapError, match="negative"):
        JobMap.from_pairs([[-1, 1]], default)
    with pytest.raises(MapError, match="sliced tool 999 exceeds"):
        JobMap.from_pairs([[999, 0]], default)


def test_resolve_prefers_job_then_default(topo):
    default = DefaultToolMap()
    default.regenerate(topo, "head_major")
    job = JobMap.from_pairs([[0, 3]], default)
    assert resolve(0, job, default) == Destination("h1", "ace0", 3)
    assert resolve(1, job, default) == Destination("h0", "ace0", 1)  # captured default, omitted in pairs
    assert resolve(7, job, default) is None
    assert resolve(0, None, default) == Destination("h0", "ace0", 0)
