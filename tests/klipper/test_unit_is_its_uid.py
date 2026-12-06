"""Unit-is-its-UID (docs/design/2026-12-05-unit-is-its-uid.md): an ACE unit IS its firmware UID.

A never-seen UID is a new ACE: it never inherits another unit's slots, label, records or routes. A
known UID that disappears and comes back, on any port, gets its own records back. The USB serial is
the cable's (the CH343 inside it), so an ACE swapped behind a cable does not re-enumerate USB.

Emulated ACEs on real ptys behind a virtual USB inventory: `ports` maps a socket (by-path name) to the
pty link plugged into it, the cable's serial and the tty node's inode. `link.device = other` swaps the
ACE behind a cable without the inventory changing.
"""
import os

import pytest

from openace.model.topology import Destination
from tests.emulator.ace2_device import Ace2Device
from tests.emulator.pty_link import PtyLink
from tests.klipper.fake_klippy import FakeCommandError
from tests.klipper.test_full_extra import Rig
from tests.klipper.tool_helpers import define_tools, heads_of

UID_A = (0x11111111, 0x22222222, 0x33333333)     # the Rig's own default ACE (ace0)
UID_B = (0x44444444, 0x55555555, 0x66666666)
UID_C = (0x77777777, 0x88888888, 0x99999999)
SECOND = """
[openace_unit ace1]
generation: ace2
assist_mode: buffer
usb_serial: SN2
"""


def uid_text(uid):
    return "uid:" + "".join("%08x" % part for part in uid)


class UsbRig(Rig):
    """ace0 (ACE A on socket p1, cable SN1) and ace1 (ACE B on p2, cable SN2)."""

    def __init__(self, tmp_path, second=True, require=True, extra_units=""):
        self.devices = {"B": Ace2Device(uid=UID_B), "C": Ace2Device(uid=UID_C)}
        self.links = {}
        self.ports = {}
        self._inode = 100
        self._second = second
        super().__init__(tmp_path, extra=(SECOND if second else "") + extra_units)
        self.devices["A"] = self.device
        self.links["A"] = self.link
        if second and require:
            assert self.wait(lambda: self.connected("ace1")), self.obj.units["ace1"].error
        assert self.wait(lambda: self.connected("ace0")), self.obj.units["ace0"].error

    def _patch_runtime(self, generation):
        from openace.transport.discovery import PortCandidate
        runtime = self.module.runtime
        self._restore_module = [(name, getattr(runtime, name)) for name in ("discover", "inventory_fingerprint")]
        self.plug("p1", self.link, "SN1")
        if self._second:
            self.links["B"] = PtyLink(self.devices["B"])
            self.plug("p2", self.links["B"], "SN2")

        def discover(framings, root="/"):
            return [PortCandidate(link.path, "1a86", "55d3", "ace2", None, "/dev/serial/by-path/%s" % name,
                                  serial) for name, (link, serial, _inode) in sorted(self.ports.items())]

        def fingerprint(root="/"):
            return (tuple(sorted((os.path.basename(link.path), inode)
                                 for link, _serial, inode in self.ports.values())),
                    (), tuple(sorted(self.ports)))
        runtime.discover = discover
        runtime.inventory_fingerprint = fingerprint
        self._restore_runtime = []

    # ------------------------------------------------------------------ the bench

    def link_of(self, name):
        if name not in self.links:
            self.links[name] = PtyLink(self.devices[name])
        return self.links[name]

    def plug(self, socket, link, serial):
        self._inode += 1
        self.ports[socket] = (link, serial, self._inode)

    def unplug(self, socket):
        link = self.ports.pop(socket)[0]
        for rt in self.obj.units.values():
            if rt.candidate is not None and rt.candidate.device == link.path and rt.session is not None:
                rt.session.close("cable unplugged")
        return link

    def swap_behind(self, socket, name):
        """Fixed-tty mode (the printer): the tty belongs to the cable's CH343 and stays put; only the
        ACE at the far end changes. `name` None: nothing answers behind the cable any more."""
        link = self.ports[socket][0]
        for rt in self.obj.units.values():
            if rt.candidate is not None and rt.candidate.device == link.path and rt.session is not None:
                rt.session.close("the ACE behind the cable changed")
        link.device = self.devices[name] if name else _Silent()
        return link

    def lose_link(self, unit_id):
        rt = self.obj.units[unit_id]
        rt.session.close("link lost")
        assert self.wait(lambda: not self.connected(unit_id))

    def connected(self, unit_id):
        rt = self.obj.units[unit_id]
        return rt.status == "ready" and rt.driver is not None and rt.driver.snapshot().connected

    def settle(self):
        """Two walks over an unchanged inventory: the cache is current and confirmed."""
        self.obj._walk_candidates()
        self.obj._walk_candidates()

    def tick(self, recheck=False):
        """One unbound-unit retry tick (and, with `recheck`, the 30 s port re-check is due)."""
        self.settle()
        if recheck:
            self.obj._next_recheck = 0.0
            for entry in self.obj._ports.entries.values():
                entry["at"] = -1e9                      # as if identified 30 s ago
        self.obj._retry_unbound_units_once(self.obj.reactor.monotonic())

    def said(self):
        return [line for line in self.printer.lookup_object("gcode").responses if isinstance(line, str)]

    def close(self):
        super().close()
        for name, original in self._restore_module:
            setattr(self.module.runtime, name, original)
        for name, link in self.links.items():
            if link is not self.link:
                link.close()


class _Silent:
    """Nothing behind the cable: every byte is swallowed."""

    def on_bytes(self, data):
        return []


@pytest.fixture
def usb(tmp_path):
    made = []

    def build(**kwargs):
        rig = UsbRig(tmp_path, **kwargs)
        made.append(rig)
        return rig
    yield build
    for rig in made:
        rig.close()


def ace_a_replaced_by_c_on_its_cable(r):
    """ACE A unplugged from cable SN1 (socket p1); a never-seen ACE C on the same cable."""
    r.unplug("p1")
    assert r.wait(lambda: not r.connected("ace0"))
    r.plug("p1", r.link_of("C"), "SN1")
    r.tick()
    r.wait(lambda: r.obj.units["ace0"].status == "unbound" and not r.obj._probes, timeout=4)


def test_a_new_uid_on_a_known_units_cable_is_a_new_candidate_not_that_unit(usb):
    r = usb()
    r.setup_map()
    before = (dict(r.obj.store.default_map.assigned()), dict(r.obj.store.topology.wiring),
              dict(r.obj.store.unit_letters), r.obj.store.unit_identity("ace0"))
    ace_a_replaced_by_c_on_its_cable(r)
    unit = r.obj.units["ace0"]
    assert not r.connected("ace0")
    assert unit.record.device == uid_text(UID_A)
    assert r.obj.store.unit_identity("ace0")["device"] == uid_text(UID_A)
    # test_the_absent_unit_keeps_letter_routes_slot_records_and_distances
    assert (dict(r.obj.store.default_map.assigned()), dict(r.obj.store.topology.wiring),
            dict(r.obj.store.unit_letters), r.obj.store.unit_identity("ace0")) == before
    r.obj._refresh_candidates(walk=True)
    row = [row for row in r.obj.unit_candidates if row["usb_path"].endswith("/p1")][0]
    assert row["claimed_by"] is None and row["uid"] == uid_text(UID_C)
    # test_a_new_ace_is_offered_the_next_free_letter_never_an_absent_units
    editor_row = [c for c in r.obj._editor_content()["candidates"] if c["usb_path"].endswith("/p1")][0]
    assert editor_row["label"] == "C"
    lines = [line for line in r.said() if "new ACE" in line]
    assert lines == ["openace: a new ACE is attached (it would be ACE C). ACE A is not connected and "
                     "keeps its slots and tools."], lines


def test_an_absent_unit_never_opens_a_port_identified_as_another_units(usb):
    """Section 1.1/1.2: identified once per plug-in; ace0 stays quiet instead of reopening p1."""
    r = usb()
    ace_a_replaced_by_c_on_its_cable(r)
    asked = len(r.devices["C"].requests)
    for _ in range(3):
        r.tick()
        r.wait(lambda: False, timeout=0.2)
    assert len(r.devices["C"].requests) == asked
    assert r.obj.units["ace0"].status == "unbound"


def test_the_recheck_close_does_not_repeat_the_new_ace_line(usb):
    r = usb()
    ace_a_replaced_by_c_on_its_cable(r)
    for _ in range(2):
        r.tick(recheck=True)
        assert r.wait(lambda: not r.obj._probes, timeout=4)
    assert len([line for line in r.said() if "new ACE" in line]) == 1


def test_an_ace_swapped_behind_a_cable_with_the_usb_inventory_unchanged_is_found(usb):
    """C on A's cable, then A back behind the same cable: no USB event at all. The slow re-check
    identifies the port again and hands it to ace0."""
    r = usb()
    r.setup_map()
    ace_a_replaced_by_c_on_its_cable(r)
    r.ports["p1"][0].device = r.devices["A"]           # the ACE behind cable SN1 is A again
    r.tick()                                            # an ordinary tick does not reopen it
    assert not r.connected("ace0")
    r.tick(recheck=True)
    assert r.wait(lambda: r.connected("ace0"), timeout=6), r.obj.units["ace0"].error
    assert r.obj.units["ace0"].record.device == uid_text(UID_A)


def test_the_known_unit_returning_on_any_port_gets_its_records_back_without_a_prompt(usb):
    r = usb()
    r.setup_map()
    revision = r.obj.store.config_revision
    tools = dict(r.obj.store.default_map.assigned())
    r.unplug("p1")
    assert r.wait(lambda: not r.connected("ace0"))
    r.plug("p3", r.link_of("A"), "SN3")                 # another socket, another cable
    r.tick(recheck=True)
    assert r.wait(lambda: r.connected("ace0"), timeout=6), r.obj.units["ace0"].error
    assert dict(r.obj.store.default_map.assigned()) == tools
    # test_a_known_unit_found_elsewhere_moves_only_its_identity_record_and_no_config_revision
    assert r.obj.store.config_revision == revision
    assert r.obj.store.registrations.get("ace0", {}).get("usb_serial") in (None, "SN1")
    assert r.obj.store.unit_identity("ace0")["location"].endswith("/p3")
    assert r.obj.store.unit_identity("ace0")["adapter"] == "SN3"
    assert not [line for line in r.said() if "ace0" in line or "?" in line.split("openace:")[-1][:1]]


def test_a_third_ace_added_while_ace_a_is_unplugged_then_ace_a_returns_keeps_both(usb):
    """The owner's scenario (2026-12-05)."""
    r = usb()
    r.setup_map()
    tools = dict(r.obj.store.default_map.assigned())
    ace_a_replaced_by_c_on_its_cable(r)
    r.run("OPENACE_UNIT_ADOPT USB_SERIAL=SN1 SLOTS=h1")
    # test_adopt_records_the_identified_uid_in_the_same_save
    assert r.obj.store.unit_identity("ace2")["device"] == uid_text(UID_C)
    assert r.obj.store.unit_letters["ace2"] == "C"
    assert r.wait(lambda: r.connected("ace2"), timeout=6), r.obj.units["ace2"].error
    assert ("ace2", 0) in r.obj.store.topology.wiring
    assert not any(d.unit == "ace2" for t, d in tools.items())
    r.plug("p3", r.link_of("A"), "SN3")                 # ACE A comes back, on another cable
    r.tick(recheck=True)
    assert r.wait(lambda: r.connected("ace0"), timeout=6), r.obj.units["ace0"].error
    assert r.obj.units["ace0"].record.device == uid_text(UID_A)
    assert r.obj.units["ace2"].record.device == uid_text(UID_C)
    assert r.connected("ace2")
    now = dict(r.obj.store.default_map.assigned())
    assert {t: d for t, d in now.items() if d.unit != "ace2"} == tools
    # test_two_registrations_on_one_port_are_settled_by_uid_not_refused
    assert r.obj.store.registrations["ace2"]["usb_serial"] == "SN1"


def test_swapped_cables_between_two_known_units_rebind_each_to_its_own_ace(usb):
    r = usb()
    link_a, link_b = r.unplug("p1"), r.unplug("p2")
    assert r.wait(lambda: not r.connected("ace0") and not r.connected("ace1"))
    r.plug("p1", link_b, "SN1")                         # ACE B now behind cable SN1
    r.plug("p2", link_a, "SN2")
    try:
        r.run("OPENACE_RECOVER")
    except FakeCommandError:
        pass
    r.tick(recheck=True)
    assert r.wait(lambda: r.connected("ace0") and r.connected("ace1"), timeout=8), \
        (r.obj.units["ace0"].error, r.obj.units["ace1"].error)
    assert r.obj.units["ace0"].candidate.device == link_a.path
    assert r.obj.units["ace1"].candidate.device == link_b.path
    assert r.obj.units["ace0"].record.device == uid_text(UID_A)
    assert r.obj.units["ace1"].record.device == uid_text(UID_B)
    assert not [line for line in r.said() if "adopted" in line or "new ACE" in line]


def test_adopt_of_a_registered_uid_is_refused_by_label_and_saves_nothing(usb):
    r = usb()
    revision = r.obj.store.config_revision
    with pytest.raises(FakeCommandError, match="that is ACE B; nothing added"):
        r.run("OPENACE_UNIT_ADOPT USB_SERIAL=SN2")
    r.unplug("p1")
    assert r.wait(lambda: not r.connected("ace0"))
    r.plug("p3", r.link_of("A"), "SN3")                 # A is back, not yet found
    r.settle()
    with pytest.raises(FakeCommandError, match="that is ACE A; nothing added"):
        r.run("OPENACE_UNIT_ADOPT USB_SERIAL=SN3")
    assert r.obj.store.config_revision == revision and "ace2" not in r.obj.store.topology.units
    assert r.wait(lambda: r.connected("ace0"), timeout=6)        # and it is handed to ACE A


def test_a_handover_after_a_link_lost_mid_move_reconnects_and_carries_the_obligations_over(usb):
    """Section 1.4: the handover waits only for the old session to be dead, never for the stop
    obligations a link lost mid-move leaves behind; those are confirmed on the new session."""
    r = usb()
    r.setup_map()
    r.obj.units["ace0"].driver._stop_obligations.add(0)  # held by the DRIVER, as a move cut short leaves it
    r.unplug("p1")
    assert r.wait(lambda: not r.connected("ace0"))
    r.plug("p3", r.link_of("A"), "SN3")
    r.tick(recheck=True)
    assert r.wait(lambda: r.connected("ace0"), timeout=6), r.obj.units["ace0"].error
    assert r.obj.coordinator.stop_pending["ace0"]                 # carried over, not dropped
    try:
        r.run("OPENACE_RECOVER")
    except FakeCommandError:
        pass
    assert not r.obj.coordinator.stop_pending["ace0"]             # confirmed on the new session


def test_a_handover_keeps_the_new_port_closed_while_the_old_session_still_answers(usb):
    r = usb()
    r.plug("p3", r.link_of("C"), "SN3")
    r.settle()
    candidate = [c for c in r.obj._candidate_cache().candidates if c.by_path.endswith("/p3")][0]
    session = r.obj.units["ace1"].session
    r.obj._hand_port("ace1", candidate, [])
    r.wait(lambda: False, timeout=0.3)
    assert r.obj._handovers and r.obj.units["ace1"].session is session and r.connected("ace1")
    r.obj._handovers.clear()


def test_the_recheck_never_opens_a_port_whose_owners_reopen_is_in_flight(usb):
    r = usb()
    r.lose_link("ace0")
    r.obj.units["ace0"]._auto_reopen_pending = True
    r.obj.units["ace1"].status = "reopening"            # and a second opener on p2
    r.lose_link("ace1")
    r.settle()
    r.obj._next_recheck = 0.0
    r.obj._recheck_ports(r.obj.reactor.monotonic())
    assert not r.obj._probes and not r.obj._handovers
    r.obj.units["ace0"]._auto_reopen_pending = False
    r.obj.units["ace1"].status = "ready"


def test_the_recheck_waits_while_the_usb_inventory_is_settling(usb):
    r = usb()
    r.unplug("p1")
    assert r.wait(lambda: not r.connected("ace0"))
    r.settle()
    r.plug("p3", r.link_of("A"), "SN3")                 # not walked yet: udev may still be linking
    r.obj._next_recheck = 0.0
    r.obj._recheck_ports(r.obj.reactor.monotonic())
    assert not r.obj._probes


def test_ports_are_re_identified_only_while_a_uid_unit_is_absent(usb):
    r = usb()
    r.plug("p3", r.link_of("C"), "SN3")
    r.tick(recheck=True)
    assert not r.obj._probes                            # everyone is connected: C is new by elimination
    assert not r.devices["C"].requests


def test_a_uid_less_unit_with_records_records_nothing_and_offers_remove(usb):
    r = usb()
    define = r.obj.units["ace1"]
    r.lose_link("ace1")
    define_tools(r.printer.lookup_object("gcode"), heads_of(r.obj), {"h1": [("ace1", 0)]})
    define.record = r.module.runtime.IdentityRecord("/dev/serial/by-path/p2", "SN2", None)
    try:
        r.run("OPENACE_RECOVER")
    except FakeCommandError:
        pass
    assert r.wait(lambda: define.status == "unbound", timeout=4)
    assert define.record.device is None and not r.connected("ace1")
    assert r.obj._editor_content()["units"]["ace1"]["unidentified"] is True
    assert "replacement" not in r.obj._editor_content()["units"]["ace1"]
    lines = [line for line in r.said() if "cannot tell whether the ACE attached is it" in line]
    assert len(lines) == 1 and "ACE B" in lines[0] and "ace1" not in lines[0]


def test_saved_state_with_two_uid_bound_units_loads_unchanged_and_a_duplicate_says_so(usb):
    r = usb()
    saved = (r.obj.store.unit_identity("ace0"), r.obj.store.unit_identity("ace1"))
    r.close()
    again = usb()                                       # a restart on the same saved state
    assert (again.obj.store.unit_identity("ace0"), again.obj.store.unit_identity("ace1")) == saved
    assert again.obj.units["ace0"].record.device == uid_text(UID_A)
    assert again.obj.units["ace1"].record.device == uid_text(UID_B)
    # A past A1 adoption could leave ace1 saved with ace0's UID: it loads, and ace0 keeps it.
    again.obj._remember_identity("ace1", dict(saved[1], device=uid_text(UID_A)))
    again.close()
    third = usb(require=False)
    assert third.obj.units["ace0"].record.device == uid_text(UID_A)
    assert third.obj.units["ace1"].record.device is None
    assert third.wait(lambda: third.obj.units["ace1"].status == "unbound", timeout=4)
    assert not third.connected("ace1")
    lines = [line for line in third.said() if "same ACE identity" in line]
    assert lines == ["openace: ACE A and ACE B were saved with the same ACE identity; it stays with "
                     "ACE A. Remove ACE B and add its ACE again."], lines


def test_new_console_lines_use_labels_not_ids(usb):
    r = usb()
    ace_a_replaced_by_c_on_its_cable(r)
    for line in r.said():
        if "new ACE" in line or "identity" in line:
            assert "ace0" not in line and "ace1" not in line and "ace2" not in line, line


def test_mid_print_a_new_ace_pauses_nothing_and_a_t_on_the_absent_unit_pauses_as_a_disconnect(usb, tmp_path):
    """Section 2, mid-print: a new ACE appearing pauses nothing and is never routed to. ACE A then
    replaced behind its cable by that new ACE: the print pauses as for any disconnect of A, RESUME
    stays paused until A is back, and the new ACE never moves."""
    from tests.klipper.test_job_scoped_tool_intent import start
    from tests.klipper.test_start_boundary import START_LINE
    r = usb()
    r.setup_map()
    pr, events, path = start(r, tmp_path)
    gcode = r.printer.lookup_object("gcode")
    sd = r.printer.lookup_object("virtual_sdcard")
    r.run('SDCARD_PRINT_FILE FILENAME="%s"' % path)
    r.run(START_LINE)
    sd.run_sd_line(gcode, "G1 X20 Y30 Z5")
    r.plug("p3", r.link_of("C"), "SN3")                 # a new ACE appears mid-print
    r.tick(recheck=True)
    r.wait(lambda: False, timeout=0.3)
    assert not pr.is_paused and not r.obj._probes
    assert not r.devices["C"].requests                  # not even identified: everyone is connected
    r.unplug("p3")
    r.swap_behind("p1", "C")                            # A gone; C behind A's cable (same tty)
    assert r.wait(lambda: not r.connected("ace0"))
    r.tick()
    assert r.wait(lambda: r.obj.units["ace0"].status == "unbound" and not r.obj._probes, timeout=4)
    # ACE A fed the printing head: losing it pauses, as any disconnect of the active ACE does.
    if not pr.is_paused:
        sd.run_sd_line(gcode, "T1")                     # ACE A slot 2
    assert pr.is_paused
    before = len(gcode.responses)
    r.run("RESUME")                                     # stays paused until ACE A is back
    assert pr.is_paused and "vendor_resume" not in events, gcode.responses[before:]
    assert any("ACE A" in line for line in gcode.responses[before:]), gcode.responses[before:]
    assert not r.devices["C"].moves, "the new ACE was driven"
    assert r.obj.units["ace0"].record.device == uid_text(UID_A)


def test_one_cable_moved_gives_the_ace_to_its_unit_and_the_other_stays_disconnected(usb):
    """ace0's cable now reaches ACE B and B's own socket is empty: B is ace1's wherever it is. ace0
    has no ACE of its own attached and is never given B's identity."""
    r = usb()
    link_a, link_b = r.unplug("p1"), r.unplug("p2")
    assert r.wait(lambda: not r.connected("ace0") and not r.connected("ace1"))
    r.plug("p1", link_b, "SN1")
    try:
        r.run("OPENACE_RECOVER")
    except FakeCommandError:
        pass
    r.tick()
    assert r.wait(lambda: r.connected("ace1"), timeout=8), r.obj.units["ace1"].error
    assert r.obj.units["ace1"].candidate.device == link_b.path
    assert r.obj.units["ace0"].record.device == uid_text(UID_A)
    assert r.obj.store.unit_identity("ace0")["device"] == uid_text(UID_A)
    assert not r.connected("ace0")
    for line in r.said():                              # what a person reads is in labels
        if "ACE" in line:
            assert "ace0" not in line and "ace1" not in line, line
