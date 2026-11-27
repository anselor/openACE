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

    def finish_load(head, purge_mm3, op_id):
        printer.unit_calls_at_finish_load = len(unit.calls)
        for value in readings:
            if value is None:
                printer._sensors[head] = None          # the configured sensor stops answering
            else:
                printer.set_sensor(head, value)
        return real(head, purge_mm3, op_id)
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
    assert "h0" in out.reason and "continuity" in out.reason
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
    assert "unreadable" in out.reason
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


def test_sensorless_head_load_unchanged(rig):
    """Declared sensorless heads keep their own length-based evidence; no inlet read is required."""
    coord, printer, loaded = rig["coord"], rig["printer"], rig["loaded"]
    printer._caps.heads["h0"] = HeadCapabilities(False, True, True, 0.4)
    printer._sensors["h0"] = None
    coord.config.sensorless_load_mm["h0"] = 300
    out = coord.select_tool(0)
    assert out.ok, out
    assert loaded.get("h0").verified and loaded.get("h0").evidence is Evidence.LENGTH_ONLY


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
    assert not report.ok
    load = loaded.get("h0")
    assert not load.verified and load.state != "empty"
    assert load.destination == D0                        # kept as history
    q = " ".join(report.questions)
    assert "h0" in q and "unreadable" in q
    assert "CONFIRM=1" in q and "FORGET=1" in q
    # Operator decision 2026-10-04: an emptied head is settled by a plain RECOVER once the sensor reads clear.
    assert "OPENACE_RECOVER HEAD=h0 once the head sensor reads clear" in q
    report = coord.recover("h0")                         # still unreadable: still not settled
    assert not report.ok and loaded.get("h0").state == "unknown"


def test_recover_verified_loaded_with_clear_sensor_is_recorded_empty(rig):
    """Operator decision 2026-10-04 (supersedes M7's "never downgrade"): the head sensor is trusted, so a
    verified load whose sensor reads clear is recorded empty, as before track 1, and the report says why."""
    coord, printer, loaded = verified_loaded(rig)
    printer.set_sensor("h0", False)
    report = coord.recover("h0")
    assert report.ok, report.questions
    load = loaded.get("h0")
    assert load.verified_empty and load.evidence is Evidence.TOOLHEAD_SENSOR
    assert "h0 recorded empty: head sensor reads clear (was recorded loaded from %s)" % D0 in report.applied


def test_recover_verified_empty_with_present_sensor_is_a_contradiction(rig):
    coord, printer, loaded = rig["coord"], rig["printer"], rig["loaded"]
    assert loaded.get("h0").verified_empty
    printer.set_sensor("h0", True)
    report = coord.recover("h0")
    assert not report.ok
    assert not loaded.get("h0").verified_empty
    q = " ".join(report.questions)
    assert "h0" in q and "contradict" in q and "CONFIRM=1" in q


def test_recover_verified_empty_with_unreadable_sensor_is_not_accepted(rig):
    coord, printer, loaded = rig["coord"], rig["printer"], rig["loaded"]
    unreadable(printer, "h0")
    report = coord.recover("h0")
    assert not report.ok and "unreadable" in " ".join(report.questions)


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
    loaded.mark_unknown("h0", interrupted=True)          # what an aborted change records
    printer.set_sensor("h0", False)
    report = coord.recover("h0")
    assert report.ok, report.questions
    assert loaded.get("h0").verified_empty and not loaded.is_held_unknown("h0")
    assert "h0 recorded empty: head sensor reads clear (was held unknown)" in report.applied


def test_forgotten_unknown_with_clear_sensor_is_settled_empty(rig):
    """Operator decision 2026-10-04: FORGET leaves a held unknown; a clear sensor settles it."""
    coord, printer, loaded = verified_loaded(rig)
    assert coord.forget_head("h0") == ""
    printer.set_sensor("h0", False)
    report = coord.recover("h0")
    assert report.ok and loaded.get("h0").verified_empty


def test_continuity_unestablished_with_clear_sensor_is_settled_empty(rig):
    """Operator decision 2026-10-04: continuity-unestablished (I6) is a held unknown with a historical
    source; a clear sensor settles it to empty and the report names the source it replaced."""
    coord, printer, loaded = rig["coord"], rig["printer"], rig["loaded"]
    loaded.mark_continuity_unestablished("h0", D0, FilamentIdentity())
    printer.set_sensor("h0", False)
    report = coord.recover("h0")
    assert report.ok and loaded.get("h0").verified_empty
    assert ("h0 recorded empty: head sensor reads clear (was held unknown; last source %s)" % D0
            in report.applied)


def test_held_unknown_with_unreadable_sensor_is_not_settled(rig):
    """Unreadable is not a reading: a held unknown stays held, and the report asks."""
    coord, printer, loaded = verified_loaded(rig)
    loaded.mark_unknown("h0", interrupted=True)
    unreadable(printer, "h0")
    report = coord.recover("h0")
    assert not report.ok and loaded.is_held_unknown("h0")
    assert "could not be read" in " ".join(report.questions)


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
    assert not report.ok and loaded.is_held_unknown("h0")
    calls = len(unit.calls)
    out = coord.select_tool(5)
    assert not out.ok and out.stage == "preflight" and "CONFIRM=1" in out.reason, out
    assert unit.calls[calls:] == [] and loaded.is_held_unknown("h0")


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
    assert not report.ok and "unit ace0: could not confirm stop" in report.questions
    assert coord.operation_manager.unit_pending("ace0")
    assert loaded.get("h0").verified_empty


def test_held_unknown_can_be_settled_by_the_operator_empty(rig):
    """EMPTY=1 still settles a held unknown (a sensor that reads filament, or cannot be read, still
    overrules the operator)."""
    coord, printer, loaded = verified_loaded(rig)
    loaded.mark_unknown("h0", interrupted=True)
    printer.set_sensor("h0", True)
    assert "sensor still sees filament" in coord.confirm_empty("h0")
    unreadable(printer, "h0")
    assert "cannot be read" in coord.confirm_empty("h0")
    printer.set_sensor("h0", False)
    assert coord.confirm_empty("h0") == ""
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


def test_sensorless_head_recovery_unchanged(rig):
    """Declared sensorless heads: a verified record is kept, an unknown is a question."""
    coord, printer, loaded = rig["coord"], rig["printer"], rig["loaded"]
    printer._caps.heads["h0"] = HeadCapabilities(False, True, True, 0.4)
    printer._sensors["h0"] = None
    loaded.set("h0", HeadLoad.loaded(D0, FilamentIdentity(), Evidence.USER_CONFIRMED))
    report = coord.recover("h0")
    assert report.ok and loaded.get("h0").verified
    loaded.set("h0", HeadLoad.empty(Evidence.USER_CONFIRMED))
    report = coord.recover("h0")
    assert report.ok and loaded.get("h0").verified_empty


# ----- review group B: F3 (restart), F4 (CONFIRM), F5 (provenance) -----

def test_restored_load_with_clear_sensor_is_recorded_empty(rig):
    """Operator decision 2026-10-04 (supersedes F3): a restart demotes a load to PERSISTED; with the head
    sensor clear, RECOVER records the head empty as before track 1."""
    coord, printer, loaded = verified_loaded(rig)
    printer.set_sensor("h0", False)
    loaded.demote_to_persisted()
    report = coord.recover("h0")
    assert report.ok, report.questions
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


def test_confirm_on_unreadable_qualified_sensor_is_refused_for_an_unknown_head(rig):
    """F4: CONFIRM names WHICH filament; it never stands in for a declared sensor that cannot answer
    WHETHER filament is there. Nothing is recorded and the operator is told why."""
    coord, printer, loaded = rig["coord"], rig["printer"], rig["loaded"]
    loaded.mark_unknown("h0")
    unreadable(printer, "h0")
    report = coord.recover("h0", confirm=D0)
    assert not report.ok and loaded.get("h0").state == "unknown"
    q = " ".join(report.questions)
    assert "head h0" in q and "confirmation of %s rejected" % D0 in q and "could not be read" in q
    printer.set_sensor("h0", True)                       # the sensor answers again: CONFIRM works
    report = coord.recover("h0", confirm=D0)
    assert report.ok and loaded.get("h0").verified


def test_ace_tool_cannot_relabel_continuity_unestablished_hand_fed_filament(rig):
    """F5, the mirror case: a hand-fed load whose continuity was lost is still hand-fed history; an
    ACE tool is refused before any unit motion."""
    coord, printer, loaded, unit = rig["coord"], rig["printer"], rig["loaded"], rig["unit"]
    direct = Destination("h0")
    rig["default"].assign(5, direct, rig["topo"])
    loaded.mark_continuity_unestablished("h0", direct, FilamentIdentity())
    printer.set_sensor("h0", False)
    calls = len(unit.calls)
    out = coord.select_tool(0)
    assert not out.ok and out.stage == "preflight"
    assert "head h0" in out.reason and "EMPTY=1" in out.reason and "FORGET=1" in out.reason
    assert unit.calls[calls:] == []
    assert loaded.get("h0").destination == direct


def test_forget_disposes_the_historical_source_before_a_manual_tool(rig):
    """F5: the explicit disposal (FORGET) resolves the old ACE source. Re-review round 3: FORGET leaves a
    deliberate unknown and does not say which filament is in the head, so the manual tool still needs the
    operator's explicit CONFIRM before it is recorded loaded."""
    coord, printer, loaded = rig["coord"], rig["printer"], rig["loaded"]
    direct = Destination("h0")
    rig["default"].assign(5, direct, rig["topo"])
    loaded.mark_continuity_unestablished("h0", D0, rig["identities"]["ace0:0"])
    printer.set_sensor("h0", True)
    out = coord.select_tool(5)
    assert not out.ok and str(D0) in out.reason and "FORGET=1" in out.reason
    assert coord.forget_head("h0") == ""
    assert loaded.get("h0").destination is None
    out = coord.select_tool(5)
    assert not out.ok and out.stage == "preflight" and "CONFIRM=1" in out.reason, out
    assert loaded.is_held_unknown("h0")
    report = coord.recover("h0", confirm=direct)
    assert report.ok and loaded.get("h0").verified
    out = coord.select_tool(5)
    assert out.ok, out
    assert loaded.get("h0").verified and loaded.get("h0").destination == direct


def test_same_manual_tool_is_refused_in_preflight_and_select_until_resolved(rig):
    """R1 (track 1 re-review): a hand-fed tool selecting its OWN continuity-unestablished record does not
    promote a returning presence to a verified load, in the selection or in the job preflight. The
    operator's explicit CONFIRM resolves it; a manual tool then selects normally."""
    coord, printer, loaded, unit = rig["coord"], rig["printer"], rig["loaded"], rig["unit"]
    direct = Destination("h0")
    rig["default"].assign(5, direct, rig["topo"])
    loaded.mark_continuity_unestablished("h0", direct, FilamentIdentity())
    printer.set_sensor("h0", True)
    problems = coord.preflight_destination(direct, 0)
    assert len(problems) == 1 and "head h0" in problems[0]
    for option in ("CONFIRM=1", "EMPTY=1", "FORGET=1"):
        assert option in problems[0]
    calls = len(unit.calls)
    out = coord.select_tool(5)
    assert not out.ok and out.stage == "preflight" and "CONFIRM=1" in out.reason
    assert unit.calls[calls:] == [] and loaded.get("h0").evidence == Evidence.CONTINUITY_UNESTABLISHED
    report = coord.recover("h0", confirm=direct)
    assert report.ok and loaded.get("h0").verified
    # Resolving provenance permits selection; printing independently requires a
    # declared material and temperature, even for a hand-fed source.
    assert any("material is not set" in p for p in coord.preflight_destination(direct, 0))
    coord.identities["h0"] = FilamentIdentity("PLA", "", 210, 55)
    assert coord.preflight_destination(direct, 210) == []
    out = coord.select_tool(5)
    assert out.ok, out


def test_never_recorded_and_verified_manual_loads_still_select(rig):
    """R1 boundary: a never-recorded head is still established by the qualified sensor, and an
    already-verified hand load reselects as before."""
    coord, printer, loaded = rig["coord"], rig["printer"], rig["loaded"]
    direct = Destination("h0")
    rig["default"].assign(5, direct, rig["topo"])
    loaded.mark_unknown("h0")                            # a loss of visibility, nothing held
    assert loaded.get("h0").state == "unknown" and not loaded.is_held_unknown("h0")
    printer.set_sensor("h0", True)
    out = coord.select_tool(5)
    assert out.ok and loaded.get("h0").verified, out
    out = coord.select_tool(5)
    assert out.ok and loaded.get("h0").verified and loaded.get("h0").destination == direct, out


def test_confirm_on_an_unqualified_unreadable_sensor_is_operator_evidence_not_sensorless(rig):
    """Review narrowing 2 (I7 exception): an intentionally unqualified sensor that cannot be read does
    not refuse CONFIRM -- the operator's word is the evidence -- and the record says so: operator
    confirmation, never sensor corroboration, and the configured sensor is never called sensorless."""
    from openace.interfaces.types import SENSOR_UNQUALIFIED
    coord, printer, loaded = rig["coord"], rig["printer"], rig["loaded"]
    printer._caps.heads["h0"] = replace(printer._caps.heads["h0"], toolhead_sensor=False,
                                        sensor_state=SENSOR_UNQUALIFIED, sensor_name="inlet0")
    loaded.mark_unknown("h0")
    unreadable(printer, "h0")
    report = coord.recover("h0", confirm=D0)
    assert report.ok and loaded.get("h0").evidence == Evidence.USER_CONFIRMED
    applied = " ".join(report.applied)
    assert "operator confirmation (not sensor corroboration)" in applied
    assert "inlet0 could not be read" in applied and "sensorless" not in applied
