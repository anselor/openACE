"""Unit identity: three concepts kept apart; a unit IS its firmware UID (R9, unit-is-its-UID)."""
import pytest

from openace.drivers.ace2 import UnitIdentity
from openace.transport.discovery import AmbiguousBinding, PortCandidate
from tests.klipper.loader import load_extra

runtime = load_extra("openace_runtime")


class Unit:
    def __init__(self, uid="ace0", generation="ace2", binding="usb_serial:AAA", slots=4):
        self.id, self.generation, self.binding, self.slots = uid, generation, binding, slots


def candidate(device="/dev/ttyACM0", serial="AAA", path="/dev/serial/by-path/p1"):
    return PortCandidate(device, "1a86", "55d3", "ace2", None, path, serial)


def make(record=None, cand=None):
    unit = runtime.UnitRuntime(Unit(), bridge=None, record=record)
    unit.candidate = cand or candidate()
    return unit


def test_the_three_concepts_are_labelled_and_not_conflated():
    location_only = runtime.IdentityRecord(location="/dev/serial/by-path/p1")
    assert not location_only.distinguishable
    assert "identity not distinguishable" in location_only.describe()
    adapter = runtime.IdentityRecord(location="p1", adapter="AAA")
    assert adapter.distinguishable
    assert "not necessarily the unit" in adapter.describe()       # a serial may name the cable
    device = runtime.IdentityRecord(location="p1", adapter="AAA", device="uid:0102")
    assert device.describe().startswith("device uid:")


def test_a_new_uid_on_a_known_units_cable_is_not_that_unit():
    """Unit-is-its-UID: another firmware UID on this unit's binding is another ACE. It is refused for
    this unit and never written into its record; the unit keeps its own UID."""
    unit = make(runtime.IdentityRecord("p1", "AAA", "uid:000000010000000200000003"))
    refusal = unit.check_identity(UnitIdentity((9, 9, 9), "fw", "boot", "AAA"))
    assert "another ACE" in refusal
    assert unit.record.device == "uid:000000010000000200000003"
    assert unit.observed.device == "uid:000000090000000900000009"
    assert unit.check_identity(UnitIdentity((1, 2, 3), "fw", "boot", "AAA")) == ""


def test_a_changed_cable_serial_with_the_same_uid_is_the_same_unit():
    unit = make(runtime.IdentityRecord("p1", "AAA", "uid:000000010000000200000003"), candidate(serial="BBB"))
    assert unit.check_identity(UnitIdentity((1, 2, 3), "fw", "boot", "BBB")) == ""
    assert unit.record.adapter == "BBB" and unit.record.device == "uid:000000010000000200000003"


def test_a_unit_without_a_firmware_uid_keeps_binding_identity():
    """Section 1.8: an ACE that reports no UID is identified by its binding, as before."""
    unit = make(runtime.IdentityRecord("p1", "AAA"), candidate(serial="BBB"))
    assert unit.check_identity(UnitIdentity((0, 0, 0), "", "", "BBB")) == ""
    assert unit.record.adapter == "BBB" and unit.record.device is None


def test_a_location_bound_unit_cannot_claim_a_replacement_was_detected():
    """R9-amended: with nothing distinguishing, "same unit" and "different unit" look identical."""
    unit = make(runtime.IdentityRecord("p1"), candidate(serial=None))
    assert unit.check_identity(UnitIdentity((0, 0, 0), "", "", None)) == ""
    assert not unit.record.distinguishable
    assert "identity not distinguishable" in unit.describe()["identity"]
    assert unit.describe()["identity_distinguishable"] is False


def test_the_first_observation_is_recorded_rather_than_refused():
    unit = make(runtime.IdentityRecord())
    assert unit.check_identity(UnitIdentity((1, 2, 3), "fw", "boot", "AAA")) == ""
    assert unit.record.device and unit.record.adapter == "AAA"


def test_two_units_without_a_uid_resolving_to_one_endpoint_refuse_both(monkeypatch):
    unit = runtime.UnitRuntime(Unit(), bridge=None)
    monkeypatch.setattr(runtime, "discover", lambda framings, root: [candidate()])
    monkeypatch.setattr(runtime, "resolve_binding",
                        lambda uid, binding, cands, generation=None: candidate())
    with pytest.raises(AmbiguousBinding) as excinfo:
        unit.bind(claimed={"/dev/ttyACM0": "ace1"})
    assert "refuses both rather than choosing one" in str(excinfo.value)


def test_identity_survives_a_reconnect_because_the_record_outlives_the_driver():
    """Driver instances are per session; the record is not, which is what makes comparison possible."""
    unit = make(runtime.IdentityRecord())
    unit.check_identity(UnitIdentity((1, 2, 3), "fw", "boot", "AAA"))
    unit.driver = None                                       # the session ended; the record remains
    assert unit.check_identity(UnitIdentity((1, 2, 3), "fw", "boot", "AAA")) == ""
    assert "another ACE" in unit.check_identity(UnitIdentity((4, 5, 6), "fw", "boot", "AAA"))


def test_identification_may_return_no_identity_at_all():
    """R22: "neither a UID nor a serial" is a legitimate outcome, not a failure."""
    unit = make(runtime.IdentityRecord(), candidate(serial=None))
    assert unit.check_identity(UnitIdentity((0, 0, 0), "", "", None)) == ""
    assert unit.record.device is None and unit.record.adapter is None
    assert not unit.record.distinguishable


def test_a_unit_with_motion_in_flight_may_not_be_renewed():
    """R16: an empty request table is not idleness -- an acknowledged feed has nothing outstanding."""
    class Driver:
        def __init__(self, active):
            self.active = active

        def has_active_operation(self):
            return self.active

    unit = make()
    unit.status, unit.driver = "ready", Driver(True)
    assert "motion in flight" in unit.may_renew()
    unit.driver = Driver(False)
    assert unit.may_renew() == ""

    class Coordinator:
        stop_pending = {"ace0": True}

    assert "unresolved stop" in unit.may_renew(Coordinator())
    unit.status = "failed"
    assert "not connected" in unit.may_renew()


def test_bind_tries_the_last_seen_hint_before_the_registration(monkeypatch):
    """Section 1.2: a unit with a UID looks first where it was last seen (by-path, then cable
    serial), then at its registration's binding."""
    seen = candidate(device="/dev/ttyACM1", serial="ZZZ", path="/dev/serial/by-path/p2")
    registered = candidate()
    monkeypatch.setattr(runtime, "discover", lambda framings, root: [registered, seen])
    unit = runtime.UnitRuntime(Unit(), bridge=None,
                               record=runtime.IdentityRecord("/dev/serial/by-path/p2", "ZZZ", "uid:1"))
    assert unit.bind() is seen
    unit.port_filter = lambda rt, cands: [c for c in cands if c is not seen]
    assert unit.bind() is registered


def test_the_port_table_forgets_a_port_when_it_is_unplugged_or_its_node_changes():
    table = runtime.PortTable()
    port = candidate()
    key = runtime.port_key(port)
    table.set(key, "uid:C", "ttyACM0", 7)
    table.retain([port], {"ttyACM0": 7})
    assert table.uid(key) == "uid:C"
    table.retain([port], {"ttyACM0": 8})             # re-plugged: a new sysfs node
    assert table.uid(key) is None
    table.set(key, "uid:C", "ttyACM0", 8)
    table.retain([], {})                              # unplugged
    assert table.uid(key) is None
    table.set(key, "uid:C", "ttyACM0", 8)
    assert table.announce(key) and not table.announce(key)
    table.set(key, "uid:C", "ttyACM0", 8)             # the re-check's own answer: still announced
    assert not table.announce(key)
    table.forget(key)                                 # a link lost: forgotten, announced again
    table.set(key, "uid:C", "ttyACM0", 8)
    assert table.announce(key)
