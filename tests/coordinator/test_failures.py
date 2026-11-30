import pytest

from openace.interfaces.types import Event, EventKind, OpResult, SlotSnapshot, UnitSnapshot
from openace.model.topology import Destination
from openace.model.loaded import Evidence, FilamentIdentity, HeadLoad


def test_feed_bound_reached_before_sensor_is_failure(rig):
    rig["unit"].filament_reaches_head_at_mm[0] = 5000
    out = rig["coord"].select_tool(0)
    assert not out.ok and out.stage == "feed" and "before the inlet sensor" in out.reason
    assert rig["loaded"].get("h0").state == "unknown"
    assert rig["unit"].snapshot().slots[0].motion == "idle"
    assert rig["coord"].operation_manager.reservations.held_by(out.op_id) == []      # stop confirmed -> released


def test_persisted_empty_not_verified_is_not_fed_into(rig):
    """A head demoted to Evidence.PERSISTED 'empty' (e.g. after a restart) is a historical observation,
    not verified current state; feeding into it without reconciliation must be refused (spec section 1)."""
    coord, loaded, unit = rig["coord"], rig["loaded"], rig["unit"]
    assert coord.select_tool(0).ok
    loaded.set("h0", HeadLoad.empty(Evidence.PERSISTED))
    calls_before = len(unit.calls)
    out = coord.select_tool(0)
    assert not out.ok
    assert out.stage == "unload"
    assert "OPENACE_RECOVER HEAD=h0" in out.reason
    assert unit.calls[calls_before:] == []          # no feed (or any other) call was issued on the unit


def test_unit_fault_during_feed_aborts(rig):
    rig["unit"].set_fault(0, "stuck_error")
    out = rig["coord"].select_tool(0)
    assert not out.ok and out.stage == "feed"
    assert "stuck_error" in out.reason and "stuck_error" in rig["coord"].last_error


def test_rejected_stop_keeps_reservation(rig, monkeypatch):
    unit, coord = rig["unit"], rig["coord"]
    rig["unit"].filament_reaches_head_at_mm[0] = 5000
    from openace.interfaces.types import OpResult
    monkeypatch.setattr(unit, "stop", lambda slot, op: OpResult(False, op, "nak"))
    out = coord.select_tool(0)
    assert not out.ok
    assert coord.stop_pending.get("ace0") is True
    assert "unit:ace0" in coord.operation_manager.reservations.held_by(out.op_id)


def test_disconnect_mid_feed_keeps_reservation_until_confirmed_stop(rig):
    clock, unit, coord = rig["clock"], rig["unit"], rig["coord"]
    clock.schedule(clock.now() + 4.0, unit.disconnect)
    out = coord.select_tool(0)
    assert not out.ok
    assert rig["loaded"].get("h0").state == "unknown"
    assert coord.stop_pending.get("ace0") is True
    assert "unit:ace0" in coord.operation_manager.reservations.held_by(out.op_id)
    report = coord.recover("h0")
    assert not report.ok and "disconnected" in report.questions[0]
    unit.reconnect()
    report = coord.recover("h0")
    assert coord.stop_pending.get("ace0") is False
    assert coord.operation_manager.reservations.held_by(out.op_id) == []


def test_stale_completion_from_previous_session_is_ignored_by_the_flow(rig):
    clock, unit, coord = rig["clock"], rig["unit"], rig["coord"]
    rig["unit"].filament_reaches_head_at_mm[0] = 5000            # sensor never fires -> flow waits on motion
    def inject_stale():
        # first select_tool call in this coordinator is op "select-1"; its feed sub-op is "select-1:edge:0"
        coord.scheduler.deliver(Event(EventKind.MOTION_DONE, "ace0", session=0, seq=9999,
                                      op_id="select-1:edge:0", data={"slot": 0}))
    clock.schedule(clock.now() + 5.0, inject_stale)
    out = coord.select_tool(0)
    assert not out.ok and out.stage == "feed"
    assert "distance budget exhausted" in out.reason
    # The stale first-attempt event did not start the second attempt early: both entire simulated
    # motion durations (1000/100 + 200/100 seconds) elapsed in addition to printer setup.
    assert clock.now() >= 12.0
    assert [a["reason"] for a in coord.edge_feed_status["attempts"]] == ["motion_done", "motion_done"]


def test_sync_callback_during_command_is_not_lost(rig, monkeypatch):
    """A unit that emits MOTION_DONE synchronously inside feed() must still complete the flow."""
    unit, coord = rig["unit"], rig["coord"]
    rig["printer"].set_sensor("h0", False)
    real_feed = unit.feed
    def instant_feed(slot, length, timeout, op):
        r = real_feed(slot, length, timeout, op)
        rig["printer"].set_sensor("h0", True)          # sensor fires before feed() returns
        return r
    monkeypatch.setattr(unit, "feed", instant_feed)
    assert coord.select_tool(0).ok


def test_slot_removed_mid_operation_aborts(rig):
    clock, unit, coord = rig["clock"], rig["unit"], rig["coord"]
    clock.schedule(clock.now() + 4.0, lambda: unit.remove(0))
    out = coord.select_tool(0)
    assert not out.ok and rig["loaded"].get("h0").state == "unknown"


def test_failed_head_selection_reports_promptly_not_after_timeout(rig):
    """_printer_event must also match ACTION_FAILED (as _action does): a failed select_head should fail
    at the select_head stage promptly, not stall out the 60s select_timeout_s."""
    coord, clock, printer = rig["coord"], rig["clock"], rig["printer"]
    printer.fail_next("select_head")
    t0 = clock.now()
    out = coord.select_tool(2)                            # T2 -> h1 <- ace0:2, a cross-head selection
    assert not out.ok and out.stage == "select_head"
    assert clock.now() - t0 < 5.0


def test_slot_removal_keeps_the_identity_for_the_refill(rig):
    """Operator (2026-09-20): a spool pulled and replaced MID-PRINT is assumed to be the same
    material, so the identity stays (a paused print resumes without re-declaring it) and the lane
    keeps publishing it; an RFID identification on insertion overrides it. Since 2026-11-27 the
    same holds outside a print: an emptied slot keeps its details until a read or an edit replaces them."""
    from openace.model.lane_data import project_lane_data
    unit, coord = rig["unit"], rig["coord"]
    unit.remove(1)
    unit.insert(1, FilamentIdentity("PETG", "#00FF00", 240, 80, source="rfid"))
    assert coord.identities["ace0:1"].material == "PETG"
    unit.remove(1)                                        # idle: kept too (owner, 2026-11-27)
    assert coord.identities["ace0:1"].material == "PETG"
    unit.insert(1, FilamentIdentity("PETG", "#00FF00", 240, 80, source="rfid"))
    coord.config.job_active = lambda: True                # a print exists (printing or paused)
    coord.config.print_active = lambda: False             # ... even while it is paused
    unit.remove(1)                                        # mid-print: kept
    assert coord.identities["ace0:1"].material == "PETG"
    lanes = project_lane_data(rig["default"], rig["topo"], coord.identities)
    row = lanes["openace_tool_1"]
    assert row["lane"] == "1" and row["material"] == "PETG"
    unit.insert(1, FilamentIdentity("ABS", "#FF0000", 250, 100, source="rfid"))
    assert coord.identities["ace0:1"].material == "ABS"


def test_insertion_updates_identity_but_never_loads(rig):
    unit, coord = rig["unit"], rig["coord"]
    unit.remove(1)
    unit.insert(1, FilamentIdentity("PETG", "#00FF00", 240, 80, source="rfid"))
    assert coord.identities["ace0:1"].material == "PETG"
    assert rig["loaded"].get("h0").state == "empty"
    assert unit.snapshot().slots[1].motion == "idle"


def test_recover_trusts_a_persisted_load_only_when_the_sensor_corroborates_it(rig):
    """Operator (2026-09-20): a load verified before a restart whose qualified inlet still reads
    present is still that load; with the sensor clear the persisted record is dropped instead."""
    coord, printer, loaded = rig["coord"], rig["printer"], rig["loaded"]
    coord.select_tool(0)
    loaded.demote_to_persisted()
    report = coord.recover("h0")
    assert report.ok and loaded.get("h0").verified
    assert loaded.get("h0").destination == Destination("h0", "ace0", 0)
    assert loaded.get("h0").evidence is Evidence.TOOLHEAD_SENSOR
    loaded.demote_to_persisted()
    printer.set_sensor("h0", False)
    report = coord.recover("h0")
    assert report.ok and loaded.get("h0").state == "empty"


def test_recover_still_asks_when_a_persisted_record_says_empty_but_filament_is_present(rig):
    coord, printer, loaded = rig["coord"], rig["printer"], rig["loaded"]
    loaded.mark_unknown("h0"); printer.set_sensor("h0", True)
    report = coord.recover("h0")
    assert not report.ok and "OPENACE_RECOVER HEAD=h0 UNIT=ace0 SLOT=" in report.questions[0]
    report = coord.recover("h0", confirm=Destination("h0", "ace0", 0))
    assert report.ok and loaded.get("h0").verified and loaded.get("h0").evidence is Evidence.USER_CONFIRMED


def test_recover_rejects_confirmation_of_empty_slot_or_wrong_head(rig):
    coord, printer, loaded, unit = rig["coord"], rig["printer"], rig["loaded"], rig["unit"]
    loaded.mark_unknown("h0"); printer.set_sensor("h0", True)
    unit.remove(1)
    report = coord.recover("h0", confirm=Destination("h0", "ace0", 1))
    assert not report.ok and "is empty" in report.questions[0]
    report = coord.recover("h0", confirm=Destination("h1", "ace0", 2))
    assert not report.ok and "not a destination of h0" in report.questions[0]
    assert loaded.get("h0").state == "unknown"


def test_multi_unit_abort_releases_only_when_every_unit_confirms(rig2, monkeypatch):
    coord, units, clock = rig2["coord"], rig2["units"], rig2["clock"]
    assert coord.select_tool(2).ok                                   # h1 <- ace0:2
    ace1 = units["ace1"]
    real_feed = ace1.feed
    def feed_then_drop(slot, length, timeout, op):
        r = real_feed(slot, length, timeout, op)
        clock.schedule(clock.now() + 0.5, ace1.disconnect)           # ace1 drops 0.5 s into ITS feed (after ace0's retract)
        return r
    monkeypatch.setattr(ace1, "feed", feed_then_drop)
    out = coord.select_tool(4)                                       # swap to ace1:0 -> retract on ace0, then feed on ace1
    assert not out.ok
    assert coord.stop_pending.get("ace1") is True
    held = coord.operation_manager.reservations.held_by(out.op_id)
    assert "unit:ace0" in held and "unit:ace1" in held               # ace0 confirmed, but the op stays reserved
    units["ace1"].reconnect()
    report = coord.recover("h1")
    assert coord.operation_manager.reservations.held_by(out.op_id) == []
    assert coord.stop_pending.get("ace1") is False


def test_completed_operation_is_not_tracked_anymore(rig):
    coord, unit, loaded = rig["coord"], rig["unit"], rig["loaded"]
    assert coord.select_tool(0).ok
    assert coord.select_tool(1).ok                                   # now loaded from slot 1; slot 0 unused
    unit.remove(0)                                                   # removing an unused slot must not abort anything
    assert loaded.get("h0").state == "loaded" and loaded.get("h0").destination == Destination("h0", "ace0", 1)
    assert coord.last_error is None or "removed mid-operation" not in coord.last_error


def test_stale_printer_session_sensor_event_does_not_complete_feed(rig):
    coord, clock, printer = rig["coord"], rig["clock"], rig["printer"]
    rig["unit"].filament_reaches_head_at_mm[0] = 5000                # real sensor never fires
    def inject():
        coord.scheduler.deliver(Event(EventKind.SENSOR_CHANGED, "printer", session=0, seq=99999, op_id=None,
                                      data={"head": "h0", "present": True}))
    clock.schedule(clock.now() + 5.0, inject)
    out = coord.select_tool(0)
    assert not out.ok and out.stage == "feed"
    assert rig["loaded"].get("h0").state == "unknown"


def test_old_assist_timer_cannot_stop_a_later_operation(rig):
    coord, clock, unit = rig["coord"], rig["clock"], rig["unit"]
    coord.config.assist_max_s = 20.0
    assert coord.select_tool(0).ok                                   # schedules an assist-expire at ~+20 s
    assert coord.select_tool(1).ok
    assert coord.select_tool(0).ok                                   # slot 0 assisted again by a NEW operation
    calls_before = len(unit.calls)
    unit.assist(0, True, "manual", purpose="regulated_pull")                                   # simulate assistance owned by someone else
    clock.advance(30.0)                                              # the first operation's timer fires now
    assert unit.snapshot().slots[0].motion == "assisting"            # not stopped by the stale timer
    assert not any(c[0] == "assist_off" and c[2].startswith("select-1:") for c in unit.calls[calls_before:])


def test_rejected_first_stop_then_confirmed_abort_clears_stop_pending(rig, monkeypatch):
    from openace.interfaces.types import OpResult
    unit, coord = rig["unit"], rig["coord"]
    real_stop = unit.stop
    state = {"n": 0}
    def flaky_stop(slot, op):
        state["n"] += 1
        if state["n"] == 1:
            return OpResult(False, op, "nak")                        # the flow's own post-sensor stop is rejected
        return real_stop(slot, op)                                   # abort's stop succeeds and is confirmed
    monkeypatch.setattr(unit, "stop", flaky_stop)
    out = coord.select_tool(0)
    assert not out.ok
    assert coord.operation_manager.reservations.held_by(out.op_id) == []
    assert coord.stop_pending.get("ace0") is False                   # no outstanding obligation remains
    assert coord.operation_manager.unresolved_status() == {}


def test_assist_expiry_unconfirmed_keeps_reservations(rig, monkeypatch):
    """assist-off AND stop both accept without stopping while assisting: expiry cannot confirm, abort cannot either."""
    from openace.interfaces.types import OpResult
    unit, coord = rig["unit"], rig["coord"]
    coord.config.assist_max_s = 0.2                                  # expires during finish_load (1 s)
    def assist(slot, on, op, **_kw):
        if on:
            unit._motion[slot] = "assisting"
        return OpResult(True, op)                                    # off: accepted, but motion stays "assisting"
    real_stop = unit.stop
    def stop(slot, op):
        if unit._motion[slot] == "assisting":
            return OpResult(True, op)                                # accepted, no effect while assisting
        return real_stop(slot, op)
    monkeypatch.setattr(unit, "assist", assist)
    monkeypatch.setattr(unit, "stop", stop)
    out = coord.select_tool(0)
    assert not out.ok and out.stage == "finish_load" and "did not stop" in out.reason
    assert coord.stop_pending.get("ace0") is True
    assert "unit:ace0" in coord.operation_manager.reservations.held_by(out.op_id)
    assert rig["loaded"].get("h0").state == "unknown"


def test_assist_expiry_confirmed_by_abort_releases_reservations(rig, monkeypatch):
    """assist-off accepts without stopping, but a plain stop works: expiry fails the selection, abort confirms the stop."""
    from openace.interfaces.types import OpResult
    unit, coord = rig["unit"], rig["coord"]
    coord.config.assist_max_s = 0.2
    def assist(slot, on, op, **_kw):
        if on:
            unit._motion[slot] = "assisting"
        return OpResult(True, op)
    monkeypatch.setattr(unit, "assist", assist)
    out = coord.select_tool(0)
    assert not out.ok and out.stage == "finish_load"
    assert coord.stop_pending.get("ace0") is False
    assert coord.operation_manager.reservations.held_by(out.op_id) == []
    assert rig["loaded"].get("h0").state == "unknown"


def test_recover_rejects_confirm_of_disconnected_unit(rig2):
    coord, printer, loaded, units = rig2["coord"], rig2["printer"], rig2["loaded"], rig2["units"]
    loaded.mark_unknown("h1"); printer.set_sensor("h1", True)
    units["ace1"].disconnect()
    report = coord.recover("h1", confirm=Destination("h1", "ace1", 0))
    assert not report.ok and "disconnected" in report.questions[0]
    assert loaded.get("h1").state == "unknown"


def test_recover_without_sensor_is_explicitly_unverified(rig2):
    from openace.interfaces.types import HeadCapabilities
    coord, loaded = rig2["coord"], rig2["loaded"]
    caps = coord.printer.capabilities().heads
    caps["h1"] = HeadCapabilities(False, True, True, 0.4)          # h1 has no sensor in this scenario
    loaded.mark_unknown("h1")
    report = coord.recover("h1")
    assert not report.ok
    report = coord.recover("h1", confirm=Destination("h1", "ace0", 2))
    assert report.ok and loaded.get("h1").evidence is Evidence.USER_CONFIRMED and loaded.get("h1").verified
    # The wording names WHICH of the four sensor cases this is (D2, ruling 6): a head with nothing
    # configured is the only one told it has no toolhead sensor.
    assert any("no toolhead sensor is configured for this head" in a and "unverified by hardware" in a
               for a in report.applied)
    loaded.demote_to_persisted()
    assert not loaded.get("h1").verified                             # a restart always re-demotes it


def test_recover_attempts_stop_on_every_slot(rig, monkeypatch):
    """recover()'s per-unit stop pass must not short-circuit: every slot gets its own stop command."""
    clock, unit, coord = rig["clock"], rig["unit"], rig["coord"]
    clock.schedule(clock.now() + 4.0, unit.disconnect)
    coord.select_tool(0)
    unit.reconnect()
    assert coord.stop_pending.get("ace0") is True
    real_stop = unit.stop
    def stop(slot, op):
        if slot == 0:
            unit.calls.append(("stop", slot, op))        # record the attempt like the real method does
            return OpResult(False, op, "nak")
        return real_stop(slot, op)
    monkeypatch.setattr(unit, "stop", stop)
    calls_before = len(unit.calls)
    report = coord.recover("h0")
    stopped_slots = {c[1] for c in unit.calls[calls_before:] if c[0] == "stop"}
    assert stopped_slots == {0, 1, 2, 3}          # every slot 0..3 was commanded, not just slot 0
    assert not report.ok
    assert coord.stop_pending.get("ace0") is True


def test_recover_keeps_stop_pending_after_failed_confirmation(rig, monkeypatch):
    """A failed recover() stop confirmation must not be reconciled away when no op currently tracks it as unresolved."""
    clock, unit, coord = rig["clock"], rig["unit"], rig["coord"]
    clock.schedule(clock.now() + 4.0, unit.disconnect)
    coord.select_tool(0)
    unit.reconnect()
    monkeypatch.setattr(unit, "stop", lambda slot, op: OpResult(False, op, "nak"))
    report = coord.recover("h0")
    assert not report.ok
    assert any("could not confirm stop" in q for q in report.questions)
    assert coord.stop_pending.get("ace0") is True


def test_abort_invalidates_assist_tokens(rig, monkeypatch):
    """A failure after feed-assist is on must clear the op's assist token so the old timer is inert."""
    unit, coord, printer = rig["unit"], rig["coord"], rig["printer"]
    def boom(head, purge_mm3, op_id):
        raise RuntimeError("printer exploded during finish_load")
    monkeypatch.setattr(printer, "finish_load", boom)
    with pytest.raises(RuntimeError):
        coord.select_tool(0)
    assert ("ace0", 0) not in coord.operation_manager.assist_tokens_status()
    calls_before = len(unit.calls)
    coord.clock.advance(coord.config.assist_max_s + 1.0)
    assert not any(c[0] == "assist_off" and c[2].endswith(":assist_expire") for c in unit.calls[calls_before:])


def test_assist_expire_ignores_stale_token_ownership(rig):
    """_assist_expire must no-op when a later operation now owns the (unit, slot) token."""
    coord, unit = rig["coord"], rig["unit"]
    coord.operation_manager.set_assist_token("ace0", 0, "select-99")
    calls_before = len(unit.calls)
    coord._assist_expire(("ace0", 0, "select-1"))
    assert coord.operation_manager.assist_tokens_status()[("ace0", 0)] == "select-99"          # untouched
    assert len(unit.calls) == calls_before                            # no stop/assist call issued


def test_recover_reports_could_not_confirm_stop_when_all_slots_nak(rig, monkeypatch):
    clock, unit, coord = rig["clock"], rig["unit"], rig["coord"]
    clock.schedule(clock.now() + 4.0, unit.disconnect)
    coord.select_tool(0)
    unit.reconnect()
    monkeypatch.setattr(unit, "stop", lambda slot, op: OpResult(False, op, "nak"))
    report = coord.recover("h0")
    assert not report.ok
    assert any("could not confirm stop" in q for q in report.questions)


def test_recover_rejects_confirm_of_unwired_slot(rig):
    coord = rig["coord"]
    report = coord.recover("h0", confirm=Destination("h0", "ace0", 3))     # ace0:3 feeds h1, not h0
    assert not report.ok
    assert "not a destination" in report.questions[0]


def test_recover_rejects_confirm_when_sensor_shows_empty(rig):
    coord, printer, loaded = rig["coord"], rig["printer"], rig["loaded"]
    loaded.mark_unknown("h0")
    printer.set_sensor("h0", False)
    report = coord.recover("h0", confirm=Destination("h0", "ace0", 0))
    assert not report.ok
    assert "sensor shows no filament" in report.questions[0]
    assert loaded.get("h0").state == "unknown"


def test_recover_reports_disconnected_unit_for_verified_load(rig):
    """A head's recorded destination unit found disconnected (without a live CONNECTION_LOST event
    having already reset it, e.g. discovered at startup) must be reported, not silently reinterpreted."""
    coord, unit, loaded = rig["coord"], rig["unit"], rig["loaded"]
    assert coord.select_tool(0).ok
    unit._connected = False           # simulate "found disconnected" without emitting CONNECTION_LOST
    before = loaded.get("h0")
    report = coord.recover("h0")
    assert not report.ok
    assert "disconnected" in report.questions[0]
    assert loaded.get("h0") == before


def test_abort_confirms_assist_off_when_still_assisting(rig, monkeypatch):
    """abort's second stop leg (assist-off) fires when the tracked slot is still reported assisting
    after the plain stop is confirmed."""
    unit, coord = rig["unit"], rig["coord"]
    assert coord.select_tool(0).ok
    op = "abort-test-1"
    coord.operation_manager.track_slot(op, "ace0", 0)
    real_snapshot = unit.snapshot

    def snapshot():
        # A unit that still reports assisting after its plain stop was confirmed -- until THIS abort
        # issues assist-off. Keyed on the call, not on a snapshot-call count: how many snapshots an
        # abort takes is an implementation detail, and this test is about the assist-off leg. The
        # op-id prefix matters, because the successful selection above already issued its own
        # assist-off.
        snap = real_snapshot()
        if any(c[0] == "assist_off" and c[2].startswith(op) for c in unit.calls):
            return snap
        slots = list(snap.slots)
        s = slots[0]
        slots[0] = SlotSnapshot(s.index, s.present, s.has_identity, "assisting", s.identity)
        return UnitSnapshot(snap.unit, snap.session, snap.seq, snap.connected, slots, snap.fault)
    monkeypatch.setattr(unit, "snapshot", snapshot)
    coord.abort(op, "test: confirm assist-off leg")
    assert any(c[0] == "assist_off" and c[2] == op + ":abort_assist_off" for c in unit.calls)


# ------------------------------------------------- Fix round 1 (review I4): three coordinator abort
# contracts with no test anywhere in the tree -- neither here nor in the Task 6 integration suite.
# Direct, cheap, mutation-targeted unit tests rather than relying on an integration path that could
# happen to exercise them as a side effect.


def test_owns_matches_by_equality_or_a_colon_boundary_never_by_a_bare_prefix(rig):
    """R46: `op-1` must not match `op-10` -- a cancel (or an abort) that takes the wrong operation's
    work away is worse than one that takes none. Fails if `_owns` is loosened to a bare
    `op_id.startswith(op)`."""
    coord = rig["coord"]
    coord.operation_manager.request_abort("stop", {"op-1"})
    assert coord._owns("op-1")
    assert coord._owns("op-1:feed")
    assert not coord._owns("op-10")
    assert not coord._owns("op-10:feed")
    assert not coord._owns("op-2")


def test_aborting_is_scoped_to_the_named_operation(rig):
    """R37: the aborted operation's own stop confirmation and any later recovery must still be able to
    wait for evidence, so `_aborting(op_id)` must say no for an operation the abort does not name."""
    coord = rig["coord"]
    coord.operation_manager.request_abort("stop", {"op-1"})
    assert coord._aborting("op-1") == "stop"
    assert coord._aborting("op-1:feed") == "stop"
    assert coord._aborting("op-2") == ""
    assert coord._aborting() == "stop"          # unscoped: any pending abort counts


def test_settle_cancels_a_waiter_as_soon_as_its_operation_is_aborting(rig):
    """R28: `_settle`'s wait loop checks the abort flag on every iteration, not only before or after --
    so a waiter that would otherwise sit out its full timeout is cut short immediately. Uses a real
    (short) timeout rather than one long enough to hang the suite if the check is missing: without the
    check the loop still terminates, just via the scheduler's own timeout instead of a cancel, which is
    exactly the distinction this test is pinning."""
    coord, clock = rig["coord"], rig["clock"]
    w = coord.scheduler.wait_for(lambda e: False, 0.5, "op-1:phase")
    coord.operation_manager.request_abort("stop", {"op-1"})
    pumps = []

    def pump():
        pumps.append(1)
        clock.advance(0.05)
    coord.config.pump = pump
    coord._settle(w)
    assert w.result == "cancelled"
    assert pumps == []                          # cut short before a single pump; nothing was waited out


def test_an_abort_with_nothing_in_flight_does_not_latch(rig):
    """I6: `_finish_abort` only runs when an aborted operation reaches its terminal state.

    With no operation running, the computed scope is empty, so nothing would ever clear the flag
    except the next selection. In between, the printer adapter's unscoped `abort_check` refuses every
    action it is asked to run and status reports an abort in progress when none is.
    """
    coord = rig["coord"]
    coord.request_abort("a stray abort")
    assert coord.operation_manager.abort_reason() == ""
    assert coord.operation_manager.aborting_operations() == ()
    assert coord._aborting() == ""
    assert not coord.has_aborting_operations()
    # It still latches when there IS something to reach.
    coord.operation_manager.ensure("op-9", "h0")
    coord.request_abort("a real abort")
    assert coord.operation_manager.abort_reason() == "a real abort" and coord._owns("op-9")


def test_only_a_unit_the_swap_uses_is_named_as_the_lost_link(rig2):
    """Review of 8ae1469: with two units, any unit being off was recorded as why the swap paused, which
    would hold Resume back until an unrelated unit was plugged in. h0 is fed only by ace0; ace1 feeds h1."""
    coord, units = rig2["coord"], rig2["units"]
    units["ace1"].disconnect()
    coord._pause(0, Destination("h0", "ace0", 0), "load", "feed stalled")
    assert "unit_lost" not in coord.paused
    coord.paused = None
    coord._pause(4, Destination("h1", "ace1", 0), "load", "link lost")
    assert coord.paused["unit_lost"] == "ace1"
    coord.paused = None
    # ace1 feeds h1, so it may hold the outgoing filament of a swap on h1 that loads from ace0
    coord._pause(2, Destination("h1", "ace0", 2), "unload", "reverse failed")
    assert coord.paused["unit_lost"] == "ace1"


def test_a_change_the_person_stopped_is_recorded_as_stopped_not_as_what_it_was_doing(rig):
    """Hardware, 2026-11-28: for five seconds after Stop the screen read "Head 2 could not unload the
    filament from A2: it is still at the head". The pause record is worded as a stop from the start."""
    coord = rig["coord"]
    coord.operator_stop = True
    coord._pause(1, Destination("h0", "ace0", 1), "unload", "inlet did not provide a fresh clear edge")
    assert coord.paused["stage"] == "stopped"
    assert coord.paused["reason"].startswith("The filament change was stopped.")
    coord.paused = None
    coord.operator_stop = False
    coord._pause(1, Destination("h0", "ace0", 1), "unload", "inlet did not provide a fresh clear edge")
    assert coord.paused["stage"] == "unload"


def test_a_pause_pressed_during_a_change_is_worded_as_a_pause(rig):
    """Owner, 2026-11-28: "pause during filament change should pause as soon as reasonably possible as
    long as it doesn't leave things in a broken state." It is the same stop as PAUSE during a redo; the
    record says paused, not stopped."""
    coord = rig["coord"]
    coord.operator_stop = "pause"
    coord._pause(1, Destination("h0", "ace0", 1), "unload", "inlet did not provide a fresh clear edge")
    assert coord.paused["stage"] == "stopped"
    assert coord.paused["reason"].startswith("Paused during a filament change.")
