"""Two defects the ZR-Ultra found on the machine (on-device acceptance, 2026-09-17).

D1 -- **the re-plug had no way back.** One ACE 2 on `/dev/ttyACM0` identified cleanly; the operator
then unplugged and replugged the USB. Status said `connected: false` beside `status: "ready"`, and its
action said to check the cable and rerun `OPENACE_RECOVER` -- which runs head recovery only and never
touched the closed session. `UnitRuntime.renew()` could have reopened the link, but nothing
operator-facing reached it and `may_renew` refuses a unit that is not `ready` anyway, which is exactly
the state an unplugged unit is in. The unit stayed down until Klipper was restarted.

D2 -- **"no toolhead sensor" for four heads that all had one.** Every head had
`toolhead_sensor: filament_switch_sensor filament<n>` configured and hooked in event mode. Recovery
still reported `no toolhead sensor; candidates []` for all four, because one boolean was carrying three
separate facts: whether a sensor is configured, whether it can report presence, and whether its per-head
contract has been checked. Presence itself was only ever known from `note_filament_present` edges, so a
head that had not changed since start-up had no observation at all.

Both are reproduced here through the booted extra, against the emulated unit on a real pty, so what is
exercised is the path the operator was on.
"""
from tests.klipper.klipper_helpers import remembered
import dataclasses

import pytest

from openace.interfaces.printer import PrinterHead, PrinterHeads
from openace.model.loaded import Evidence, HeadLoad
from openace.model.topology import Destination
from tests.klipper.fake_klippy import FakeCommandError
from tests.klipper.test_full_extra import rig                          # noqa: F401  (pytest fixture)

UNQUALIFIED = "change_tool, park, unload_prep, purge, wipe, purge_units, heat_while_docked"


def _set_sensor(r, head, name):
    """Re-declare one head's `toolhead_sensor:`, the way a different printer.cfg would."""
    heads = r.obj.store.topology.heads
    heads[head] = dataclasses.replace(heads[head], toolhead_sensor=name)
    r.obj.printer_actions.heads = PrinterHeads(
        PrinterHead(h.id, h.extruder, h.extruder_index, h.toolhead_sensor)
        for h in heads.values())


def _present(r, head="h0", present=True):
    """Put filament at a head without an edge: the state a head is in after a restart."""
    name = {"h0": "filament_switch_sensor filament0", "h1": "filament_switch_sensor filament1"}[head]
    r.printer.lookup_object(name).runout_helper.filament_present = present
    r.obj.printer_actions._sensors[head] = None
    return name


def _unplug(r):
    """What the cable coming out looks like from inside: the session closes, the port stays there.

    The pty is still attached and `bind()` still resolves to it, which is the case the fix is about --
    openACE can reopen this itself, and before the fix nothing did.
    """
    unit = r.obj.units["ace0"]
    # The SESSION drops, which is what the port disappearing does. `UnitRuntime.status` is untouched by
    # it and stays on whatever the last open reported -- which is why status said "ready" beside
    # "connected: false" on the machine.
    unit.session.close("cable unplugged")
    r.wait(lambda: not unit.driver.snapshot().connected)
    assert not unit.driver.snapshot().connected
    return unit


# ------------------------------------------------------------------ D1: reopen on recover


def test_recover_reopens_a_unit_whose_session_closed_while_its_port_stayed_present(rig):
    """D1: the operator's documented next step has to be the one that works."""
    r = rig()
    unit = _unplug(r)
    before = unit.driver
    r.run("OPENACE_RECOVER")
    assert unit.driver is not before, "the reopen did not build a new driver"
    assert unit.driver.snapshot().connected, unit.error
    assert unit.status == "ready", unit.error
    assert r.obj.get_status(0.0)["devices"]["units"]["ace0"]["connected"] is True


def test_recover_can_be_scoped_to_one_unit(rig):
    r = rig()
    unit = _unplug(r)
    r.run("OPENACE_RECOVER UNIT=ace0")
    assert unit.driver.snapshot().connected, unit.error
    with pytest.raises(FakeCommandError) as excinfo:
        r.run("OPENACE_RECOVER UNIT=nosuch")
    assert "nosuch" in str(excinfo.value)


def test_the_coordinator_is_repointed_at_the_driver_the_reopen_built(rig):
    """Ruling 3: the C1 handoff completes BEFORE head recovery reconciles anything.

    Left pointing at the closed driver, the coordinator answers every question about the unit with
    "disconnected" -- and the reopen would have bought nothing.
    """
    r = rig()
    r.setup_map()
    _present(r)
    unit = _unplug(r)
    remembered(r.obj, 'h0', 'ace0', 0)
    r.run('OPENACE_RECOVER HEAD=h0')
    assert r.obj.coordinator.units["ace0"] is unit.view
    assert unit.view.driver is unit.driver
    assert r.obj.coordinator.units["ace0"].snapshot().connected


def test_a_reopen_that_finds_a_different_unit_adopts_it_and_keeps_the_head_record(rig):
    """AUD-05 A1: re-plugged through another cable or adapter (or another unit): openACE adopts what
    is attached, saves that identity and keeps what the head holds as history for its sensor to
    corroborate. Nothing to type, nothing refused."""
    r = rig()
    r.setup_map()
    _present(r)
    unit = _unplug(r)
    remembered(r.obj, 'h0', 'ace0', 0)
    unit.record.device = "a-different-unit"
    r.run("OPENACE_RECOVER")
    assert not unit.replaced_reason
    assert r.wait(lambda: unit.driver.snapshot().connected)
    assert unit.record.device != "a-different-unit"
    assert r.obj.store.unit_identity("ace0")["device"] == unit.record.device, "the adopted identity is saved"
    load = r.obj.store.loaded.get('h0')
    assert load.destination == Destination('h0', 'ace0', 0), load
    said = r.printer.lookup_object('gcode').responses
    assert any('ACE A' in m and 'adopted' in m for m in said), said[-5:]
    assert not any('OPENACE_UNIT_ACCEPT' in m or 'ace0' in m for m in said if 'adopted' in m)


def test_a_different_unit_does_not_confirm_the_previous_units_unconfirmed_stop(rig):
    """Review of AUD-05 A1: stop obligations are keyed by unit id. When another ACE answers as ace0, a
    stop the previous ACE never confirmed stays, with its critical alert: that ACE may still feed."""
    r = rig()
    r.setup_map()
    unit = _unplug(r)
    r.obj.coordinator._mark_stop_pending("ace0", "feed:lost", 0)
    unit.record.device = "a-different-unit"
    with pytest.raises(FakeCommandError, match="may still be feeding"):
        r.run("OPENACE_RECOVER")
    assert unit.driver.snapshot().connected
    assert r.obj.coordinator.stop_pending["ace0"]
    critical = [a for a in r.obj._alerts() if a["severity"] == "critical"]
    assert critical and "ACE A" in critical[0]["message"] and "ace0" not in critical[0]["message"]


def test_the_next_recover_after_the_alert_releases_the_previous_units_stop(rig):
    """The hold from a UID change never needs the old ACE back or a restart: the press after the
    critical alert is the person's word that the previous ACE is off."""
    r = rig()
    r.setup_map()
    unit = _unplug(r)
    r.obj.coordinator._mark_stop_pending("ace0", "feed:lost", 0)
    unit.record.device = "a-different-unit"
    with pytest.raises(FakeCommandError, match="may still be feeding"):
        r.run("OPENACE_RECOVER")
    assert [a for a in r.obj._alerts() if a["severity"] == "critical"]
    r.run("OPENACE_RECOVER")
    assert not r.obj.coordinator.stop_pending["ace0"]
    assert not [a for a in r.obj._alerts() if a["severity"] == "critical"]


def test_a_new_adapter_on_the_same_unit_confirms_its_stop_as_before(rig):
    r = rig()
    r.setup_map()
    unit = _unplug(r)
    r.obj.coordinator._mark_stop_pending("ace0", "feed:lost", 0)
    unit.record.adapter = "ANOTHER-ADAPTER"
    r.run("OPENACE_RECOVER")
    assert not r.obj.coordinator.stop_pending["ace0"]
    assert not [a for a in r.obj._alerts() if a["severity"] == "critical"]


def test_a_reopen_is_refused_while_the_previous_worker_is_still_alive(rig):
    """Ruling 1: two workers must never hold one port, so the guard is asked BEFORE a new session.

    The reopen waits for the previous session to terminate and refuses when it has not; the partner's
    `test_reopen_does_not_overlap_worker_inside_join_deadline` covers the same rule for a worker that
    is still INSIDE its deadline, which is the case this one originally got wrong.
    """
    r = rig()
    unit = _unplug(r)
    before = unit.driver

    class _StillRunning:
        session = 7

        @staticmethod
        def alive():
            return True

    session = unit.session
    with session._lock:
        _StillRunning.join_deadline = session._now() - 1.0     # alive PAST its deadline
        session._retiring.append(_StillRunning)
    assert session.pending_termination()
    r.run("OPENACE_RECOVER")
    assert unit.driver is before, "a second session was opened over a live worker"
    assert "will not open a second connection" in unit.error
    assert not unit.driver.snapshot().connected
    with session._lock:
        session._retiring.remove(_StillRunning)


def test_an_unresolved_stop_does_not_block_the_reconnect_and_is_confirmed_after_it(rig):
    """Ruling 2: the stop is the reason to reconnect, never a reason to refuse to.

    Order matters and is what this asserts: the link comes back first, then the outstanding stop is
    confirmed from a FRESH status sample taken across it, and only then are the reservations released.
    """
    r = rig()
    r.setup_map()
    _present(r)
    unit = _unplug(r)
    r.obj.coordinator._mark_stop_pending("ace0")
    r.obj.coordinator.operation_manager.add_unresolved("op-1", "ace0")
    remembered(r.obj, 'h0', 'ace0', 0)
    r.run('OPENACE_RECOVER HEAD=h0')
    assert unit.driver.snapshot().connected, unit.error
    assert not r.obj.coordinator.stop_pending.get("ace0")
    assert "op-1" not in r.obj.coordinator.operation_manager.unresolved_status()


def test_a_reopen_never_restores_loaded_state_verification(rig):
    """Ruling 1: a link coming back says nothing about what is in the slots or at the heads."""
    r = rig()
    r.setup_map()
    r.obj.store.loaded.set("h0", HeadLoad.loaded(Destination("h0", "ace0", 0), None,
                                                 Evidence.TOOLHEAD_SENSOR))
    _present(r)                                  # filament IS there; which spool it is, is not known
    unit = _unplug(r)
    r.obj.store.loaded.mark_unknown("h0")
    r.run("OPENACE_RECOVER")                         # AUD-05 A12: noted, not refused; P1 identifies it
    assert unit.driver.snapshot().connected, unit.error
    assert r.obj.store.loaded.get("h0").state == "unknown"


def test_selections_are_blocked_while_the_reconnect_runs(rig):
    """Ruling 2: the reconnect pumps the reactor, so a T<n> can arrive in the middle of one."""
    r = rig()
    r.setup_map()
    _unplug(r)
    seen = []
    original = r.obj.units["ace0"].reopen

    def reopen(on_done, claimed=None):
        with pytest.raises(FakeCommandError) as excinfo:
            r.run("OPENACE_SELECT TOOL=0")
        seen.append(str(excinfo.value))
        return original(on_done, claimed=claimed)
    r.obj.units["ace0"].reopen = reopen
    r.run("OPENACE_RECOVER")
    assert seen and "reconnecting ACE A" in seen[0]


def test_status_does_not_say_ready_while_the_unit_is_not_connected(rig):
    """Ruling 4: `ready` is a statement about a link, and it may not outlive one."""
    r = rig()
    _unplug(r)
    entry = r.obj.get_status(0.0)["devices"]["units"]["ace0"]
    assert entry["connected"] is False
    assert entry["status"] == "disconnected"
    assert "reopens" in entry["action"] and "OPENACE_" not in entry["action"]
    assert "check the cable" not in entry["action"]      # the port is attached; the cable is not it
    assert entry["port_present"] is True


# ------------------------------------------------------------------ D2: presence on demand


def _needs_confirmation(r, head="h0"):
    with pytest.raises(FakeCommandError) as excinfo:
        r.run("OPENACE_RECOVER HEAD=%s" % head)
    return str(excinfo.value)


def test_recovery_reads_presence_on_demand_when_no_edge_was_observed(rig):
    """D2, ruling 5: an absent edge is not an observation, and recovery may ask once.

    The event path is left exactly as it is -- it is the live source during operations -- so the head
    is put in the state the machine was in: hooked, qualified, and no edge since the adapter started.
    """
    r = rig()
    r.setup_map()
    r.obj.store.loaded.mark_unknown("h0")
    actions = r.obj.printer_actions
    assert actions.sensor_modes()["h0"] == "event"
    _present(r)                                      # filament is there, and no edge announced it
    assert actions.read_presence("h0") is True
    r.run("OPENACE_RECOVER HEAD=h0")                     # AUD-05 A12: noted, never a hold
    said = "\n".join(r.printer.lookup_object("gcode").responses[-5:])
    assert "no toolhead sensor" not in said
    assert "did not load" in said, said                  # RB-28: information, never a question


def test_a_qualified_sensor_still_records_an_empty_head_on_its_own(rig):
    """The promotion that IS allowed keeps working: a qualified sensor reading clear is evidence."""
    r = rig()
    r.setup_map()
    r.obj.store.loaded.mark_unknown("h0")
    _present(r, present=False)
    r.run("OPENACE_RECOVER HEAD=h0")
    load = r.obj.store.loaded.get("h0")
    assert load.state == "empty" and load.evidence == Evidence.TOOLHEAD_SENSOR


def test_a_head_with_no_configured_sensor_is_the_only_one_told_it_has_none(rig):
    r = rig()
    r.setup_map()
    _set_sensor(r, "h0", None)
    r.obj.store.loaded.mark_unknown("h0")
    message = _needs_confirmation(r)
    assert "no toolhead sensor is configured for this head" in message


def test_a_motion_sensor_is_never_presence_evidence(rig):
    """Ruling 6: `filament_motion_sensor` reports that filament MOVED, which is a different fact."""
    from tests.klipper.fake_klippy import FakeFilamentSwitchSensor
    r = rig()
    r.setup_map()
    r.printer.add_object("filament_motion_sensor filament0m", FakeFilamentSwitchSensor(True))
    _set_sensor(r, "h0", "filament_motion_sensor filament0m")
    r.obj.store.loaded.mark_unknown("h0")
    caps = r.obj.printer_actions.capabilities().heads["h0"]
    assert caps.sensor == "motion" and caps.toolhead_sensor is False
    assert r.obj.printer_actions.read_presence("h0") is None
    message = _needs_confirmation(r)
    assert "motion sensor" in message and "never presence evidence" in message


# ------------------------------------------------------------------ fix round 1 (partner findings)


def test_a_starter_that_has_not_published_its_worker_is_still_tracked(rig, monkeypatch):
    """Finding 1: the retired-worker list cannot see a starter thread until it publishes its worker.

    That window is not a sliver. `_start_session` spends up to the whole join deadline waiting for the
    PREVIOUS session's threads to drain before it publishes anything, and for all of it the starter is
    alive, untracked, and on its way to opening the port. A second `OPENACE_RECOVER` -- which is exactly
    what the operator is told to run after one times out -- would sail past the guard and open a second
    port on the unit.
    """
    import threading

    from openace.transport.session import SerialSession
    r = rig()
    unit = _unplug(r)
    r.obj.runtime.REOPEN_DEADLINE_S = 0.02
    gate = threading.Event()
    original = SerialSession._start_session

    def gated_start(self, attempt, on_ready):
        gate.wait(5)                                  # held BEFORE the worker is published
        return original(self, attempt, on_ready)
    monkeypatch.setattr(SerialSession, "_start_session", gated_start)
    try:
        r.run("OPENACE_RECOVER")                      # times out; the starter has published nothing
        assert "still opening the port" in unit.session.pending_termination()
        before = unit.driver
        r.run("OPENACE_RECOVER")                      # the second one must wait, then refuse
        assert unit.driver is before, "a second port was opened while an opener was still running"
        assert "will not open a second connection" in unit.error
    finally:
        gate.set()


def test_a_late_answer_from_an_abandoned_attempt_changes_nothing(rig, monkeypatch):
    """Finding 3: the abandoned attempt's own answer is rejected BEFORE any state change.

    Shutting the attempt's session down is what stops it connecting; the epoch is what stops an answer
    already on its way from being acted on. Both are needed, and this isolates the second: the driver's
    completion callback is held back, the reopen times out, and the callback is then fired by hand with
    a successful report -- the shape of a reply that was in flight when the deadline passed.
    """
    from openace.drivers.ace2 import Ace2Driver

    class Report:
        ok, reason, identity = True, "", None

    r = rig()
    unit = _unplug(r)
    r.obj.runtime.REOPEN_DEADLINE_S = 0.02
    held = []
    monkeypatch.setattr(Ace2Driver, "open", lambda self, on_done: held.append(on_done))
    r.run("OPENACE_RECOVER")
    assert held, "the reopen never reached the driver"
    assert unit.status == "failed" and "did not answer the reopen in time" in unit.error
    handed = []
    r.obj.coordinator.replace_unit = lambda uid, driver: handed.append(uid)
    held[0](Report())
    assert unit.status == "failed", "an abandoned attempt's late answer changed the unit's status"
    assert not handed, "an abandoned attempt's driver was handed to the coordinator"


def test_an_unreadable_qualified_sensor_says_so_instead_of_quoting_the_cache(rig):
    """Fix round 2: "could not be read" is not a reading, and the last edge is not a substitute.

    The partner's reproduction shows the head is not recorded; this shows what the operator is told
    instead. A question that repeated the start-up `False` would present a moment that has passed as
    the sensor's current answer, which is the failure recovery exists to prevent.
    """
    r = rig()
    r.setup_map()
    r.obj.store.loaded.mark_unknown("h0")
    assert r.obj.printer_actions._sensors["h0"] is False          # the start-up cache says clear
    r.obj.printer_actions.read_presence = lambda head: None       # and the sensor cannot be read now
    message = _needs_confirmation(r)
    assert "filament sensor cannot be read" in message                 # RB-28 P5: what to check
    assert "no toolhead sensor" not in message and "clear" not in message
    assert r.obj.store.loaded.get("h0").state == "unknown"


def test_an_unreadable_unqualified_sensor_reports_unavailable_never_stale_data(rig):
    """Fix round 2, the unqualified half: the observation is shown to the operator, so it must be CURRENT.

    An unqualified reading is never evidence, which is exactly why a stale one is so corrosive here: it
    is the only thing the operator has to act on, and nothing downstream would catch it being wrong.
    """
    r = rig(verified=UNQUALIFIED)
    r.setup_map()
    r.obj.store.loaded.mark_unknown("h0")
    _present(r)                                                   # cache primed, sensor now reads True
    r.obj.printer_actions._sensors["h0"] = True                   # an edge DID land, and is now stale
    r.obj.printer_actions.read_presence = lambda head: None
    message = _needs_confirmation(r)
    assert "cannot be read" in message or "could not be read" in message
    assert "reports filament present" not in message, "a stale edge was presented as the current reading"
    assert r.obj.store.loaded.get("h0").state == "unknown"
