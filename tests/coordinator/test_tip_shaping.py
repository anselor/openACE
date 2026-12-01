"""TIP-01 step 6: openACE's own tip shaping in the coordinator (T7, T7b, T8, T9 and the coordinator
side of T6), on the simulator rig."""
import pytest

from openace.coordinator.typed_failure import OutcomeClass as C
from openace.domain import tip_recipe as tr


def loaded(rig):
    c = rig["coord"]
    assert c.select_tool(0).ok
    rig["unit"].moves.clear()
    rig["printer"].retracts.clear()
    rig["printer"].tip_log = []
    return c


def record_hooks(c, log, on="", off=""):
    def assist_on():
        log.append(("assist_on",))
        return on
    def assist_off():
        log.append(("assist_off",))
        return off
    c.rollback_assist_on = assist_on
    c.rollback_assist_off = assist_off


def journal(rig, c, on="", off=""):
    """One ordered log of hook calls and printer tip primitives."""
    log = []
    p = rig["printer"]
    record_hooks(c, log, on, off)
    for name in ("save_tip_state", "restore_tip_state"):
        real = getattr(p, name)
        def wrapped(head, op, real=real, name=name):
            log.append((name,))
            return real(head, op)
        setattr(p, name, wrapped)
    real_segment = p.run_tip_segment
    def segment(head, moves, op):
        log.append(("segment", tuple(m[0] for m in moves)))
        return real_segment(head, moves, op)
    p.run_tip_segment = segment
    return log


def test_pla_runs_its_segments_with_the_assist_armed_at_its_barrier(rig):
    c = loaded(rig)
    log = journal(rig, c)
    out = c.select_tool(1)
    assert out.ok, out
    # armed at the recipe's barrier after the re-plunge, never before it (TIP-01 review)
    assert log == [("save_tip_state",), ("segment", (20, 10, -35, -5, 25, 15)), ("assist_on",),
                   ("segment", (-35, -5, -100)), ("assist_off",), ("restore_tip_state",)]
    assert c.tip_last["result"] == "done" and c.tip_last["profile"] == "recipe:pla"
    assert c.tip_last["net_mm"] == 110 and c.tip_last["head_label"] == "Head 1"
    # the remainder retract is built on the profile's own net: 100 + 23 + 10 - 110 = 23 -> pull-back
    assert rig["printer"].tip_heats[-1][:2] == ("h0", 250.0)


def test_a_user_profile_without_a_marker_still_arms_before_its_first_pull(rig):
    c = loaded(rig)
    c.tip_book.user["mine"] = tr.Profile("mine", tr.parse_moves("10@600,-20@1200,5@300,-100@1500"))
    c.tip_book.slots["ace0:0"] = "mine"
    log = journal(rig, c)
    assert c.select_tool(1).ok
    assert [e[0] for e in log] == ["save_tip_state", "segment", "assist_on", "segment", "assist_off",
                                   "restore_tip_state"]
    assert log[3] == ("segment", (-20, 5, -100))


def test_t9_no_macro_path_is_ever_called(rig):
    c = loaded(rig)
    assert c.select_tool(1).ok
    assert not any(call[0] == "unload_prep" for call in rig["printer"].calls)
    assert any(call[0] == "tip_segment" for call in rig["printer"].calls)


def test_t7b_an_arming_failure_never_sends_the_pull(rig):
    c = loaded(rig)
    log = journal(rig, c, on="rollback assist could not be armed: unit busy")
    out = c.select_tool(1)
    assert not out.ok
    assert "rather than pulling unassisted" in out.reason
    assert log == [("save_tip_state",), ("segment", (20, 10, -35, -5, 25, 15)), ("assist_on",),
                   ("restore_tip_state",)]
    assert c.tip_last["result"] == "failed"


def test_t7b_an_arming_failure_during_a_stop_is_a_stop(rig):
    c = loaded(rig)
    log = []
    def assist_on():
        log.append("on")
        c.request_abort("stopped by the operator")
        return "rollback assist could not be armed: stopping"
    record_hooks(c, [])
    c.rollback_assist_on = assist_on
    out = c.select_tool(1)
    assert not out.ok
    assert c.tip_last["result"] == "stopped"
    assert not any(e[0] == "segment" and e[3][0][0] < 0 for e in rig["printer"].tip_log
                   if e[0] == "segment")


def test_t8_a_stop_during_segment_two_disarms_then_restores(rig):
    c = loaded(rig)
    log = journal(rig, c)
    p = rig["printer"]
    real = p.run_tip_segment
    calls = {"n": 0}
    def segment(head, moves, op):
        calls["n"] += 1
        if calls["n"] == 2:
            c.request_abort("stopped by the operator")     # the checkpoint between moves raises
            # what the adapter reports: the checkpoint raised, and the barrier after it completed
            p.fail_next("tip_segment", reason="openace: stopped", motion="stopped", submitted=True)
        return real(head, moves, op)
    p.run_tip_segment = segment
    out = c.select_tool(1)
    assert not out.ok
    names = [e[0] for e in log]
    assert names[-2:] == ["assist_off", "restore_tip_state"]          # off, then restore, last
    assert names.count("segment") == 2
    assert c.tip_last["result"] == "stopped"
    # The stop reached the coordinator before the simulator's completion event, so the motion of that
    # segment is not yet proved finished: the extruder hold is on THAT segment's submission.
    (op, _reason), = c.operation_manager.motion_holds()
    assert c.operation_manager.records.get(op).motion_hold.submission_id == op + ":tip:1"
    assert C.OPERATOR_ABORT in c.unload_status["failure_classes"] or c.unload_status["failure_classes"] == ["operator_abort"]


def test_t8_a_failure_in_segment_two_disarms_restores_and_holds_that_submission(rig):
    c = loaded(rig)
    log = journal(rig, c)
    p = rig["printer"]
    real = p.run_tip_segment
    calls = {"n": 0}
    def segment(head, moves, op):
        calls["n"] += 1
        if calls["n"] == 2:
            p.fail_next("tip_segment", reason="extruder error")
        return real(head, moves, op)
    p.run_tip_segment = segment
    out = c.select_tool(1)
    assert not out.ok and "tip shaping failed: extruder error" in out.reason
    assert [e[0] for e in log][-2:] == ["assist_off", "restore_tip_state"]
    assert c.tip_last["result"] == "failed"
    held = c.operation_manager.motion_holds()
    assert held and "tip shaping has no completed motion barrier" in held[0][1]


def test_t8_after_a_shutdown_neither_disarm_nor_restore_is_sent(rig):
    c = loaded(rig)
    log = journal(rig, c)
    p = rig["printer"]
    real = p.run_tip_segment
    def segment(head, moves, op):
        if len([e for e in log if e[0] == "segment"]) == 1:
            p.shut_down = True
            p.fail_next("tip_segment", reason="shutdown", motion="unknown")
        return real(head, moves, op)
    p.run_tip_segment = segment
    out = c.select_tool(1)
    assert not out.ok
    names = [e[0] for e in log]
    assert "assist_off" not in names and "restore_tip_state" not in names


def test_a_stop_during_heating_ends_as_stopped_before_any_move(rig):
    c = loaded(rig)
    log = journal(rig, c)
    p = rig["printer"]
    real = p.heat_and_settle
    def heat(*args, **kwargs):
        c.request_abort("stopped by the operator")
        p.fail_next("tip_heat", reason="stopped while heating", stopped=True)
        return real(*args, **kwargs)
    p.heat_and_settle = heat
    out = c.select_tool(1)
    assert not out.ok
    assert c.tip_last["result"] == "stopped"
    assert log == []                       # nothing saved, nothing moved


def test_a_heating_timeout_fails_before_any_move(rig):
    c = loaded(rig)
    log = journal(rig, c)
    rig["printer"].fail_next("tip_heat", reason="head h0 did not settle at 250 C within 300 s")
    out = c.select_tool(1)
    assert not out.ok and "did not settle" in out.reason
    assert log == [] and c.tip_last["result"] == "failed"


def test_cooling_uses_the_cooling_timeout(rig):
    from openace.model.loaded import FilamentIdentity
    rig["coord"].identities["ace0:0"] = FilamentIdentity("PETG", "#000000", 250, 80)
    c = loaded(rig)
    rig["printer"]._temps["h0"] = [250.0, 250.0]
    rig["printer"]._heat_start.pop("h0", None)
    assert c.select_tool(1).ok
    head, target, timeout = rig["printer"].tip_heats[-1]
    assert (target, timeout) == (235.0, c.config.tip_cool_timeout_s)


def test_a_profile_that_does_not_fit_the_head_is_refused_before_heating(rig):
    from openace.domain.tip_recipe import HeadLimits
    c = loaded(rig)
    p = rig["printer"]
    p.tip_limit_values = {h: HeadLimits("Head %d" % (i + 1), 80.0, 120.0, 100.0, 23.0, 10.0, 170.0, 300.0)
                          for i, h in enumerate(("h0", "h1", "h2"))}
    out = c.select_tool(1)
    assert not out.ok and out.stage == "preflight"
    assert "move 9 (-100 mm) exceeds max_extrude_only_distance 80" in out.reason
    assert not getattr(p, "tip_heats", [])


def test_an_unloadable_recipe_refuses_every_unload_with_its_reason(rig):
    from openace.model.tip_profiles import TipProfileBook
    c = loaded(rig)
    c.tip_book = TipProfileBook(None, "the tip-shaping recipe file could not be read: gone")
    out = c.select_tool(1)
    assert not out.ok and "could not be read: gone" in out.reason


def test_tip_stop_pending_only_while_a_tip_shape_runs(rig):
    c = loaded(rig)
    assert c.tip_stop_pending() == ""
    seen = []
    p = rig["printer"]
    real = p.run_tip_segment
    def segment(head, moves, op):
        seen.append(c.tip_stop_pending())
        c.request_abort("stopped by the operator")
        seen.append(c.tip_stop_pending())
        return real(head, moves, op)
    p.run_tip_segment = segment
    c.select_tool(1)
    assert seen[0] == "" and "stopped by the operator" in seen[1]
    assert c.tip_running() is None


def test_a_shape_refused_on_this_head_at_start_up_refuses_the_unload(rig):
    c = loaded(rig)
    c.tip_book.refused[("recipe:pla", "h0")] = "PLA tip shape not usable on Head 1: move 7 (55 mm/s) is too fast"
    out = c.select_tool(1)
    assert not out.ok and out.stage == "preflight"
    assert "PLA tip shape not usable on Head 1" in out.reason


def test_every_park_first_asks_the_target_to_home_x_and_y(rig):
    """Owner, 2026-12-01: the core asks the target to home; it never names a macro."""
    c = loaded(rig)
    p = rig["printer"]
    asked = []
    def home_axes(head, axes, op):
        asked.append((head, tuple(axes)))
        return p._action("home", head, op, {"homed": []}, 0.1)
    p.home_axes = home_axes
    p.calls.clear()
    assert c.select_tool(1).ok
    assert asked and asked[0] == ("h0", ("x", "y"))
    names = [n for n, _h, _o in p.calls]
    assert names.index("home") < names.index("park")


def test_a_homing_failure_is_the_parks_failure_and_nothing_moves_filament(rig):
    c = loaded(rig)
    p = rig["printer"]
    p.home_axes = lambda head, axes, op: p._action("home", head, op, None, 0.1)
    p.fail_next("home", reason="the printer is not homed during a print; openACE will not home mid-print")
    rig["unit"].moves.clear()
    out = c.select_tool(1)
    assert not out.ok and out.stage == "park" and "will not home mid-print" in out.reason
    assert not rig["unit"].moves and not any(n == "park" for n, _h, _o in p.calls[-3:])


@pytest.mark.parametrize("remembered,expected", [(None, "recipe:pla"), (230.0, "recipe:soft"),
                                                 (260.0, "recipe:abs")])
def test_a_cold_idle_unload_with_no_material_reads_the_last_print_target_else_250(rig, remembered, expected):
    """TIP-01 review: a cold head's 0 target says nothing about its filament."""
    from openace.model.loaded import FilamentIdentity
    rig["coord"].identities["ace0:0"] = FilamentIdentity("", "#000000", 210, 60)
    c = loaded(rig)
    p = rig["printer"]
    p._temps["h0"] = [25.0, 0.0]
    p._heat_start.pop("h0", None)
    c.last_print_target = lambda head: remembered
    seen = []
    real = c.tip_book.select
    c.tip_book.select = lambda *a: (seen.append(a[3]), real(*a))[1]
    c.select_tool(1)
    assert seen and seen[0] == (remembered or 250.0)
    assert c.tip_last["profile"] == expected
