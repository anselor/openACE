"""PERF-01 Part A (docs/design/2026-12-10-perf01-same-tool-and-status-cache.md): a T<n> for the tool already loaded,
selected and mounted, with nothing else to do, is a true no-op: no operation, no heater, no tool change, no assist
change. Anything else takes the full path, as before."""
from openace.model.maps import JobMap
from openace.model.topology import Destination

ALREADY_LOADED = "already_loaded"
MOVING = ("select_head", "park", "set_temp", "finish_load", "tip_heat", "extrude")


def loaded(rig):
    coord = rig["coord"]
    out = coord.select_tool(0)
    assert out.ok, out.reason
    return coord


def calls_since(printer, start):
    return [c[0] for c in printer.calls[start:] if c[0] in MOVING]


def test_1_same_tool_at_idle_is_a_no_op_and_leaves_the_heater_alone(rig):
    """Spec Part A tests 1/2 (coordinator half). Someone set the head to 230; a re-select of T0 does not touch it,
    opens no operation and moves nothing."""
    coord, printer = loaded(rig), rig["printer"]
    printer.set_temp("h0", 230.0, "external")
    rig["clock"].advance(1.0)
    start, seq = len(printer.calls), rig["unit"].snapshot().seq
    opened = len(list(coord.operation_manager.statuses()))
    out = coord.select_tool(0)
    assert out.ok and out.stage == ALREADY_LOADED, out
    assert calls_since(printer, start) == [], printer.calls[start:]
    assert printer.snapshot().temps["h0"][1] == 230.0
    assert rig["unit"].snapshot().seq == seq
    assert len(list(coord.operation_manager.statuses())) == opened


def test_3_guard_active_but_not_mounted_takes_the_full_path(rig):
    coord, printer = loaded(rig), rig["printer"]
    printer.mounted_override["h0"] = False
    out = coord.select_tool(0)
    assert out.stage != ALREADY_LOADED, out


def test_4_guard_a_held_tail_takes_the_full_path(rig):
    """RB-31 B4: a re-select releases a held tail; never skipped."""
    coord = loaded(rig)
    coord._on_tail = lambda d: True
    out = coord.select_tool(0)
    assert out.stage != ALREADY_LOADED, out


def test_6_guard_a_changed_mapping_takes_the_full_path(rig):
    coord = loaded(rig)
    coord.set_job(JobMap({}, {0: Destination("h0", "ace0", 1)}), coord.expectations)
    out = coord.select_tool(0)
    assert out.stage != ALREADY_LOADED, out


def test_7_a_pause_record_for_this_job_takes_the_full_path_even_though_supersede_clears_it(rig):
    """Review A1: `_supersede_pause` clears `self.paused` (through resume()) before the no-op check; the check
    reads the `paused` captured before it."""
    coord = loaded(rig)
    coord.paused = {"tool": 0, "destination": "h0<-ace0:0", "stage": "feed", "reason": "x", "head": "h0",
                    "job": 0}
    out = coord.select_tool(0)
    assert out.stage != ALREADY_LOADED, out


def test_8_guard_in_a_print_with_no_assist_owner_the_full_path_runs(rig):
    coord = loaded(rig)
    coord.config.print_active = lambda: True
    coord._print_assist = lambda d: True
    assert "h0" not in coord.buffer_owners
    out = coord.select_tool(0)
    assert out.stage != ALREADY_LOADED, out


def test_10_guard_after_a_restart_the_first_same_tool_t_takes_the_full_path(rig):
    """current_tool is None after a restart: the first T re-establishes the head once."""
    coord = loaded(rig)
    coord.current_tool = None
    out = coord.select_tool(0)
    assert out.ok and out.stage != ALREADY_LOADED, out
    out = coord.select_tool(0)
    assert out.stage == ALREADY_LOADED, out
