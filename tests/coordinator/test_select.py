from openace.model.topology import Destination
from openace.model.loaded import Evidence, HeadLoad
from openace.model.maps import JobMap
from openace.model.expectations import ExpectationSet, ToolExpectation


def test_first_selection_loads_slot_via_sensor(rig):
    out = rig["coord"].select_tool(0)
    assert out.ok, out.reason
    load = rig["loaded"].get("h0")
    assert load.state == "loaded" and load.destination == Destination("h0", "ace0", 0)
    assert load.evidence is Evidence.BOTH and load.verified
    assert rig["printer"].snapshot().active_head == "h0"
    assert rig["unit"].snapshot().slots[0].motion == "idle"
    assert rig["coord"].operation_manager.reservations.held_by(out.op_id) == []


def test_reselecting_same_tool_waits_for_readiness_but_moves_nothing(rig):
    rig["coord"].select_tool(0)
    rig["printer"].set_temp("h0", 230.0, "external")       # someone changed the temperature
    rig["clock"].advance(1.0)
    seq_before = rig["unit"].snapshot().seq
    out = rig["coord"].select_tool(0)
    assert out.ok and out.stage == "done"
    assert rig["unit"].snapshot().seq == seq_before          # no unit motion
    cur, tgt = rig["printer"].snapshot().temps["h0"]
    assert tgt == 210 and abs(cur - 210) < 1.0               # back at the tool's temperature before "done"


def test_same_head_swap_unloads_at_old_temp_then_loads(rig):
    rig["identities"]["ace0:1"] = rig["identities"]["ace0:1"].__class__("PETG", "#00FF00", 240, 80)
    rig["coord"].select_tool(0)
    seen = []
    rig["printer"].subscribe(lambda e: seen.append((e.kind, e.op_id, e.data.get("op"), dict(rig["printer"].snapshot().temps))))
    out = rig["coord"].select_tool(1)     # T1 -> h0<-ace0:1 (PETG 240)
    assert out.ok, out.reason
    unload = [x for x in seen if x[2] == "tip_segment"][0]
    assert abs(unload[3]["h0"][0] - 250) < 1.0                # tip shaped at the recipe's PLA unload temperature
    assert rig["loaded"].get("h0").destination == Destination("h0", "ace0", 1)
    assert abs(rig["printer"].snapshot().temps["h0"][0] - 240) < 1.0


def test_unload_heat_starts_before_park_overlapping_selection(rig):
    """Spec section 2 step 3: heating starts early so it overlaps the ACE work below, including when an
    old filament must first be unloaded (I3). The unload-target set_temp must be issued before park."""
    rig["identities"]["ace0:1"] = rig["identities"]["ace0:1"].__class__("PETG", "#00FF00", 240, 80)
    coord, printer, clock = rig["coord"], rig["printer"], rig["clock"]
    assert coord.select_tool(0).ok
    printer._temps["h0"][0] = 100.0             # heater has drifted down since the last load
    printer._heat_start.pop("h0", None)
    calls_before = len(printer.calls)
    t0 = clock.now()
    out = coord.select_tool(1)                  # same-head swap: h0<-ace0:0 (PLA) -> h0<-ace0:1 (PETG)
    assert out.ok, out.reason
    calls = [c for c in printer.calls[calls_before:] if c[1] == "h0"]
    methods = [c[0] for c in calls]
    assert "set_temp" in methods and "park" in methods
    assert methods.index("set_temp") < methods.index("park")   # heating overlapped select/park, not after


def test_cross_head_change_selects_head_and_loads(rig):
    rig["coord"].select_tool(0)
    out = rig["coord"].select_tool(2)
    assert out.ok, out.reason
    assert rig["printer"].snapshot().active_head == "h1"
    assert rig["loaded"].get("h0").state == "loaded"
    assert rig["loaded"].get("h1").destination == Destination("h1", "ace0", 2)


def test_swap_between_units_on_one_head_retracts_from_old_unit(rig2):
    coord, loaded = rig2["coord"], rig2["loaded"]
    assert coord.select_tool(2).ok                      # h1 <- ace0:2
    out = coord.select_tool(4)                           # h1 <- ace1:0 (PETG)
    assert out.ok, out.reason
    assert loaded.get("h1").destination == Destination("h1", "ace1", 0)
    assert rig2["units"]["ace0"].snapshot().slots[2].motion == "idle"
    assert any(c[0] == "retract" and c[1] == 2 for c in rig2["units"]["ace0"].calls)   # old unit retracted
    assert any(c[0] == "feed" and c[1] == 0 for c in rig2["units"]["ace1"].calls)      # new unit fed
    assert coord.operation_manager.reservations.held_by(out.op_id) == []


def test_direct_head_requires_sensor_evidence(rig):
    out = rig["coord"].select_tool(4)                      # single-unit rig: T4 = h2 (direct)
    assert out.ok and rig["printer"].snapshot().active_head == "h2"
    assert rig["loaded"].get("h2").evidence is Evidence.TOOLHEAD_SENSOR
    rig["printer"].set_sensor("h2", False)
    out = rig["coord"].select_tool(4)
    assert not out.ok and out.stage == "feed" and "no filament on direct head" in out.reason


def test_job_map_collapses_two_tools_onto_one_destination(rig):
    job = JobMap.from_pairs([[0, 3], [1, 3]], rig["default"])
    rig["coord"].set_job(job, ExpectationSet())
    assert rig["coord"].select_tool(0).ok
    assert rig["coord"].select_tool(1).ok
    assert rig["loaded"].get("h1").destination == Destination("h1", "ace0", 3)


def test_unassigned_tool_fails_at_resolve(rig):
    out = rig["coord"].select_tool(9)
    assert not out.ok and out.stage == "resolve" and "T9" in out.reason


def test_validation_rejects_material_mismatch(rig):
    exps = ExpectationSet(); exps.reset(declared=True)
    exps.set(ToolExpectation(0, material="PETG", temp=230, nozzle=0.4))
    rig["coord"].set_job(None, exps)
    out = rig["coord"].select_tool(0)
    assert not out.ok and out.stage == "validate" and "material" in out.reason


def test_unknown_head_state_requires_recovery(rig):
    rig["loaded"].mark_unknown("h0")
    out = rig["coord"].select_tool(0)
    assert not out.ok and out.stage == "unload" and "not confirmed" in out.reason and "OPENACE_" not in out.reason


def test_reservation_conflict_fails_before_any_action(rig):
    coord = rig["coord"]
    assert coord.operation_manager.reservations.acquire(["unit:ace0"], "other-op")
    seq_before = rig["unit"].snapshot().seq
    out = coord.select_tool(0)
    assert not out.ok and out.stage == "reserve"
    assert rig["unit"].snapshot().seq == seq_before and rig["printer"].snapshot().temps["h0"][1] == 0.0


def test_heating_overlaps_with_load(rig):
    exps = ExpectationSet(); exps.reset(declared=True)
    exps.set(ToolExpectation(0, material="PLA", temp=210, nozzle=0.4))
    rig["coord"].set_job(None, exps)
    t0 = rig["clock"].now()
    assert rig["coord"].select_tool(0).ok
    # heat 25->210 @100 C/s = 1.85 s overlaps select 2 s; park 1 s; feed 300 mm @100 = 3 s; finish 1 s => ~7 s.
    assert rig["clock"].now() - t0 < 8.5


def test_readiness_recovers_from_heater_drift(rig):
    coord = rig["coord"]
    assert coord.select_tool(0).ok
    rig["printer"]._temps["h0"][0] = 150.0                 # drift: target unchanged, current fell out of band
    rig["printer"]._heat_start.pop("h0", None)
    out = coord.select_tool(0)
    assert out.ok, out.reason
    assert abs(rig["printer"].snapshot().temps["h0"][0] - 210) < coord.config.ready_band_c


def test_readiness_band_is_configurable(rig):
    coord = rig["coord"]
    rig["printer"]._temps["h0"] = [208.5, 210.0]            # within a 2 C band, outside 1 C
    t0 = rig["clock"].now()
    assert coord.motion_executor.heater_ready("h0", 210.0, "probe", coord.config.heat_timeout_s, coord.config.ready_band_c).ok
    assert rig["clock"].now() == t0                          # already within band: no wait needed

    coord.config.ready_band_c = 1.0
    rig["printer"]._temps["h0"] = [208.5, 210.0]
    assert coord.motion_executor.heater_ready("h0", 210.0, "probe2", coord.config.heat_timeout_s, coord.config.ready_band_c).ok   # re-heats and converges
    assert rig["clock"].now() > t0


def test_preheat_rules(rig):
    coord, printer = rig["coord"], rig["printer"]
    out = coord.preheat(2, 215)
    assert out.ok and "skipped" in out.reason and printer.snapshot().temps["h1"][1] == 0.0   # no active head: skip
    coord.select_tool(0)
    assert coord.preheat(2, 215).ok and printer.snapshot().temps["h1"][1] == 215
    out = coord.preheat(1, 215)
    assert out.ok and "skipped" in out.reason and printer.snapshot().temps["h0"][1] == 210      # same head: unchanged
    assert not coord.preheat(2, 9999).ok                   # above max_temp -> error
    assert not coord.preheat(2, float("nan")).ok           # non-finite -> error
    assert not coord.preheat(2, 260).ok                    # 50 C from the slot's PLA identity -> error
    assert coord.operation_manager.reservations.acquire(["head:h1"], "busy")
    out = coord.preheat(3, 215)
    assert out.ok and "skipped" in out.reason              # reserved head: skip, not error
    coord.clear_job()
    assert coord.preheated == {}


def test_persisted_load_contradicted_by_the_inlet_requires_recovery_before_unload(rig):
    """A remembered load (a restart demotes evidence to PERSISTED) that the live inlet CONTRADICTS
    (sensor clear) is not safe to unload/retract: it fails at stage 'unload' naming OPENACE_RECOVER,
    with no unit motion, like the unknown/unverified-empty cases."""
    assert rig["coord"].select_tool(0).ok
    rig["loaded"].demote_to_persisted()
    rig["printer"].set_sensor("h0", False)
    calls_before = len(rig["unit"].calls)
    out = rig["coord"].select_tool(1)
    assert not out.ok and out.stage == "unload" and "not confirmed" in out.reason
    assert not any(c[0] == "retract" for c in rig["unit"].calls[calls_before:])


def test_persisted_load_corroborated_by_the_inlet_is_verified_and_unloaded(rig):
    """Operator (2026-09-20): a restart must not turn into a refusal. With the inlet present the
    remembered load is what OPENACE_RECOVER would verify, so the swap verifies it and unloads."""
    assert rig["coord"].select_tool(0).ok
    rig["loaded"].demote_to_persisted()
    assert rig["printer"]._sensors["h0"] is True
    out = rig["coord"].select_tool(1)
    assert out.ok, out
    assert rig["loaded"].get("h0").destination.slot == 1


def test_purge_uses_per_head_provenance_not_last_active_tool(rig):
    """Item 2: the purge from-tool must be the tool whose filament is actually in the destination
    head, not self.current_tool (the previously ACTIVE tool, which may be on a different head)."""
    rig["coord"].expectations.set_purge_volumes([
        [0, 100, 0],
        [0, 0, 0],
        [0, 900, 0],
    ])
    assert rig["coord"].select_tool(0).ok    # T0 -> h0 (A)
    assert rig["coord"].select_tool(2).ok    # T2 -> h1 (C); current_tool becomes 2, but h0 still holds T0
    out = rig["coord"].select_tool(1)        # T1 -> h0 (B): from-tool must be T0 (h0's provenance), not T2
    assert out.ok, out.reason
    assert rig["printer"].last_purge_mm3 == 100.0

    # Logical tool ids are job-scoped: a new job must never let a stale T0 index its purge matrix.
    new_exps = ExpectationSet()
    new_exps.set_purge_volumes([[0, 100, 0], [0, 0, 0], [0, 900, 0]])
    rig["coord"].set_job(None, new_exps)
    out2 = rig["coord"].select_tool(0)       # same-head swap h0: B -> A, but provenance was cleared
    assert out2.ok, out2.reason
    assert rig["printer"].last_purge_mm3 == 0.0
    assert out2.reason == "purge unknown: no provenance"


def test_heater_ready_fails_when_waiter_cancelled_mid_poll(rig):
    """Item 3a: a waiter cancelled while _heater_ready is polling (e.g. scheduler.cancel_all fired by
    an abort elsewhere) must never be treated as readiness, even if the temperature happens to already
    be in band at that instant."""
    coord, printer, clock = rig["coord"], rig["printer"], rig["clock"]
    printer._temps["h0"] = [25.0, 0.0]
    printer._heat_start.pop("h0", None)

    def external_abort():
        printer._heat_start.pop("h0", None)
        printer._temps["h0"] = [210.0, 210.0]     # coincidentally lands in band the same instant
        coord.scheduler.cancel_all("external abort")

    clock.schedule(clock.now() + 0.5, external_abort)
    assert not coord.motion_executor.heater_ready("h0", 210.0, "probe", coord.config.heat_timeout_s, coord.config.ready_band_c).ok


def test_heater_ready_corrects_commanded_target_even_when_current_in_band(rig):
    """Item 3b: when current temperature is already within band of the requested target but the
    commanded (printer-side) target differs, the target must still be corrected rather than treating
    the head as ready with a stale commanded target."""
    coord, printer, clock = rig["coord"], rig["printer"], rig["clock"]
    printer._temps["h0"] = [210.0, 180.0]
    printer._heat_start.pop("h0", None)
    t0 = clock.now()
    assert coord.motion_executor.heater_ready("h0", 210.0, "probe", coord.config.heat_timeout_s, coord.config.ready_band_c).ok
    assert clock.now() - t0 < 5.0                     # no timeout: corrected promptly
    cur, tgt = printer.snapshot().temps["h0"]
    assert tgt == 210.0
