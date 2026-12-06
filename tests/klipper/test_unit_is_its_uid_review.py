"""Unit-is-its-UID, code-review fixes (2026-12-06): each test failed before its fix."""
import pytest

from tests.klipper.fake_klippy import FakeCommandError
from tests.klipper.tool_helpers import define_tools, heads_of
from tests.klipper.test_unit_is_its_uid import UID_A, UID_C, UsbRig, ace_a_replaced_by_c_on_its_cable, uid_text, usb  # noqa: F401


def test_adopt_during_a_print_is_refused_before_anything_is_identified(usb, monkeypatch):
    """Finding 1: a console ADOPT mid-print must not stall the G-code queue identifying a port."""
    r = usb()
    ace_a_replaced_by_c_on_its_cable(r)
    monkeypatch.setattr(r.obj, "_job_active", lambda: True)
    probed = []
    monkeypatch.setattr(r.obj, "_identify_for_adoption", lambda *a: probed.append(a) or ("", None))
    with pytest.raises(FakeCommandError, match="job is active"):
        r.run("OPENACE_UNIT_ADOPT USB_SERIAL=SN1")
    assert not probed


def test_a_unit_without_a_uid_cannot_be_added_on_a_uid_units_connection(usb):
    """Finding 2: sharing a USB key is allowed only between units that both have a UID (or with the
    ACE being adopted, identified). Otherwise the UID-less unit would be refused forever at restart."""
    r = usb()
    with pytest.raises(FakeCommandError, match="same endpoint"):
        r.run("OPENACE_UNIT_ADD UNIT=ace5 USB_SERIAL=SN1")
    assert "ace5" not in r.obj.store.topology.units


THIRD = """
[openace_unit ace2]
generation: ace2
assist_mode: buffer
usb_serial: SN1
"""


def test_a_mixed_uid_and_uid_less_pair_on_one_connection_binds_the_uid_unit_first(usb):
    """Finding 2: at bind, a unit with a UID goes first; the UID-less one waits, never both refused."""
    r = usb()
    r.close()
    again = usb(extra_units=THIRD)                      # ace0 (UID A, saved) and ace2 (no UID) on SN1
    assert again.connected("ace0")
    assert again.obj.units["ace0"].record.device == uid_text(UID_A)
    assert not again.connected("ace2")


def test_the_recheck_waits_while_an_operation_runs(usb):
    """Finding 3: during OPENACE_RECOVER's reconnect the re-check must not take the port."""
    r = usb()
    r.lose_link("ace0")
    r.settle()
    r.obj.operation = "reconnecting ace0"
    try:
        r.obj._next_recheck = 0.0
        for entry in r.obj._ports.entries.values():
            entry["at"] = -1e9
        r.obj._recheck_ports(r.obj.reactor.monotonic())
        assert not r.obj._probes and not r.obj._handovers
    finally:
        r.obj.operation = None


def test_a_unit_whose_reopen_is_waiting_for_its_old_session_holds_its_port(usb, monkeypatch):
    """Finding 3: reopen() closes, then waits for the old session's threads; meanwhile its port is
    still that unit's, so no other opener may take it."""
    r = usb()
    unit = r.obj.units["ace0"]
    r.lose_link("ace0")
    seen = {}
    real = unit.await_termination

    def waiting():
        seen["busy"] = r.obj.runtime.port_key(unit.candidate) in r.obj._busy_ports()
        return real()
    monkeypatch.setattr(unit, "await_termination", waiting)
    unit.reopen(lambda ok, reason: None)
    assert seen["busy"] is True


def test_an_unbound_units_driver_obligation_survives_the_retry_that_reopens_it(usb):
    """Finding 4: a unit left unbound by a refusal keeps its old driver's stop obligations when the
    retry tick opens it again; they go to the coordinator before the new driver replaces the old."""
    r = usb()
    unit = r.obj.units["ace0"]
    link = r.unplug("p1")
    assert r.wait(lambda: not r.connected("ace0"))
    unit.driver._stop_obligations.add(0)               # held by the driver only, as after a lost move
    assert not r.obj.coordinator.stop_pending["ace0"]
    unit.status = "unbound"                            # as a refusal leaves it
    r.plug("p1", link, "SN1")
    r.tick()
    assert r.wait(lambda: r.connected("ace0"), timeout=6), unit.error
    assert r.obj.coordinator.stop_pending["ace0"], "the driver's obligation was dropped"


def test_a_probe_that_never_answers_is_abandoned_and_frees_its_port(usb, monkeypatch):
    """Finding 5: the reaper runs from the probe's start, not only from its answer."""
    r = usb()
    r.plug("p3", r.link_of("C"), "SN3")
    r.settle()
    candidate = [c for c in r.obj._candidate_cache().candidates if c.by_path.endswith("/p3")][0]
    runtime = r.obj.runtime
    real_open = runtime.UnitRuntime.open

    def silent(self, on_done, *args, **kwargs):
        if self.unit.id == "probe":
            return None                                 # never calls back
        return real_open(self, on_done, *args, **kwargs)
    monkeypatch.setattr(runtime.UnitRuntime, "open", silent)
    monkeypatch.setattr(runtime, "REOPEN_DEADLINE_S", 0.5)
    r.obj._probe_port(candidate)
    assert r.obj._probes
    assert r.wait(lambda: not r.obj._probes, timeout=3), "the port stays busy forever"


def test_a_handover_shuts_the_old_session_down_and_waits_for_it_before_opening(usb):
    """Finding 6: one unit never has two sessions, not even briefly."""
    r = usb()
    unit = r.obj.units["ace0"]
    r.lose_link("ace0")
    old = unit.session
    order = []
    lingering = {"left": 4}
    real_shutdown = old.shutdown

    def shutdown(reason):
        order.append("shutdown")
        return real_shutdown(reason)

    def pending():
        if "shutdown" not in order:
            return ""                                   # not asked to end yet: nothing pending
        if lingering["left"]:
            lingering["left"] -= 1
            order.append("still running")
            return "session still running"
        return ""
    old.shutdown, old.pending_termination = shutdown, pending
    real_open = unit.open

    def open_(*a, **k):
        order.append("open")
        return real_open(*a, **k)
    unit.open = open_
    r.settle()
    candidate = [c for c in r.obj._candidate_cache().candidates if c.by_path.endswith("/p1")][0]
    r.obj._hand_port("ace0", candidate, [])
    assert r.wait(lambda: "open" in order, timeout=4), order
    assert order.index("shutdown") < order.index("open"), order
    assert order.count("still running") == 4 and order[-1] == "open", order


def test_a_unit_registered_unplugged_with_routes_takes_the_first_uid_it_sees(usb):
    """Deviation 1, now marked at registration: ADOPT of an unplugged ACE with slots assigned is
    waiting for its first UID, saved as such, and takes the new ACE plugged in for it."""
    r = usb()
    r.run("OPENACE_UNIT_ADOPT USB_SERIAL=SN7 SLOTS=h1")
    assert r.obj.store.unit_identity("ace2").get("awaiting_uid") is True
    r.plug("p7", r.link_of("C"), "SN7")
    r.tick()
    assert r.wait(lambda: r.connected("ace2"), timeout=6), r.obj.units["ace2"].error
    assert r.obj.store.unit_identity("ace2")["device"] == uid_text(UID_C)
    assert not r.obj.store.unit_identity("ace2").get("awaiting_uid")


def test_a_unit_with_routes_whose_identity_save_failed_does_not_take_an_unknown_uid(usb):
    """Finding 7: an empty saved identity is not proof a unit never connected (a save may have failed);
    without the registration-time marker, a unit with routes and no UID takes nothing."""
    r = usb()
    unit = r.obj.units["ace1"]
    r.lose_link("ace1")
    define_tools(r.printer.lookup_object("gcode"), heads_of(r.obj), {"h1": [("ace1", 0)]})
    unit.record = r.module.runtime.IdentityRecord(None, None, None)      # nothing saved, no marker
    try:
        r.run("OPENACE_RECOVER")
    except FakeCommandError:
        pass
    assert r.wait(lambda: unit.status == "unbound", timeout=4)
    assert unit.record.device is None and not r.connected("ace1")


def test_a_duplicated_uid_stays_with_the_numerically_lower_unit(usb):
    """Finding 8: ace2 is lower than ace10, although "ace10" < "ace2" as text."""
    from types import SimpleNamespace
    r = usb()
    same = {"location": None, "adapter": None, "device": "uid:X"}
    store = SimpleNamespace(unit_identities={"ace10": same, "ace2": same},
                            unit_identity=lambda uid: dict(same),
                            topology=SimpleNamespace(units={"ace2": None, "ace10": None}))
    said = []
    host = SimpleNamespace(store=store, runtime=r.obj.runtime, _said_unidentified=set(),
                           gcode=SimpleNamespace(respond_info=said.append), _relabel=lambda t: t,
                           _unit_label=lambda uid: uid)
    identity_record = type(r.obj)._identity_record
    assert identity_record(host, "ace2").device == "uid:X"
    assert identity_record(host, "ace10").device is None


def test_a_unit_waiting_behind_another_on_one_connection_says_so_without_a_path(usb):
    """Finding 9: the status error is read on the screen: no tty path, no unit id."""
    r = usb()
    link_a, link_b = r.unplug("p1"), r.unplug("p2")
    assert r.wait(lambda: not r.connected("ace0") and not r.connected("ace1"))
    for uid in ("ace0", "ace1"):
        r.obj.units[uid].status = "unbound"
    r.plug("p1", link_a, "SN2")                         # ace0's socket, ace1's last cable serial
    r.tick()
    error = r.obj.units["ace1"].error
    assert error.startswith("waiting"), error
    assert "/dev/" not in error and "ace0" not in error and "ace1" not in error, error


def test_the_recheck_of_an_unadded_ace_does_not_warn_every_30_s(usb, caplog):
    r = usb()
    ace_a_replaced_by_c_on_its_cable(r)
    caplog.clear()
    for _ in range(2):
        r.tick(recheck=True)
        assert r.wait(lambda: not r.obj._probes, timeout=4)
    import logging
    assert not [rec for rec in caplog.records
                if rec.levelno >= logging.WARNING and "identification only" in rec.getMessage()]


def test_fixed_tty_adopting_the_new_ace_behind_an_absent_units_cable(usb):
    """Finding 10: on the printer the tty is the cable's and stays when the ACE behind it changes. The
    absent unit's stale candidate (that same tty) must not make the adoption's bind ambiguous."""
    r = usb()
    r.setup_map()
    r.swap_behind("p1", "C")                            # same tty, another ACE behind cable SN1
    assert r.wait(lambda: not r.connected("ace0"))
    r.tick()
    assert r.wait(lambda: r.obj.units["ace0"].status == "unbound" and not r.obj._probes, timeout=4), \
        r.obj.units["ace0"].status
    r.run("OPENACE_UNIT_ADOPT USB_SERIAL=SN1")
    assert r.obj.units["ace2"].status != "unbound", r.obj.units["ace2"].error   # opened at once
    assert r.wait(lambda: r.connected("ace2"), timeout=6), r.obj.units["ace2"].error
    assert r.obj.units["ace2"].record.device == uid_text(UID_C)
    assert r.obj.units["ace0"].record.device == uid_text(UID_A) and not r.connected("ace0")


def test_fixed_tty_ace_a_back_behind_its_cable_is_found(usb):
    r = usb()
    r.swap_behind("p1", "C")
    assert r.wait(lambda: not r.connected("ace0"))
    r.tick()
    assert r.wait(lambda: not r.obj._probes and r.obj.units["ace0"].status == "unbound", timeout=4)
    r.swap_behind("p1", "A")                            # no USB event at all
    r.tick(recheck=True)
    assert r.wait(lambda: r.connected("ace0"), timeout=6), r.obj.units["ace0"].error


def test_a_handover_whose_old_session_never_ends_stops_waiting_and_says_why(usb, monkeypatch):
    """Delta review L1: the handover's wait has a deadline. On expiry it stops polling, keeps the port
    busy while the old thread is alive (never two openers), and the unit's error says why."""
    r = usb()
    unit = r.obj.units["ace0"]
    r.lose_link("ace0")
    alive = {"yes": True}
    old = unit.session
    real_shutdown = old.shutdown
    old.shutdown = lambda reason: real_shutdown(reason)
    old.pending_termination = lambda: "session thread still running" if alive["yes"] else ""
    monkeypatch.setattr(r.obj.runtime, "JOIN_DEADLINE_S", 0.3)
    r.settle()
    candidate = [c for c in r.obj._candidate_cache().candidates if c.by_path.endswith("/p1")][0]
    key = r.obj.runtime.port_key(candidate)
    r.obj._hand_port("ace0", candidate, [])
    assert r.wait(lambda: not r.obj._handovers, timeout=3), "the handover waits forever"
    assert r.wait(lambda: r.obj._handover_timer is None, timeout=1), "still polling"
    assert "previous connection to ACE A has not ended" in unit.error, unit.error
    assert "ace0" not in unit.error and "/dev/" not in unit.error
    assert key in r.obj._busy_ports()                   # never a second opener over a live thread
    alive["yes"] = False
    r.tick()                                            # the next tick sees the thread gone
    assert key not in r.obj._stuck_ports
    assert "has not ended" not in unit.error, unit.error


def test_a_probe_whose_connection_never_ends_stops_polling_and_keeps_the_port_busy(usb, monkeypatch):
    r = usb()
    ace_a_replaced_by_c_on_its_cable(r)
    monkeypatch.setattr(r.obj.runtime, "JOIN_DEADLINE_S", 0.3)
    r.settle()
    candidate = [c for c in r.obj._candidate_cache().candidates if c.by_path.endswith("/p1")][0]
    key = r.obj.runtime.port_key(candidate)
    r.obj._probe_port(candidate)
    probe = r.obj._probes[key]
    alive = {"yes": True}
    real = probe.session.pending_termination
    probe.session.pending_termination = lambda: "probe thread still running" if alive["yes"] else real()
    assert r.wait(lambda: not r.obj._probes, timeout=4), "the probe is polled forever"
    assert r.wait(lambda: r.obj._handover_timer is None, timeout=1), "still polling"
    assert key in r.obj._busy_ports()
    assert "previous connection to ACE A has not ended" in r.obj.units["ace0"].error, r.obj.units["ace0"].error
    r.tick()                                            # the retry keeps saying why
    assert "previous connection to ACE A has not ended" in r.obj.units["ace0"].error, r.obj.units["ace0"].error
    alive["yes"] = False
    assert key not in r.obj._busy_ports()


def test_an_absent_unit_that_binds_nothing_keeps_no_stale_port_claim(usb):
    """Review of e1f9773: when nothing resolves, bind() leaves no candidate. Absent ACE A's stale port
    (the tty of the cable ACE C now sits behind) must not make A the "first" rival there, leaving C
    waiting on a port A can never open."""
    r = usb()
    r.swap_behind("p1", "C")
    assert r.wait(lambda: not r.connected("ace0"))
    r.tick()
    assert r.wait(lambda: r.obj.units["ace0"].status == "unbound" and not r.obj._probes, timeout=4)
    r.run("OPENACE_UNIT_ADOPT USB_SERIAL=SN1")
    assert r.wait(lambda: r.connected("ace2"), timeout=6), r.obj.units["ace2"].error
    r.tick()                                            # ace0 looks again and finds nothing
    assert r.obj.units["ace0"].candidate is None
    assert not r.obj.units["ace0"].port_present()
    ace2 = r.obj.units["ace2"]
    r.lose_link("ace2")                                 # a hub reset; its reopen's bind failed
    ace2.status = "unbound"
    r.tick()
    assert ace2.error != "waiting: another ACE is being identified on its USB connection", ace2.error
    assert r.wait(lambda: r.connected("ace2"), timeout=6), ace2.error


def _c_behind_a_cable_link_lost(r):
    """ACE C swapped in behind ACE A's cable (same tty); the lost link is noted, nothing reopened yet."""
    r.swap_behind("p1", "C")
    assert r.wait(lambda: not r.connected("ace0"))
    r.obj._note_link_losses()
    r.settle()
    key = [r.obj.runtime.port_key(c) for c in r.obj._candidate_cache().candidates
           if c.by_path.endswith("/p1")][0]
    assert r.obj._ports.uid(key) == uid_text(UID_A) and not r.obj._ports.confirmed(key)
    return key


def test_adopt_identifies_a_port_whose_entry_is_unconfirmed(usb):
    """Review of 1d9f388: an unconfirmed entry is the last UID seen, not what is attached now."""
    r = usb()
    key = _c_behind_a_cable_link_lost(r)
    r.obj._refresh_candidates(walk=True)
    row = [row for row in r.obj.unit_candidates if row["usb_path"].endswith("/p1")][0]
    assert row["uid"] is None                           # never published as if confirmed
    r.run("OPENACE_UNIT_ADOPT USB_SERIAL=SN1")
    assert r.obj.store.unit_identity("ace2")["device"] == uid_text(UID_C)
    assert r.obj._ports.uid(key) == uid_text(UID_C)


def test_adopt_after_the_unit_last_seen_there_was_removed_saves_the_attached_aces_uid(usb):
    """The unit whose UID the entry holds is gone, so nobody owns that UID: still not proof of what is
    behind the cable now."""
    from tests.emulator.ace2_device import Ace2Device
    r = usb()
    r.devices["D"] = Ace2Device(uid=(0xAAAAAAAA, 0xBBBBBBBB, 0xCCCCCCCC))
    r.plug("p3", r.link_of("C"), "SN3")
    r.settle()
    r.run("OPENACE_UNIT_ADOPT USB_SERIAL=SN3")
    assert r.wait(lambda: r.connected("ace2"), timeout=6), r.obj.units["ace2"].error
    r.swap_behind("p3", "D")                            # C gone; D behind the same cable
    assert r.wait(lambda: not r.connected("ace2"))
    r.obj._note_link_losses()
    r.run("OPENACE_UNIT_REMOVE UNIT=ace2 UNMAP=1")
    assert "ace2" not in r.obj.store.topology.units
    r.run("OPENACE_UNIT_ADOPT USB_SERIAL=SN3")
    adopted = [uid for uid in r.obj.store.topology.units if uid not in ("ace0", "ace1")][0]
    assert r.obj.store.unit_identity(adopted)["device"] == "uid:aaaaaaaabbbbbbbbcccccccc"


# ----------------------------------------------------------- follow-up (WM+): ui rows, ADOPT identifies


def test_ui_unit_rows_say_whether_a_unit_is_unidentified_and_why_it_is_not_connected(usb):
    import json
    r = usb()
    unit = r.obj.units["ace0"]
    unit.unidentified = True
    unit.error = "the previous connection to unit ace0 has not ended"
    rows = {row["id"]: row for row in r.obj._ui_content()["units"]}
    json.dumps(rows)
    assert rows["ace0"]["unidentified"] is True
    assert rows["ace0"]["error"] == "the previous connection to ACE A has not ended", rows["ace0"]["error"]
    assert rows["ace1"]["unidentified"] is False and rows["ace1"]["error"] is None


def test_adopt_identifies_the_port_even_when_the_table_names_a_new_ace(usb):
    """C was identified on a cable (no session open), then swapped for D before ADOPT: ADOPT
    identifies the port itself and never takes a UID from the table."""
    from tests.emulator.ace2_device import Ace2Device
    r = usb()
    r.devices["D"] = Ace2Device(uid=(0xAAAAAAAA, 0xBBBBBBBB, 0xCCCCCCCC))
    link = r.link_of("C")
    r.plug("p3", link, "SN3")
    r.settle()
    candidate = [c for c in r.obj._candidate_cache().candidates if c.by_path.endswith("/p3")][0]
    r.obj._probe_port(candidate)
    assert r.wait(lambda: not r.obj._probes, timeout=4)
    assert r.obj._ports.uid(r.obj.runtime.port_key(candidate)) == uid_text(UID_C)
    link.device = r.devices["D"]                        # no session open: nothing notices
    r.run("OPENACE_UNIT_ADOPT USB_SERIAL=SN3")
    assert r.obj.store.unit_identity("ace2")["device"] == "uid:aaaaaaaabbbbbbbbcccccccc"


def test_adopt_of_an_ace_that_never_answers_ends_within_twelve_seconds_and_adds_nothing(usb, monkeypatch):
    """The screen's request times out at 15 s: identification, waiting and reaping share one deadline."""
    r = usb()
    r.plug("p3", r.link_of("C"), "SN3")
    r.settle()
    runtime = r.obj.runtime
    real_open = runtime.UnitRuntime.open

    def silent(self, on_done, *args, **kwargs):
        if self.unit.id == "probe":
            return None
        return real_open(self, on_done, *args, **kwargs)
    monkeypatch.setattr(runtime.UnitRuntime, "open", silent)
    revision = r.obj.store.config_revision
    started = r.obj.reactor.monotonic()
    with pytest.raises(FakeCommandError, match="did not answer"):
        r.run("OPENACE_UNIT_ADOPT USB_SERIAL=SN3")
    assert r.obj.reactor.monotonic() - started < 12.0
    assert r.obj.store.config_revision == revision
    key = [r.obj.runtime.port_key(c) for c in r.obj._candidate_cache().candidates
           if c.by_path.endswith("/p3")][0]
    assert r.wait(lambda: key not in r.obj._busy_ports(), timeout=3), "the port stays busy"
