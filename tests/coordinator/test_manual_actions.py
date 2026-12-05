"""Manual preparation uses the same receipts and holds as automatic selection."""
import pytest


def test_prepare_direct_mounts_parks_and_heats_without_feeder_or_load_evidence(rig):
    c, p = rig['coord'], rig['printer']
    before = c.loaded.get('h2')
    result = c.prepare_direct('h2', 215)
    assert result.ok, result.reason
    assert [call[0] for call in p.calls] == ['select_head', 'park', 'set_temp']
    assert p.snapshot().temps['h2'][1] == 215
    assert c.loaded.get('h2') == before
    assert rig['unit'].moves == []
    assert c.operation_manager.statuses() == ()
    assert p.operation_s is None


@pytest.mark.parametrize('action', ['select_head', 'park'])
def test_prepare_direct_stops_before_heat_on_action_failure(rig, action):
    c, p = rig['coord'], rig['printer']
    p.fail_next(action, motion='unknown', reason='barrier missing')
    result = c.prepare_direct('h2', 215)
    assert not result.ok
    assert not any(call[0] == 'set_temp' for call in p.calls)
    assert p.operation_s is None
    assert rig['unit'].moves == []
    if action == 'park':
        assert c.operation_manager.motion_holds()
        assert not c.prepare_direct('h2', 215).ok


def test_prepare_direct_cannot_relabel_or_handle_an_ace_loaded_head(rig):
    c = rig['coord']
    assert c.select_tool(0).ok
    before = list(rig['printer'].calls)
    result = c.prepare_direct('h0', 215)
    assert not result.ok and 'unload it first' in result.reason and 'OPENACE_' not in result.reason
    assert rig['printer'].calls == before


def test_prepare_direct_exception_balances_printer_and_does_not_leave_active_workflow(rig):
    c, p = rig['coord'], rig['printer']
    def broken(head, op):
        raise RuntimeError('manual park failed internally')
    p.park = broken
    with pytest.raises(RuntimeError, match='manual park failed internally'):
        c.prepare_direct('h2', 215)
    assert p.operation_s is None
    assert not any(row.state == 'active' for row in c.operation_manager.statuses())
    assert not any(call[0] == 'set_temp' for call in p.calls)


def test_manual_prime_waits_for_failed_completion_not_just_submission(rig):
    c, p = rig['coord'], rig['printer']
    assert c.prepare_direct('h2', 215).ok
    p.fail_next('extrude', motion='unknown', reason='prime barrier missing')
    result = c.complete_direct('h2', 20, 10)
    assert not result.ok and result.primed_mm == 0
    assert c.loaded.get('h2').state == 'unknown'
    assert c.operation_manager.motion_holds()
    assert len([row for row in p.calls if row[0] == 'extrude']) == 1
    assert p.operation_s is None


def test_manual_prime_clean_rejection_retains_operator_confirmed_filament(rig):
    from openace.interfaces.types import OpResult
    c, p = rig['coord'], rig['printer']
    assert c.prepare_direct('h2', 215).ok
    original = p.extrude
    calls = []
    def extrude(head, mm, op):
        calls.append(mm)
        return original(head, mm, op) if len(calls) == 1 else OpResult(False, op, 'step rejected')
    p.extrude = extrude
    result = c.complete_direct('h2', 25, 10)
    assert not result.ok and result.primed_mm == 10
    assert c.loaded.get('h2').verified
    assert c.loaded.get('h2').destination.is_direct
    assert not c.operation_manager.statuses()
    assert calls == [10, 10]


@pytest.mark.parametrize('temperature', [float('nan'), float('inf'), 0, -1, 301])
def test_prepare_invalid_temperature_is_refused_before_motion(rig, temperature):
    c, p = rig['coord'], rig['printer']
    result = c.prepare_direct('h2', temperature)
    assert not result.ok and p.calls == [] and not rig['unit'].moves


def test_manual_prime_callback_can_finish_operation_without_a_stale_handle_write(rig):
    from openace.interfaces.types import OpResult
    c, p = rig['coord'], rig['printer']
    assert c.prepare_direct('h2', 215).ok
    def interrupted(head, mm, sub):
        c.abort(sub.split(':prime:', 1)[0], 'manual load interrupted', head)
        return OpResult(True, sub)
    p.extrude = interrupted
    result = c.complete_direct('h2', 25, 10)
    assert not result.ok and not result.loaded
    assert not any(row.state == 'active' for row in c.operation_manager.statuses())
    assert p.operation_s is None


def test_a_completed_hand_load_sets_last_through(rig):
    """PURGE-02 §D: OPENACE_LOAD_DIRECT DONE=1 is a verified load commit."""
    c = rig['coord']
    assert c.prepare_direct('h2', 250).ok
    assert c.complete_direct('h2', 20, 10).ok
    assert c.loaded.last_through('h2') == {"material": "ABS", "color": "101010", "additional_colors": [],
                                           "appearance": None, "nozzle_temp": 250}
