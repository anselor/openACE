"""TEST-01: the pause's assist-off stops only the assist no live operation owns.

A paused print turns its unbounded feed assist off (nothing pulls). The print-state poll that does it
can land in any reactor yield, including the start window of an assist that a person's own load or
unload just turned on. That assist belongs to the running operation; stopping it there refused the
person's unload ("assist start was not acknowledged"). These tests force the poll into that window
instead of hoping a timer lands there.
"""
import pytest

from tests.klipper.test_full_extra import rig, Rig  # noqa: F401
from tests.klipper.test_pause_record_is_not_a_gate import paused_on_a_failed_file_change, settle_head
from tests.klipper.test_start_boundary import vendor_printer
from tests.klipper.test_native_resume_request import install


def poll_inside_assist_start(r, monkeypatch, direction):
    """Run the lifecycle poll as the FIRST evaluation of the pause, right after the unit accepted an
    assist start in `direction` and before its acknowledgement is waited for."""
    driver = r.obj.units['ace0'].driver
    real = driver.assist
    seen = []

    def assist(slot, on, op_id, direction_='feed', purpose=None, **kwargs):
        kwargs.setdefault('direction', direction_)
        result = real(slot, on, op_id, purpose=purpose, **kwargs)
        if on and kwargs['direction'] == direction and not seen:
            r.obj._reconcile_print_state()                # a paused poll lands right here
            owner = r.obj.coordinator.buffer_owners.get('h0')
            seen.append((owner.owner_id if owner else None, owner.direction if owner else None))
        return result
    monkeypatch.setattr(driver, 'assist', lambda slot, on, op_id, direction='feed', purpose=None, **kw:
                        assist(slot, on, op_id, direction, purpose, **kw))
    return seen


def test_poll_inside_an_unloads_assist_start_on_a_paused_print_leaves_it_on(rig, tmp_path, monkeypatch):
    r, pr, events, record = paused_on_a_failed_file_change(rig, tmp_path, monkeypatch)
    settle_head(r)
    seen = poll_inside_assist_start(r, monkeypatch, 'rollback')
    r.run('OPENACE_UNLOAD HEAD=h0')
    assert seen, 'the unload never started its rollback assist'
    owner_id, direction = seen[0]
    assert owner_id is not None and direction == 'rollback', 'the poll stopped the unload\'s own assist'
    assert r.obj.store.loaded.get('h0').verified_empty
    assert pr.is_paused


def test_poll_inside_a_loads_assist_start_on_a_paused_print_leaves_it_on(rig, tmp_path, monkeypatch):
    r, pr, events, record = paused_on_a_failed_file_change(rig, tmp_path, monkeypatch)
    settle_head(r)
    seen = poll_inside_assist_start(r, monkeypatch, 'feed')
    r.run('OPENACE_SELECT TOOL=0')
    assert seen, 'the load never started its feed assist'
    owner_id, direction = seen[0]
    assert owner_id is not None and direction == 'feed', 'the poll stopped the load\'s own assist'
    assert r.obj.store.loaded.get('h0').verified
    assert pr.is_paused


def printing_with_assist(rig, tmp_path):
    """A print running on h0 <- ace0:0 with the print's own feed assist on (handed off by its load)."""
    r = rig()
    r.setup_map()
    pr, events, name = vendor_printer(r, tmp_path)
    install(r, pr, events, 'M24')
    (tmp_path / name).write_text('T0\nG1 X1 Y2\n')
    r.run('SDCARD_PRINT_FILE FILENAME="%s"' % name)
    r.printer.lookup_object('extruder').get_heater().set_temp(210)
    r.printer.lookup_object('virtual_sdcard').run_sd_line(r.printer.lookup_object('gcode'), 'T0')
    owner = r.obj.coordinator.buffer_owners.get('h0')
    assert owner is not None and owner.state == 'enabled' and owner.abort_scope is None, owner
    return r, pr, events


def pause(r):
    r.printer.lookup_object('print_stats').note_pause()
    r.obj._reconcile_print_state()


def printing(r):
    r.printer.lookup_object('print_stats').note_start()
    r.obj._reconcile_print_state()


def test_a_pause_still_stops_the_prints_own_feed_assist(rig, tmp_path):
    r, pr, events = printing_with_assist(rig, tmp_path)
    pause(r)
    assert 'h0' not in r.obj.coordinator.buffer_owners
    assert r.obj.store.loaded.get('h0').verified       # a confirmed assist-off keeps the load record


def test_every_paused_poll_stops_assist_an_ended_operation_left_on(rig, tmp_path, caplog):
    """No evaluate-once latch: an assist that an operation leaves enabled when it ends, while the
    print stays paused, goes off at the next poll instead of feeding without bound. Only the log line
    is latched."""
    import logging
    r, pr, events = printing_with_assist(rig, tmp_path)
    coordinator = r.obj.coordinator
    pause(r)
    assert 'h0' not in coordinator.buffer_owners
    # An operation that ends without handing its assist back or stopping it.
    printing(r)
    r.printer.lookup_object('virtual_sdcard').run_sd_line(r.printer.lookup_object('gcode'), 'T0')
    owner = coordinator.buffer_owners.get('h0')
    assert owner is not None
    r.printer.lookup_object('print_stats').note_pause()
    owner.abort_scope = 'select-that-ended'
    stops = []
    real = coordinator.stop_buffers
    coordinator.stop_buffers = lambda *a, **k: stops.append(k.get('owner_ids'))      # the stop fails
    caplog.set_level(logging.INFO)
    r.obj._reconcile_print_state()
    r.obj._reconcile_print_state()
    assert stops == [{owner.owner_id}, {owner.owner_id}], 'every paused poll re-evaluates'
    assert len([m for m in caplog.messages if 'switching off feed assist' in m]) == 1, caplog.messages
    coordinator.stop_buffers = real
    r.obj._reconcile_print_state()
    assert 'h0' not in coordinator.buffer_owners


def test_a_selection_that_borrowed_the_prints_assist_owns_it_while_it_runs(rig, tmp_path, monkeypatch):
    """A selection borrows the print's persistent owner (same destination, no change). For its
    duration that owner is the selection's: a paused poll landing inside it leaves it on."""
    r, pr, events = printing_with_assist(rig, tmp_path)
    coordinator = r.obj.coordinator
    r.printer.lookup_object('print_stats').note_pause()     # paused, and no poll has run yet
    owner = coordinator.buffer_owners.get('h0')
    real = coordinator._preflight
    seen, calls = [], []
    def preflight(*a, **k):
        calls.append(1)
        if len(calls) == 2:                      # the check after the lease was borrowed
            r.obj._reconcile_print_state()
            seen.append(coordinator.buffer_owners.get('h0') is owner and owner.borrowed_by)
        return real(*a, **k)
    monkeypatch.setattr(coordinator, '_preflight', preflight)
    out = coordinator.select_tool(0)
    assert seen and seen[0], 'the poll stopped the assist the selection borrowed'
    assert out.ok, out
    assert coordinator.buffer_owners.get('h0') is None or coordinator.buffer_owners['h0'].borrowed_by is None


def paused_unload_with_fault(rig, tmp_path, monkeypatch, units):
    """A fault pause lands inside the start window of a person's unload on the paused print."""
    r, pr, events, record = paused_on_a_failed_file_change(rig, tmp_path, monkeypatch)
    settle_head(r)
    monkeypatch.setattr(r.obj, '_verified_pause', lambda gcmd: True)
    driver = r.obj.units['ace0'].driver
    real = driver.assist
    seen = []
    def assist(slot, on, op_id, direction='feed', purpose=None, **kwargs):
        result = real(slot, on, op_id, direction=direction, purpose=purpose, **kwargs)
        if on and direction == 'rollback' and not seen:
            r.obj._pause_print_for_fault('a fault elsewhere', units=units)
            seen.append(r.obj.coordinator.buffer_owners.get('h0') is not None)
        return result
    monkeypatch.setattr(driver, 'assist', assist)
    return r, seen


def test_a_fault_pause_on_another_unit_leaves_a_persons_unload_alone(rig, tmp_path, monkeypatch):
    r, seen = paused_unload_with_fault(rig, tmp_path, monkeypatch, ('ace9',))
    r.run('OPENACE_UNLOAD HEAD=h0')
    assert seen == [True], 'a fault on another unit stopped the unload\'s assist'
    assert r.obj.store.loaded.get('h0').verified_empty


def test_a_fault_pause_on_the_units_own_unit_stops_its_assist(rig, tmp_path, monkeypatch):
    from tests.klipper.fake_klippy import FakeCommandError
    r, seen = paused_unload_with_fault(rig, tmp_path, monkeypatch, ('ace0',))
    with pytest.raises(FakeCommandError):
        r.run('OPENACE_UNLOAD HEAD=h0')
    assert seen == [False], 'a fault on the unload\'s own unit must switch its assist off'


def test_a_held_operation_does_not_own_its_assist(rig):
    """D: a record held for recovery has ended its work; its assist is nobody's to drive."""
    r = rig()
    c = r.obj.coordinator
    c.operation_manager.ensure('select-held', 'h0')
    assert c.operation_manager.live_owner_for_scope('select-held:stage:1') == 'select-held'
    from openace.coordinator.operation_state import OP_HELD
    c.operation_manager.records.get('select-held').state = OP_HELD
    assert c.operation_manager.live_owner_for_scope('select-held:stage:1') is None
    assert c.operation_manager.owner_for_scope('select-held:stage:1') == 'select-held'
