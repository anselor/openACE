"""Operator decisions 2026-10-04 (01-track1.md "Refinement", 00-evidence.md §9): an outcome openACE cannot
handle automatically is reported with what was observed -- commanded and measured travel, the readings --
and the possible causes, naming each sensor or counter that could be at fault. openACE does not
diagnose. Only the text changes: the typed classes still make every decision."""
import re
from dataclasses import replace

from openace.coordinator.edge_feed import MotionProgress
from openace.coordinator.typed_failure import OutcomeClass as C
from openace.interfaces.types import OpResult
from openace.model.topology import Destination
from tests.coordinator.test_adaptive_flow import flow
from tests.coordinator.test_adaptive_unload import recipe as unload_recipe
from tests.coordinator.test_assist_nudge import _rig as assist_rig
from tests.coordinator.test_edge_feed_slip import setup as edge_setup
from tests.coordinator.test_unload_typed_outcomes import _clearance_then_present, adaptive_unload, stuck_sensor

D0 = Destination('h0', 'ace0', 0)


def numbers(text):
    return re.findall(r"\d+", text)


# ----- no arrival after the full envelope ------------------------------------------------------

def test_edge_feed_no_arrival_reports_distance_and_names_the_head_sensor(rig):
    c, u, p = edge_setup(rig)
    c.config.feed_to_sensor_mm, c.config.feed_retry_mm = 123, 53
    u.observed_feed = [dict(decoder_mm=mm, motor_length_mm=mm, motor_steps=1) for mm in (50, 20, 50, 3)]
    r = c._edge_feed(D0, 'edge-slip')
    assert r.classes == {C.NO_ARRIVAL}
    assert ("filament did not reach the head sensor on h0 after 120 mm without resistance "
            "(150 mm commanded, 150 mm completed, 120 mm measured by the ACE encoder)") in r.reason, r.reason
    assert r.reason.endswith("check the route/tube or the head sensor")


def test_adaptive_overfeed_reports_distance_and_names_the_head_sensor(rig):
    c, a, b, calls, probes, recipe = flow(rig)
    recipe.update(path_clear_mm=900, clearance_observed_mm=889)
    c._overfeed_retract = lambda d, op, serial, mm, frozen, **kw: {
        'reason': '', 'withdrawn_mm': 1300.0, 'remaining_mm': 200.0, 'command_count': 3}
    probes[:] = [{'reason': '', 'travel_mm': 1500, 'arrived': False, 'contact': False}]
    why = c._adaptive_arrive(b, a, recipe, [a, b], 'swap')
    assert "filament did not reach the head sensor on h0 after 1500 mm without resistance" in why
    assert "ace0:1 measured by the ACE (the smaller count); expected arrival within" in why
    assert "check the route/tube or the head sensor" in why


def test_assist_load_overfeed_reports_distance_and_names_the_head_sensor(rig, monkeypatch):
    c, d, probes, calls = assist_rig(rig, monkeypatch, None)
    c.config.read_learned_path = None
    c.config.adaptive_arrival_cap_mm = 300
    c._fast_leg = lambda *a, **k: (0.0, False, False, "")
    c._adaptive_assist_probe = lambda *a, **k: {'reason': '', 'travel_mm': 400.0, 'arrived': False,
                                                'contact': False}
    why = c._assist_load(d, 'load')
    assert "filament did not reach the head sensor on h0 after 400 mm without resistance" in why, why
    assert "expected arrival within 300 mm" in why and "check the route/tube or the head sensor" in why


# ----- still present after a bounded unload ----------------------------------------------------

def test_unload_still_present_after_paired_reverse_reports_travel_and_head_sensor(rig):
    c, u, p = stuck_sensor(rig)
    out = c.select_tool(1)
    assert not out.ok
    assert "still reads present after 50 mm of observed paired reverse" in out.reason
    assert "extruder 50 mm, ACE 50 mm commanded" in out.reason, out.reason
    assert "filament retained at the head, or the head sensor" in out.reason


def test_unload_envelope_without_clear_edge_reports_travel_and_head_sensor(rig):
    c, u, p = stuck_sensor(rig, limit=200)
    out = c.select_tool(1)
    assert not out.ok
    reasons = [str(r) for r in c.unload_status.get('retries', [])]
    text = " ".join(reasons + [out.reason])
    assert "inlet did not provide a fresh clear edge within reverse envelope" in text, text
    assert re.search(r"head sensor on h0 reads present after extruder \d+ mm, ACE \d+ mm commanded", text), text
    assert "filament retained at the head, or the head sensor" in text


def test_clearance_present_again_names_the_head_sensor(rig):
    c, u, p, run = _clearance_then_present(rig)
    out = run()
    assert not out.ok
    assert "head sensor on h0 reads present" in out.reason, out.reason
    assert "filament retained at the head, or the head sensor" in out.reason


# ----- unstable head sensor reading (existing disagreement paths) ------------------------------

def test_edge_arrival_then_clear_after_stop_reports_unstable_head_sensor(rig):
    c, u, p = edge_setup(rig)
    u.filament_reaches_head_at_mm[0] = 30
    real_stop = u.stop

    def stop(slot, op):
        r = real_stop(slot, op)
        p.set_sensor('h0', False)        # the arrival edge, then clear once the feed stopped
        return r
    u.stop = stop
    r = c._edge_feed(D0, 'edge-slip')
    assert not r.ok and r.classes == {C.INSPECT}
    assert "head sensor reading unstable on h0" in r.reason, r.reason
    assert "or the head sensor" in r.reason


# ----- ACE slot sensor, encoder/motor counters, device errors (00-evidence §9) -----------------

def test_slot_empty_mid_retract_reports_travel_raw_fields_and_slot_sensor(rig, monkeypatch):
    from openace.interfaces.types import UnitSnapshot
    c, u, p, r = unload_recipe(rig)
    c.unload_status = {'attempts': [{'id': 'x', 'motor': 'ace', 'mm': 412, 'outcome': 'done',
                                     'telemetry': {'travel_mm': -410.0}}]}
    real = u.snapshot

    def snapshot():
        snap = real()
        slots = list(snap.slots)
        slots[0] = replace(slots[0], present=False)
        return UnitSnapshot(snap.unit, snap.session, snap.seq, snap.connected, slots, snap.fault, snap.device)
    monkeypatch.setattr(u, 'snapshot', snapshot)
    why = c._adaptive_retract_source(r, 'adaptive-3', 'adaptive-3:source:0', 20)
    assert why.classes == {C.INSPECT}
    assert "reads empty mid-retract after extruder 0 mm, ACE 412 mm commanded, 410 mm measured" in why, why
    assert "present=False" in why and "spool removed, filament end, or the ACE slot sensor" in why


def test_slot_empty_mid_feed_reports_travel_and_slot_sensor(rig):
    c, u, p = edge_setup(rig)
    c.config.feed_to_sensor_mm, c.config.feed_retry_mm = 200, 0
    real_feed = u.feed
    count = {'n': 0}

    def feed(slot, mm, *a, **k):
        count['n'] += 1
        return real_feed(slot, mm, *a, **k)
    real_snapshot = u.snapshot

    def snapshot():
        snap = real_snapshot()
        if count['n'] >= 2:
            slots = list(snap.slots)
            slots[0] = replace(slots[0], present=False)
            return replace(snap, slots=slots)
        return snap
    u.feed, u.snapshot = feed, snapshot
    r = c._edge_feed(D0, 'edge-slip')
    assert not r.ok and C.INSPECT in r.classes
    assert "slot ace0:0 is empty" in r.reason and "mid-feed after 100 mm commanded, 50 mm completed" in r.reason, r.reason
    assert "spool removed, filament end, or the ACE slot sensor" in r.reason


def test_edge_feed_wrong_sign_telemetry_reports_counters_and_encoder(rig):
    c, u, p = edge_setup(rig, decoder_mm=-5)
    r = c._edge_feed(D0, 'edge-slip')
    assert not r.ok and r.classes == {C.INSPECT}
    assert "wrong encoder direction (encoder -5 mm)" in r.reason, r.reason
    assert "ACE motor 50 mm" in r.reason and "encoder -5 mm" in r.reason
    assert "the ACE motor or filament-encoder counters" in r.reason


def test_unload_wrong_sign_reverse_telemetry_reports_counters_and_encoder(rig):
    c, u, p = adaptive_unload(rig, [dict(decoder_mm=125, motor_length_mm=125, motor_steps=1543)])
    out = c.unload_head('h0')
    assert not out.ok
    assert "wrong encoder direction (encoder 125" in out.reason, out.reason
    assert "ACE motor 125 mm (1543 steps)" in out.reason
    assert "the ACE motor or filament-encoder counters" in out.reason


def test_no_progress_refusal_reports_motor_and_encoder(rig):
    stall = MotionProgress(100, 50)
    for _ in range(MotionProgress.STALL_MOVES):
        stall.record(stall.next_mm(), 1)
    why = stall.refusal('ace0:2 feed')
    assert why.classes == {C.NO_PROGRESS}
    assert ("the ACE motor was commanded %g mm and its filament encoder measured %g mm"
            % (stall.commanded, stall.observed)) in why, why
    assert "slipping or blocked filament" in why and "filament-encoder counters" in why


def test_edge_feed_device_fault_reports_travel_and_causes(rig):
    c, u, p = edge_setup(rig)
    c.config.feed_to_sensor_mm, c.config.feed_retry_mm = 200, 0
    real_snapshot = u.snapshot
    real_feed = u.feed
    count = {'n': 0}

    def feed(slot, mm, *a, **k):
        count['n'] += 1
        return real_feed(slot, mm, *a, **k)

    def snapshot():
        snap = real_snapshot()
        return replace(snap, fault="ACE status 3: motor overload") if count['n'] >= 2 else snap
    u.feed, u.snapshot = feed, snapshot
    r = c._edge_feed(D0, 'edge-slip')
    assert not r.ok and C.DEVICE_ERROR in r.classes
    assert "unit fault: ACE status 3: motor overload" in r.reason, r.reason
    assert "after 100 mm commanded, 50 mm completed" in r.reason and "a jam or motor fault inside the ACE, or an ACE sensor" in r.reason


def test_recover_uncleared_device_error_reports_raw_fields_and_causes(rig, monkeypatch):
    c, u = rig['coord'], rig['unit']
    u.declare(recovers_errors=True)
    real_snapshot = u.snapshot

    def snapshot():
        snap = real_snapshot()
        slots = list(snap.slots)
        slots[1] = replace(slots[1], motion="error")
        return replace(snap, slots=slots, fault="slot 1 error")
    monkeypatch.setattr(u, 'snapshot', snapshot)
    monkeypatch.setattr(u, 'recover_error', lambda slot, op: OpResult(False, op, "nak"), raising=False)
    report = c.recover()
    q = " ".join(report.waiting)
    assert "ace0:1 error could not be cleared" in q, report
    assert "unit fault 'slot 1 error'" in q and "motion 'error'" in q
    assert "a jam or motor fault inside the ACE, or an ACE sensor" in q
