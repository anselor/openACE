"""REL-04 F1: a driver hands back the same snapshot until its state changes, and that snapshot always
equals a fresh, uncached build -- including `seq`, the coordinator's event-ordering watermark."""
import pytest

from openace.interfaces.types import EventKind
from openace.transport.session import ConnectionEvent
from tests.drivers.test_ace2_driver import rig  # noqa: F401  (fixture)


def fresh(driver):
    return driver._build_snapshot()


def same_and_fresh(driver, previous=None):
    snap = driver.snapshot()
    assert snap is driver.snapshot()                              # reused while nothing changes
    assert snap == fresh(driver)                                  # and exactly what a fresh build says
    assert isinstance(snap.slots, tuple)                          # a shared snapshot cannot be changed
    if previous is not None:
        assert snap is not previous
    return snap


def test_a_snapshot_is_reused_between_changes_and_equals_a_fresh_build_after_each(rig):
    r = rig()
    r.device.insert(1, material="PETG")
    assert r.open().ok
    driver = r.driver
    snap = same_and_fresh(driver)

    # a status sample
    seq = driver._seq
    driver.poll()
    assert r.run(lambda: driver._seq > seq)
    snap = same_and_fresh(driver, snap)

    # an event with no sample: seq moves, and the snapshot's seq with it
    seq = driver._seq
    driver._emit(EventKind.ACTION_DONE, None, {"slot": 0})
    assert driver._seq == seq + 1
    snap = same_and_fresh(driver, snap)
    assert snap.seq == driver._seq

    # a fault set without a sample
    driver._fault = "test fault"
    snap = same_and_fresh(driver, snap)
    assert snap.fault == "test fault"
    driver._fault = None
    snap = same_and_fresh(driver, snap)

    # a connection change that bumps nothing else
    driver._connected = False
    snap = same_and_fresh(driver, snap)
    assert snap.connected is False
    driver._connected = True
    snap = same_and_fresh(driver, snap)

    # a new identity
    from dataclasses import replace
    driver.identity = replace(driver.identity, firmware="9.9.9")
    snap = same_and_fresh(driver, snap)
    assert snap.device.firmware == "9.9.9"


def test_a_new_session_gives_a_fresh_snapshot(rig):
    r = rig()
    assert r.open().ok
    driver = r.driver
    snap = same_and_fresh(driver)
    driver.on_connection(ConnectionEvent("ace0", driver.session.session, False, "unplugged"))
    snap = same_and_fresh(driver, snap)
    assert snap.connected is False
    driver.close()
    r.marshal.drain()
    snap = same_and_fresh(driver, snap)


def test_a_reconnect_resets_the_slots_and_the_snapshot_follows(rig):
    r = rig()
    r.device.insert(0, material="PLA")
    assert r.open().ok
    driver = r.driver
    driver.poll()
    assert r.run(lambda: driver.snapshot().slots[0].present is True)
    snap = same_and_fresh(driver)
    driver.on_connection(ConnectionEvent("ace0", driver.session.session, True, "connected"))
    snap = same_and_fresh(driver, snap)
    assert snap.slots[0].present is None                           # nothing observed on the new session


def test_the_slots_of_a_snapshot_cannot_be_changed_by_a_reader(rig):
    r = rig()
    assert r.open().ok
    snap = r.driver.snapshot()
    with pytest.raises((TypeError, AttributeError)):
        snap.slots.append(None)
    with pytest.raises(TypeError):
        snap.slots[0] = None
