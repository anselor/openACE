"""TIP-02 step 1 (spec 2026-12-05 §6 step 1): one INFO line per host stop and per inlet-edge stop, so
a hardware trace names who stopped an assist. Logging only; no behaviour change."""
import logging

from tests.coordinator.test_rollback_unload import configured, edge_on_retract


def _lines(caplog, needle):
    return [r.getMessage() for r in caplog.records if r.levelno == logging.INFO and needle in r.getMessage()]


def test_every_host_stop_logs_its_op_slot_label_kind_and_caller(rig, caplog):
    c, u = rig["coord"], rig["unit"]
    c.config.slot_text = lambda unit, slot: "ACE A slot %d" % (slot + 1) if unit == "ace0" else unit
    caplog.set_level(logging.INFO)
    ticket = c.motion_executor.begin_stop(u, 1, "probe:stop", assist=True)
    c.motion_executor.finish_stop(ticket)
    lines = _lines(caplog, "probe:stop")
    assert lines, caplog.text
    line = lines[0]
    assert "ACE A slot 2" in line and "ace0:1" in line          # the label, and the id for diagnosis
    assert "assist-off" in line
    assert "test_every_host_stop_logs_its_op_slot_label_kind_and_caller" in line   # the caller


def test_a_plain_stop_is_logged_as_a_stop_not_an_assist_off(rig, caplog):
    c, u = rig["coord"], rig["unit"]
    caplog.set_level(logging.INFO)
    c.motion_executor.stop(u, 0, "probe:plain")
    line = _lines(caplog, "probe:plain")[0]
    assert "assist-off" not in line and " stop " in line
    assert "ace0 slot 1" in line                       # no label provider: the id-based fallback
    assert "_confirmed_stop" not in line and "test_a_plain_stop" in line


def test_the_inlet_edge_stop_logs_the_phase_and_the_extruder_travel_since_tip_shaping(rig, caplog):
    c, u, p = configured(rig)
    c.config.slot_text = lambda unit, slot: "ACE A slot %d" % (slot + 1)
    positions = iter([10.0] + [-31.5] * 50)
    p.extruder_position = lambda head: next(positions)
    edge_on_retract(rig, p)
    real = p.run_tip_segment
    def segment(head, moves, op):
        result = real(head, moves, op)
        if any(m[0] == -100 for m in moves):
            p.set_sensor("h0", False)                   # the clear edge arrives during the armed pulls
        return result
    p.run_tip_segment = segment
    caplog.set_level(logging.INFO)
    out = c.select_tool(1)
    assert out.ok, out
    lines = _lines(caplog, "inlet-edge stop")
    assert lines, caplog.text
    assert "phase tip_shape" in lines[0]
    assert "ACE A slot 1" in lines[0]
    assert "-41.5 mm" in lines[0]                       # -31.5 - 10.0 since the tip shape began


def test_the_inlet_edge_stop_says_unknown_when_the_target_has_no_extruder_position(rig, caplog):
    c, u, p = configured(rig)
    real = p.run_tip_segment
    def segment(head, moves, op):
        result = real(head, moves, op)
        if any(m[0] == -100 for m in moves):
            p.set_sensor("h0", False)
        return result
    p.run_tip_segment = segment
    caplog.set_level(logging.INFO)
    assert c.select_tool(1).ok
    line = _lines(caplog, "inlet-edge stop")[0]
    assert "extruder travel since tip shaping began unknown" in line
