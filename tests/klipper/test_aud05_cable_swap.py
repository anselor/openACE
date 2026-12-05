"""Review of AUD-05 A1: two ACEs whose USB cables were swapped. Each unit id follows its own device
(firmware UID), so "A2" never drives the other ACE's slot 2. A UID on record for another configured
unit is never adopted; when the two bindings cross, each unit is re-bound to its own device; when
it cannot be resolved, the unit is refused with a message in labels. Two emulated ACEs on two ptys.
"""
import pytest

from tests.emulator.ace2_device import Ace2Device
from tests.emulator.pty_link import PtyLink
from tests.klipper.fake_klippy import FakeCommandError
from tests.klipper.test_full_extra import Rig

UID_A = (0x11111111, 0x22222222, 0x33333333)
UID_B = (0x44444444, 0x55555555, 0x66666666)
SECOND = """
[openace_unit ace1]
generation: ace2
assist_mode: buffer
usb_serial: SN2
"""


class TwoUnitRig(Rig):
    """ace0 and ace1, each on its own port. `ports` is the cabling: unit id -> (pty path, serial)."""

    def __init__(self, tmp_path):
        self.device_b = Ace2Device(uid=UID_B)
        self.link_b = PtyLink(self.device_b)
        super().__init__(tmp_path, extra=SECOND)
        assert self.wait(lambda: self.obj.units["ace1"].status == "ready"), self.obj.units["ace1"].error

    def _patch_runtime(self, generation):
        from openace.transport.serial_port import open_port
        runtime = self.module.runtime
        self.ports = {"ace0": (self.link.path, "SN1"), "ace1": (self.link_b.path, "SN2")}
        original = runtime.UnitRuntime.open
        self._restore_runtime = [("open", runtime.UnitRuntime.__dict__.get("open")),
                                 ("bind", runtime.UnitRuntime.__dict__.get("bind"))]

        def open_with_pty(unit_self, on_done, marshal=None, port_factory=None, candidate=None):
            chosen = candidate if candidate is not None else unit_self.bind()
            return original(unit_self, on_done, marshal,
                            port_factory=lambda: open_port(chosen.device, generation), candidate=chosen)
        runtime.UnitRuntime.open = open_with_pty
        runtime.UnitRuntime.bind = lambda unit_self, claimed=None, candidates=None: self._candidate(unit_self)

    def _candidate(self, unit_self):
        from openace.transport.discovery import PortCandidate
        path, serial = self.ports[unit_self.unit.id]
        unit_self.candidate = PortCandidate(path, "1a86", "55d3", "ace2", None,
                                            "/dev/serial/by-path/%s" % unit_self.unit.id, serial)
        return unit_self.candidate

    def close(self):
        super().close()
        self.link_b.close()


@pytest.fixture
def two(tmp_path):
    made = TwoUnitRig(tmp_path)
    yield made
    made.close()


def unplug_both(r):
    for uid in ("ace0", "ace1"):
        r.obj.units[uid].session.close("cable unplugged")
    assert r.wait(lambda: not any(r.obj.units[u].driver.snapshot().connected for u in ("ace0", "ace1")))


def uid_text(uid):
    return "uid:" + "".join("%08x" % part for part in uid)


def test_swapped_cables_rebind_each_unit_to_its_own_ace(two):
    r = two
    units = r.obj.units
    assert units["ace0"].record.device == uid_text(UID_A)
    assert units["ace1"].record.device == uid_text(UID_B)
    unplug_both(r)
    r.ports["ace0"], r.ports["ace1"] = r.ports["ace1"], r.ports["ace0"]     # the cables are swapped
    try:
        r.run("OPENACE_RECOVER")
    except FakeCommandError:
        pass
    assert r.wait(lambda: all(units[u].status == "ready" and units[u].driver.snapshot().connected
                              for u in ("ace0", "ace1")), timeout=10), \
        (units["ace0"].status, units["ace0"].error, units["ace1"].status, units["ace1"].error)
    # Each unit id is still its own ACE: ace0 talks to device A, wherever its cable now is.
    assert units["ace0"].record.device == uid_text(UID_A)
    assert units["ace1"].record.device == uid_text(UID_B)
    assert units["ace0"].candidate.device == r.link.path        # device A's port
    assert units["ace1"].candidate.device == r.link_b.path
    assert r.obj.store.unit_identity("ace0")["device"] == uid_text(UID_A)
    assert not units["ace0"].replaced_reason and not units["ace1"].replaced_reason
    said = "\n".join(r.printer.lookup_object("gcode").responses)
    assert "adopted" not in said, said


def test_one_cable_moved_rebinds_the_ace_to_its_unit_and_refuses_the_other_in_labels(two):
    """ace0's cable now reaches ACE B and ace1's port is empty: ACE B is ace1's, so it is bound to
    ace1. ace0 has no ACE of its own attached and is refused, never given B's identity."""
    r = two
    units = r.obj.units
    unplug_both(r)
    r.ports["ace0"], r.ports["ace1"] = r.ports["ace1"], ("/dev/openace-test-absent", "SN9")
    try:
        r.run("OPENACE_RECOVER")
    except FakeCommandError:
        pass
    assert r.wait(lambda: units["ace1"].status == "ready" and units["ace1"].driver.snapshot().connected,
                  timeout=10), (units["ace1"].status, units["ace1"].error)
    assert units["ace1"].record.device == uid_text(UID_B)
    assert units["ace1"].candidate.device == r.link_b.path
    assert units["ace0"].record.device == uid_text(UID_A), "B's identity was adopted as ace0's"
    assert r.obj.store.unit_identity("ace0")["device"] == uid_text(UID_A)
    assert not units["ace0"].driver.snapshot().connected
    reason = units["ace0"].replaced_reason or units["ace0"].error
    assert "ACE A" in reason and "ACE B" in reason and "ace0" not in reason and "ace1" not in reason, reason
