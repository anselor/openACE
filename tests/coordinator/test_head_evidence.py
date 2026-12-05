"""Track 1 stage 5: I6 (a verified commit requires current head evidence, N1) and I7 (recovery does
not accept contradictory evidence, N2/M7 and "unknown laundering"), spec 01-track1.md.

I6: the inlet is read fresh after `finish_load`; the arrival edge earlier in the load is not current
evidence. A clear or unreadable inlet leaves the head `continuity_unestablished(source)` -- an unknown
the coordinator holds on purpose, carrying the source it came from -- and the selection fails. A
presence that returns later does not upgrade it.

I7, as amended by the operator decision of 2026-10-04 ("trust the head sensor"): a qualified sensor's
presence reading is trusted. A clear reading records the head empty whatever the record said -- a
verified or restored load, or an unknown held on purpose. An unreadable sensor is not a reading and
settles nothing. Presence never identifies the spool, so the provenance rules (F5, R1, round 3) stay."""
from dataclasses import replace

from openace.interfaces.types import HeadCapabilities
from openace.model.loaded import Evidence, FilamentIdentity, HeadLoad
from openace.model.topology import Destination

D0 = Destination("h0", "ace0", 0)


def inlet_during_finish_load(rig, *readings):
    """Drive the inlet through `readings` while the target's purge runs (sensor edges reach the
    coordinator as events, exactly as a real switch would)."""
    printer, unit = rig["printer"], rig["unit"]
    real = printer.finish_load

    def finish_load(head, purge_mm3, op_id, **kwargs):
        printer.unit_calls_at_finish_load = len(unit.calls)
        for value in readings:
            if value is None:
                printer._sensors[head] = None          # the configured sensor stops answering
            else:
                printer.set_sensor(head, value)
        return real(head, purge_mm3, op_id, **kwargs)
    printer.finish_load = finish_load


def unreadable(printer, head):
    printer._sensors[head] = None


# ----- I6 -----

def test_inlet_clears_during_finish_load_is_not_committed_verified(rig):
    """N1: the inlet goes clear during the purge. The load does not commit; the head is held
    unknown with the continuity note and its source kept as history; the outcome is a failure."""
    coord, printer, loaded = rig["coord"], rig["printer"], rig["loaded"]
    inlet_during_finish_load(rig, False)
    out = coord.select_tool(0)
    assert not out.ok and out.stage == "finish_load", out
    assert "h0" in out.reason and "not confirmed" in out.reason and "CONFIRM" not in out.reason
    load = loaded.get("h0")
    assert load.state == "unknown" and not load.verified
    assert load.evidence is Evidence.IN_TRANSIT
    assert load.destination == D0                       # historical source attribution kept
    assert loaded.is_held_unknown("h0")                 # deliberate: never settled by a clear read
    # The purge ran once and was the last printer action; the unit got no motion command after it.
    methods = [m for m, _h, _o in printer.calls]
    assert methods[-1] == "finish_load" and methods.count("finish_load") == 1, methods
    after = rig["unit"].calls[printer.unit_calls_at_finish_load:]
    assert not [c for c in after if c[0] in ("feed", "retract", "assist_on", "rollback_assist_on")], after


def test_inlet_clears_then_returns_before_commit_is_still_not_verified(rig):
    """N1 variant: a returning presence after an unexplained loss does not restore provenance."""
    coord, printer, loaded = rig["coord"], rig["printer"], rig["loaded"]
    inlet_during_finish_load(rig, False, True)
    out = coord.select_tool(0)
    assert not out.ok and out.stage == "finish_load", out
    load = loaded.get("h0")
    assert load.state == "unknown" and load.evidence is Evidence.IN_TRANSIT
    # ... and a later RECOVER with the inlet present does not upgrade it either.
    report = coord.recover("h0")
    # The record still is not upgraded to a verified load; recovery now says what happens next
    # (the next selection pulls the filament back and loads again) instead of asking for CONFIRM.
    assert loaded.get("h0").evidence is Evidence.IN_TRANSIT and not loaded.get("h0").verified
    assert any("pulls it back" in line for line in report.applied), report


def test_inlet_unreadable_at_commit_is_not_committed_verified(rig):
    coord, printer, loaded = rig["coord"], rig["printer"], rig["loaded"]
    inlet_during_finish_load(rig, None)
    out = coord.select_tool(0)
    assert not out.ok and out.stage == "finish_load", out
    assert "cannot be read" in out.reason and "CONFIRM" not in out.reason
    load = loaded.get("h0")
    assert load.state == "unknown" and load.evidence is Evidence.IN_TRANSIT
    assert load.destination == D0


def test_continuity_record_is_json_safe(rig):
    """The note rides the existing persisted/published shape: a plain string evidence value."""
    import json
    coord, printer, loaded = rig["coord"], rig["printer"], rig["loaded"]
    inlet_during_finish_load(rig, False)
    coord.select_tool(0)
    load = loaded.get("h0")
    assert load.evidence.value == "in_transit"
    assert Evidence(json.loads(json.dumps(load.evidence.value))) is Evidence.IN_TRANSIT


def test_target_declared_purge_clear_commits(rig):
    """The hook: a target that declares its purge may legitimately clear the inlet keeps today's
    commit. Nothing declares it by default."""
    coord, printer, loaded = rig["coord"], rig["printer"], rig["loaded"]
    assert HeadCapabilities(True, True, True, 0.4).purge_clears_inlet is False
    printer._caps.heads["h0"] = replace(printer._caps.heads["h0"], purge_clears_inlet=True)
    inlet_during_finish_load(rig, False)
    out = coord.select_tool(0)
    assert out.ok, out
    assert loaded.get("h0").verified


def test_declared_purge_clear_still_refuses_an_unreadable_inlet(rig):
    coord, printer, loaded = rig["coord"], rig["printer"], rig["loaded"]
    printer._caps.heads["h0"] = replace(printer._caps.heads["h0"], purge_clears_inlet=True)
    inlet_during_finish_load(rig, None)
    out = coord.select_tool(0)
    assert not out.ok and not loaded.get("h0").verified


def test_a_head_whose_sensor_cannot_report_presence_refuses_the_load(rig):
    """RB-28 (Q3): no sensorless load path. A head that cannot report presence refuses by name."""
    coord, printer, loaded = rig["coord"], rig["printer"], rig["loaded"]
    printer._caps.heads["h0"] = HeadCapabilities(False, True, True, 0.4)
    printer._sensors["h0"] = None
    out = coord.select_tool(0)
    assert not out.ok and "filament sensor" in out.reason and "cannot report" in out.reason, out
    assert not loaded.get("h0").verified


# ----- I7 -----

def verified_loaded(rig):
    assert rig["coord"].select_tool(0).ok
    assert rig["loaded"].get("h0").verified
    return rig["coord"], rig["printer"], rig["loaded"]


def test_recover_verified_loaded_with_unreadable_sensor_is_not_accepted(rig):
    """N2: Codex's reproduction returned ok=True and left the load verified."""
    coord, printer, loaded = verified_loaded(rig)
    unreadable(printer, "h0")
    report = coord.recover("h0")
    # RB-28 P5: the record stays (neither demoted nor waived), and the report says what to check.
    assert not report.ok
    load = loaded.get("h0")
    assert load.verified and load.destination == D0
    q = " ".join(report.waiting)
    assert "h0" in q and "cannot be read" in q and "CONFIRM" not in q and "FORGET" not in q
    report = coord.recover("h0")                         # still unreadable: still not settled
    assert not report.ok and loaded.get("h0").destination == D0


def test_recover_verified_loaded_with_clear_sensor_is_recorded_empty(rig):
    """Operator decision 2026-10-04 (supersedes M7's "never downgrade"): the head sensor is trusted, so a
    verified load whose sensor reads clear is recorded empty, as before track 1, and the report says why."""
    coord, printer, loaded = verified_loaded(rig)
    printer.set_sensor("h0", False)
    report = coord.recover("h0")
    assert report.ok, report.waiting
    load = loaded.get("h0")
    assert load.verified_empty and load.evidence is Evidence.TOOLHEAD_SENSOR
    assert "h0 recorded empty: head sensor reads clear (was recorded loaded from %s)" % D0 in report.applied


def test_recover_verified_empty_with_present_sensor_is_a_contradiction(rig):
    coord, printer, loaded = rig["coord"], rig["printer"], rig["loaded"]
    assert loaded.get("h0").verified_empty
    printer.set_sensor("h0", True)
    report = coord.recover("h0")
    assert report.ok                                       # AUD-05 A12: noted, never a hold
    assert not loaded.get("h0").verified_empty
    q = " ".join(report.applied)
    assert "h0" in q and "did not load" in q and "CONFIRM" not in q     # RB-28 R-j: no question


def test_recover_verified_empty_with_unreadable_sensor_is_not_accepted(rig):
    coord, printer, loaded = rig["coord"], rig["printer"], rig["loaded"]
    unreadable(printer, "h0")
    report = coord.recover("h0")
    assert not report.ok and "cannot be read" in " ".join(report.waiting)


def test_recover_verified_records_with_agreeing_sensor_are_kept(rig):
    coord, printer, loaded = rig["coord"], rig["printer"], rig["loaded"]
    report = coord.recover("h0")
    assert report.ok and loaded.get("h0").verified_empty
    assert coord.select_tool(0).ok
    report = coord.recover("h0")
    assert report.ok and loaded.get("h0").verified


def test_interrupted_unknown_with_clear_sensor_is_settled_empty(rig):
    """Operator decision 2026-10-04 (supersedes "unknown laundering"): loaded -> interrupted (held)
    unknown -> clear sensor -> RECOVER records the head empty."""
    coord, printer, loaded = verified_loaded(rig)
    loaded.mark_unknown("h0", interrupted=True)          # a sourceless unknown is never held (RB-28)
    printer.set_sensor("h0", False)
    report = coord.recover("h0")
    assert report.ok, report.waiting
    assert loaded.get("h0").verified_empty and not loaded.is_held_unknown("h0")
    assert "h0: sensor clear -> empty" in report.applied






def test_held_unknown_with_unreadable_sensor_is_not_settled(rig):
    """Unreadable is not a reading: a held unknown stays held, and the report asks."""
    coord, printer, loaded = verified_loaded(rig)
    loaded.mark_in_transit("h0", D0, None)               # a change cut short, its source on record
    unreadable(printer, "h0")
    report = coord.recover("h0")
    assert not report.ok and loaded.is_held_unknown("h0")
    assert "cannot be read" in " ".join(report.waiting)


def test_restored_load_with_unreadable_sensor_is_not_settled(rig):
    coord, printer, loaded = verified_loaded(rig)
    loaded.demote_to_persisted()
    unreadable(printer, "h0")
    report = coord.recover("h0")
    assert not report.ok and loaded.get("h0").state == "loaded" and not loaded.get("h0").verified


def test_held_unknown_with_present_sensor_is_not_relabelled_by_a_manual_tool(rig):
    """Provenance is unchanged by the operator decision (round 3): presence never says WHICH filament, so
    a held unknown with a present reading is neither settled by RECOVER nor recorded by a hand-fed tool."""
    coord, printer, loaded, unit = rig["coord"], rig["printer"], rig["loaded"], rig["unit"]
    direct = Destination("h0")
    rig["default"].assign(5, direct, rig["topo"])
    assert coord.select_tool(0).ok
    loaded.mark_unknown("h0", interrupted=True)
    printer.set_sensor("h0", True)
    report = coord.recover("h0")
    assert report.ok and loaded.get("h0").state == "unknown" and loaded.get("h0").destination is None
    calls = len(unit.calls)
    out = coord.select_tool(5)
    assert not out.ok and out.stage in ("identify", "preflight"), out
    assert loaded.get("h0").destination is None


def test_clear_sensor_never_clears_a_stop_obligation(rig, monkeypatch):
    """The clear reading speaks for the head only: an unconfirmed stop on the unit stays an obligation
    and the report is not ok, though the head itself is recorded empty."""
    from openace.interfaces.types import OpResult
    coord, printer, loaded, unit = rig["coord"], rig["printer"], rig["loaded"], rig["unit"]
    assert coord.select_tool(0).ok
    coord._mark_stop_pending("ace0", "test:stop", 0)
    monkeypatch.setattr(unit, "stop", lambda slot, op: OpResult(False, op, "nak"))
    printer.set_sensor("h0", False)
    report = coord.recover("h0")
    assert not report.ok and "unit ace0: could not confirm stop" in report.waiting
    assert coord.operation_manager.unit_pending("ace0")
    assert loaded.get("h0").verified_empty




def test_never_recorded_unknown_with_clear_sensor_keeps_the_empty_policy(rig):
    """A head nobody recorded (not held) is assessed under the existing established-empty policy."""
    coord, printer, loaded = rig["coord"], rig["printer"], rig["loaded"]
    loaded.mark_unknown("h0")                            # a plain (session) unknown, not held
    assert not loaded.is_held_unknown("h0")
    report = coord.recover("h0")
    assert report.ok and loaded.get("h0").verified_empty
    assert loaded.get("h0").evidence is Evidence.TOOLHEAD_SENSOR


def test_never_recorded_unknown_with_unreadable_sensor_is_a_question(rig):
    coord, printer, loaded = rig["coord"], rig["printer"], rig["loaded"]
    loaded.mark_unknown("h0")
    unreadable(printer, "h0")
    report = coord.recover("h0")
    assert not report.ok and loaded.get("h0").state == "unknown"




# ----- review group B: F3 (restart), F4 (CONFIRM), F5 (provenance) -----

def test_restored_load_with_clear_sensor_is_recorded_empty(rig):
    """Operator decision 2026-10-04 (supersedes F3): a restart demotes a load to PERSISTED; with the head
    sensor clear, RECOVER records the head empty as before track 1."""
    coord, printer, loaded = verified_loaded(rig)
    printer.set_sensor("h0", False)
    loaded.demote_to_persisted()
    report = coord.recover("h0")
    assert report.ok, report.waiting
    assert loaded.get("h0").verified_empty and loaded.get("h0").evidence is Evidence.TOOLHEAD_SENSOR
    assert "h0 recorded empty: head sensor reads clear (was recorded loaded from %s)" % D0 in report.applied


def test_restored_empty_with_clear_sensor_keeps_the_empty_policy(rig):
    """F3, the other evidence class: a previously established empty, demoted by a restart, is not a
    historical load and keeps the target's established empty-head policy."""
    coord, printer, loaded = rig["coord"], rig["printer"], rig["loaded"]
    assert loaded.get("h0").verified_empty
    loaded.demote_to_persisted()
    assert loaded.get("h0").evidence is Evidence.PERSISTED
    report = coord.recover("h0")
    assert report.ok and loaded.get("h0").verified_empty










def test_never_recorded_and_verified_manual_loads_still_select(rig):
    """RB-28: a never-recorded head with other routes is not recorded hand-fed from presence alone
    (P1 identifies it); an already-verified hand load reselects as before."""
    coord, printer, loaded = rig["coord"], rig["printer"], rig["loaded"]
    direct = Destination("h0")
    rig["default"].assign(5, direct, rig["topo"])
    loaded.mark_unknown("h0")                            # a loss of visibility, nothing held
    assert loaded.get("h0").state == "unknown" and not loaded.is_held_unknown("h0")
    printer.set_sensor("h0", True)
    out = coord.select_tool(5)
    assert not out.ok and "did not load" in out.reason, out
    loaded.set("h0", HeadLoad.loaded(direct, rig["identities"]["ace0:0"], Evidence.TOOLHEAD_SENSOR))
    out = coord.select_tool(5)
    assert out.ok and loaded.get("h0").verified and loaded.get("h0").destination == direct, out




def test_t_ri_resume_refuses_with_the_unreadable_sensor_alert_and_keeps_the_record(rig):
    """RB-28 P5: an unreadable sensor blocks RESUME with what to check; the load record is kept."""
    coord, printer, loaded = verified_loaded(rig)
    unreadable(printer, "h0")
    problems = coord.resume_destination_problems(D0, check_thermal=False)
    assert any("filament sensor cannot be read. Check it" in p for p in problems), problems
    assert loaded.get("h0").verified and loaded.get("h0").destination == D0
