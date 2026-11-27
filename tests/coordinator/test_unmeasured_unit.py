"""End-to-end contracts for units which cannot report filament travel."""
from dataclasses import replace

from openace.interfaces.types import AssistCaps, ASSIST_BUFFER
from openace.model.loaded import Evidence, HeadLoad
from openace.model.topology import Destination


def _unmeasured(rig, assist=False):
    unit = rig["unit"]
    caps = unit.capabilities()
    unit.declare(
        measures_travel=False,
        assist=(AssistCaps(kind=ASSIST_BUFFER, bounded=True,
                           required_while_loading=True)
                if assist else AssistCaps()),
    )
    return rig["coord"], unit, rig["printer"]


def _forbid_progress(monkeypatch):
    """An unmeasured workflow must never turn commanded distance into observed progress."""
    from openace.coordinator.edge_feed import MotionProgress

    def forbidden(*_args, **_kwargs):
        raise AssertionError("MotionProgress used for an unmeasured unit")

    monkeypatch.setattr(MotionProgress, "__init__", forbidden)


def _assert_no_learning(coord, saved):
    assert saved == []
    assert not coord.adaptive_status.get("learned")


def _adaptive_ready(rig, op="unmeasured"):
    coord, unit, printer = rig["coord"], rig["unit"], rig["printer"]
    printer._active = "h0"
    coord.operation_manager.ensure(op, "h0")
    assert coord.operation_manager.reservations.acquire(["head:h0", "printer:motion", "unit:ace0"], op)
    return coord, unit, printer


def test_unmeasured_load_arrives_on_fresh_edge_then_captures_and_purges(rig, monkeypatch):
    coord, unit, printer = _unmeasured(rig)
    _forbid_progress(monkeypatch)
    saved = []
    coord.config.save_learned_path = lambda *args: saved.append(args)

    outcome = coord.select_tool(0)

    assert outcome.ok, outcome
    assert rig["loaded"].get("h0").destination == Destination("h0", "ace0", 0)
    assert printer.snapshot().sensors["h0"] is True
    assert sum(mm for head, mm, _op in printer.extrudes if head == "h0") == 23
    assert printer.last_purge_mm3 is not None
    _assert_no_learning(coord, saved)


def test_unmeasured_buffer_assist_load_uses_sensor_edge_not_travel(rig, monkeypatch):
    coord, unit, printer = _unmeasured(rig, assist=True)
    _forbid_progress(monkeypatch)

    outcome = coord.select_tool(0)

    assert outcome.ok, outcome
    assert printer.snapshot().sensors["h0"] is True
    assert any(call[0] == "assist_on" for call in unit.calls)


def test_unmeasured_swap_unloads_then_loads_without_learning(rig, monkeypatch):
    coord, unit, printer = _unmeasured(rig)
    _forbid_progress(monkeypatch)
    saved = []
    coord.config.save_learned_path = lambda *args: saved.append(args)
    assert coord.select_tool(0).ok

    outcome = coord.select_tool(1)

    assert outcome.ok, outcome
    assert rig["loaded"].get("h0").destination == Destination("h0", "ace0", 1)
    assert any(kind == "retract" and slot == 0 for kind, slot, _mm, _op in unit.moves)
    assert any(kind == "feed" and slot == 1 for kind, slot, _mm, _op in unit.moves)
    _assert_no_learning(coord, saved)


def test_unmeasured_unload_only_completes_without_learning(rig, monkeypatch):
    coord, unit, _printer = _unmeasured(rig)
    _forbid_progress(monkeypatch)
    saved = []
    coord.config.save_learned_path = lambda *args: saved.append(args)
    assert coord.select_tool(0).ok

    outcome = coord.unload_head("h0")

    assert outcome.ok, outcome
    assert rig["loaded"].get("h0").state == "empty"
    _assert_no_learning(coord, saved)


def test_unmeasured_recovery_after_device_fault(rig):
    coord, unit, _printer = _unmeasured(rig)
    unit.declare(recovers_errors=True)
    unit.set_fault(0, "simulated jam")
    outcome = coord.select_tool(0)
    assert not outcome.ok

    report = coord.recover("h0")

    assert report.ok, report.questions
    assert any(call[0] == "stop" for call in unit.calls)


def test_unmeasured_adaptive_discovery_is_refused_without_motion_or_learning(rig):
    coord, unit, printer = _unmeasured(rig, assist=True)
    _adaptive_ready(rig, "unmeasured-discovery")
    saved = []
    coord.config.save_learned_path = lambda *args: saved.append(args)
    target = Destination("h0", "ace0", 0)
    before = list(unit.moves)

    sources = coord._adaptive_sources(target)
    reason = coord._adaptive_arrive(
        target, None, {}, [target, Destination("h0", "ace0", 1)],
        "unmeasured-discovery")

    assert sources == []
    assert "telemetry" in reason.lower()
    assert unit.moves == before
    _assert_no_learning(coord, saved)


def test_unmeasured_measure_begin_is_refused_without_motion(rig):
    coord, unit, _printer = _unmeasured(rig, assist=True)
    before = list(unit.moves)

    outcome = coord.measure("measure_begin", unit="ace0", slot=0,
                            probe_unit="ace0", probe_slot=1, confirm=True,
                            ace_limit=200, probe_limit=20, granularity=5, margin=10)

    assert not outcome.ok
    assert "measure travel" in outcome.reason.lower()
    assert unit.moves == before


def test_unmeasured_adaptive_probe_and_backoff_refuse_without_motion(rig):
    coord, unit, _printer = _unmeasured(rig, assist=True)
    _adaptive_ready(rig)
    destination = Destination("h0", "ace0", 0)
    frozen = coord._adaptive_freeze(destination)
    before = list(unit.moves)

    probe = coord._adaptive_probe(destination, "unmeasured", 1, frozen=frozen)
    backoff = coord._adaptive_backoff(destination, "unmeasured", 1, 50, frozen=frozen)

    assert "telemetry" in probe["reason"].lower()
    assert "telemetry" in backoff["reason"].lower()
    assert unit.moves == before


def test_unmeasured_edge_feed_rejects_an_already_present_inlet_without_motion(rig):
    coord, unit, printer = _unmeasured(rig)
    printer.set_sensor("h0", True)
    before = list(unit.moves)

    outcome = coord.select_tool(0)

    assert not outcome.ok
    assert "already" in outcome.reason.lower() or "present" in outcome.reason.lower()
    assert unit.moves == before
