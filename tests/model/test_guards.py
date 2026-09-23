from openace.model.topology import Head, Unit, Destination, Topology
from openace.model.maps import DefaultToolMap
from openace.model.loaded import Evidence, FilamentIdentity, HeadLoad, LoadedRegistry
from openace.model.guards import check_wiring_change


def make_topology(wiring=None):
    heads = {
        "h0": Head("h0", "extruder", "ace"),
        "h1": Head("h1", "extruder1", "ace"),
        "h2": Head("h2", "extruder2", "direct"),
    }
    units = {"ace0": Unit("ace0", "ace2", "usb_serial:ABC123")}
    t = Topology(heads, units)
    if wiring:
        for head, unit, slots in wiring:
            t.wire(head, unit, slots)
    return t


def make_default(topo):
    d = DefaultToolMap()
    d.regenerate(topo, "head_major")
    return d


def make_loaded(head_state=None):
    loaded = LoadedRegistry(["h0", "h1", "h2"])
    for head, load in (head_state or {}).items():
        loaded.set(head, load)
    return loaded


def test_clean_change_returns_no_violations():
    before = make_topology([("h0", "ace0", [0, 1]), ("h1", "ace0", [2, 3])])
    default = make_default(before)
    loaded = make_loaded({"h0": HeadLoad.loaded(Destination("h0", "ace0", 0), FilamentIdentity(), Evidence.BOTH)})
    after = make_topology([("h0", "ace0", [0, 1]), ("h1", "ace0", [2, 3])])   # unchanged wiring
    assert check_wiring_change(after, default, loaded, job_active=False, busy_heads=[]) == []


def test_removing_the_slot_a_head_is_loaded_from_is_rejected():
    before = make_topology([("h0", "ace0", [0, 1])])
    default = make_default(before)
    loaded = make_loaded({"h0": HeadLoad.loaded(Destination("h0", "ace0", 0), FilamentIdentity(), Evidence.BOTH)})
    after = make_topology([("h0", "ace0", [1])])          # slot 0 no longer feeds h0
    violations = check_wiring_change(after, default, loaded, job_active=False, busy_heads=[])
    assert any("loaded from ace0:0" in v and "h0" in v for v in violations)


def test_default_map_entry_pointing_at_a_removed_destination_is_rejected():
    before = make_topology([("h0", "ace0", [0, 1])])
    default = make_default(before)                        # T0 -> h0<-ace0:0, T1 -> h0<-ace0:1, ...
    loaded = make_loaded()
    after = make_topology([("h0", "ace0", [0])])           # ace0:1 no longer wired to anything
    violations = check_wiring_change(after, default, loaded, job_active=False, busy_heads=[])
    assert any("T1" in v and "no longer be a valid destination" in v for v in violations)


def test_change_while_job_active_is_rejected():
    before = make_topology([("h0", "ace0", [0, 1])])
    default = make_default(before)
    loaded = make_loaded()
    after = make_topology([("h0", "ace0", [0, 1])])
    violations = check_wiring_change(after, default, loaded, job_active=True, busy_heads=[])
    assert any("job map is active" in v for v in violations)


def test_change_touching_a_busy_head_is_rejected():
    before = make_topology([("h0", "ace0", [0, 1])])
    default = make_default(before)
    loaded = make_loaded()
    after = make_topology([("h0", "ace0", [0, 1])])
    violations = check_wiring_change(after, default, loaded, job_active=False, busy_heads=["h0"])
    assert any("h0" in v and "in progress" in v for v in violations)
