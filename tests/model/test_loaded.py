# tests/model/test_loaded.py
import pytest

from openace.model.topology import Destination
from openace.model.loaded import Evidence, FilamentIdentity, HeadLoad, LoadedRegistry


def test_persisted_is_never_verified():
    d = Destination("h0", "ace0", 1)
    load = HeadLoad.loaded(d, FilamentIdentity("PLA"), Evidence.PERSISTED)
    assert load.state == "loaded"
    assert load.verified is False
    assert HeadLoad.loaded(d, FilamentIdentity("PLA"), Evidence.TOOLHEAD_SENSOR).verified is True
    assert HeadLoad.loaded(d, FilamentIdentity("PLA"), Evidence.LENGTH_ONLY).verified is True


def test_registry_defaults_unknown_and_demotes_after_restart():
    reg = LoadedRegistry(["h0", "h1"])
    assert reg.get("h0").state == "unknown"
    reg.set("h0", HeadLoad.loaded(Destination("h0", "ace0", 0), FilamentIdentity("PETG"), Evidence.BOTH))
    reg.set("h1", HeadLoad.empty(Evidence.TOOLHEAD_SENSOR))
    reg.demote_to_persisted()
    assert reg.get("h0").state == "loaded"
    assert reg.get("h0").evidence is Evidence.PERSISTED
    assert reg.get("h0").verified is False
    assert reg.get("h1").state == "empty"
    assert reg.get("h1").evidence is Evidence.PERSISTED
    assert reg.get("h1").verified_empty is False


def test_unit_disconnect_marks_fed_heads_unknown():
    reg = LoadedRegistry(["h0", "h1", "h2"])
    reg.set("h0", HeadLoad.loaded(Destination("h0", "ace0", 0), FilamentIdentity("PLA"), Evidence.BOTH))
    reg.set("h1", HeadLoad.loaded(Destination("h1", "ace1", 2), FilamentIdentity("PLA"), Evidence.BOTH))
    reg.set("h2", HeadLoad.loaded(Destination("h2"), FilamentIdentity("ABS"), Evidence.TOOLHEAD_SENSOR))
    reg.mark_unit_unknown("ace0")
    assert reg.get("h0").state == "unknown"
    assert reg.get("h1").state == "loaded"
    assert reg.get("h2").state == "loaded"


def test_direct_head_load_has_no_unit():
    load = HeadLoad.loaded(Destination("h2"), FilamentIdentity("ABS"), Evidence.TOOLHEAD_SENSOR)
    assert load.destination.is_direct


def test_identity_source_is_validated():
    FilamentIdentity("PLA", source="rfid")
    with pytest.raises(ValueError):
        FilamentIdentity("PLA", source="nfc")
