from openace.interfaces.types import UnitCapabilities
from openace.coordinator.reservations import Reservations, unit_keys


def test_all_or_nothing_acquire_and_release():
    r = Reservations()
    assert r.acquire(["head:h0", "unit:ace0"], "op1")
    assert not r.acquire(["head:h1", "unit:ace0"], "op2")   # unit busy -> nothing taken
    assert r.holder("head:h1") is None
    r.release("op1")
    assert r.acquire(["head:h1", "unit:ace0"], "op2")
    assert r.held_by("op2") == ["head:h1", "unit:ace0"]


def test_unit_keys_follow_capabilities():
    serial = UnitCapabilities(True, True, True, 3000, 120.0, concurrent_slots=False, stop_survives_disconnect=False, assist_device_bounded=True)
    conc = UnitCapabilities(True, True, True, 3000, 120.0, concurrent_slots=True, stop_survives_disconnect=False, assist_device_bounded=True)
    assert unit_keys("ace0", 2, serial) == ["unit:ace0"]
    assert unit_keys("ace0", 2, conc) == ["unit:ace0:slot:2"]
