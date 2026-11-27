from openace.model.guards import check_route_change
from openace.model.loaded import Evidence, FilamentIdentity, HeadLoad, LoadedRegistry
from openace.model.topology import Destination, Head, Topology, Unit


def topology(routes):
    t = Topology({"h0": Head("h0", "extruder"), "h1": Head("h1", "extruder1")},
                 {"ace0": Unit("ace0", "ace2", "usb_serial:X")})
    t.rebuild_routes(routes)
    return t


def loaded(destination=None):
    records = LoadedRegistry(["h0", "h1"])
    if destination is not None:
        records.set(destination.head, HeadLoad.loaded(destination, FilamentIdentity(), Evidence.BOTH))
    return records


def test_loaded_route_cannot_be_removed():
    d = Destination("h0", "ace0", 0)
    problems = check_route_change(topology([d]), topology([]), loaded(d), False, [])
    assert any("loaded from ace0:0" in p for p in problems)


def test_loaded_manual_route_cannot_be_removed():
    d = Destination("h0")
    problems = check_route_change(topology([d]), topology([]), loaded(d), False, [])
    assert any("loaded from manual feed" in p for p in problems)


def test_busy_guard_applies_only_to_changed_head():
    h0, h1 = Destination("h0", "ace0", 0), Destination("h1", "ace0", 1)
    before = topology([h0, h1])
    after = topology([h0, Destination("h1", "ace0", 2)])
    assert check_route_change(before, after, loaded(), False, [("h0", "is busy")]) == []
    assert "route changes" in check_route_change(before, after, loaded(), False,
                                                   [("h1", "is busy")])[0]


def test_job_blocks_a_route_change():
    d = Destination("h0", "ace0", 0)
    problems = check_route_change(topology([d]), topology([]), loaded(), True, [])
    assert any("job map is active" in p for p in problems)
