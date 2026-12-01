"""RB-28 Invariant S: a head record never loses a source openACE knew.

`mark_uncertain` is the one call for "openACE is no longer sure of this head's state": it keeps the
destination (and identity), is saved before the next motion, and says IN_TRANSIT when that filament may
have moved and PERSISTED (historical) when nothing moved. A sourceless unknown is never held on purpose:
only filament openACE did not put there is sourceless, and a restart must not pin it.
"""
from openace.domain.identity import FilamentIdentity
from openace.model.loaded import Evidence, HeadLoad, LoadedRegistry
from openace.model.topology import Destination

D = Destination("h0", "ace0", 1)
PLA = FilamentIdentity("PLA", "#ff0000", 210, 60)


def registry():
    saved = []
    loaded = LoadedRegistry(["h0", "h1"])
    loaded.on_change = lambda head, load, interrupted=False: saved.append((head, load, interrupted)) or True
    return loaded, saved


def test_uncertain_after_motion_keeps_the_source_in_transit_and_saves_it():
    loaded, saved = registry()
    loaded.set("h0", HeadLoad.loaded(D, PLA, Evidence.BOTH))
    assert loaded.mark_uncertain("h0", D, moved=True) is True
    load = loaded.get("h0")
    assert load.state == "unknown" and load.destination == D and load.identity == PLA
    assert load.evidence == Evidence.IN_TRANSIT and load.moving
    assert saved[-1][2] is True and loaded.is_held_unknown("h0")
    assert loaded.persistable()["h0"] == load


def test_uncertain_without_motion_keeps_the_record_as_history():
    loaded, saved = registry()
    loaded.set("h0", HeadLoad.loaded(D, PLA, Evidence.BOTH))
    loaded.mark_uncertain("h0", D, moved=False)
    load = loaded.get("h0")
    assert (load.state, load.destination, load.identity, load.evidence) == ("loaded", D, PLA, Evidence.PERSISTED)
    assert not load.verified


def test_uncertain_names_the_moved_source_even_when_the_record_held_another():
    loaded, _ = registry()
    other = Destination("h0", "ace0", 0)
    loaded.set("h0", HeadLoad.loaded(other, PLA, Evidence.BOTH))
    loaded.mark_uncertain("h0", D, moved=True, identity=PLA)
    assert loaded.get("h0").destination == D and loaded.get("h0").identity == PLA


def test_uncertain_without_a_destination_is_refused():
    loaded, _ = registry()
    try:
        loaded.mark_uncertain("h0", None, moved=True)
    except ValueError:
        return
    raise AssertionError("Invariant S: mark_uncertain needs the source")


def test_a_sourceless_unknown_is_never_held():
    loaded, saved = registry()
    loaded.hold_unknown("h0")
    assert not loaded.is_held_unknown("h0")
    assert "h0" not in loaded.persistable()


def test_a_sourced_unknown_can_be_held():
    loaded, _ = registry()
    loaded.mark_in_transit("h0", D, PLA)
    loaded.hold_unknown("h0")
    assert loaded.is_held_unknown("h0")


def test_a_restored_sourceless_unknown_is_not_held(tmp_path):
    """R-l: a saved unknown with no source is filament openACE did not put there; restoring it does not
    pin it as deliberate."""
    loaded, _ = registry()
    loaded.set("h0", HeadLoad.unknown())
    loaded.hold_unknown("h0")
    assert not loaded.is_held_unknown("h0")
