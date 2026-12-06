"""The record of an earlier failed change never refuses a later load or unload (audit item A20).

Outside a print a new command simply supersedes it. On a paused print the person's load or unload
proceeds too, and the tool the print needs is kept by the resume record, so RESUME still
re-establishes it. Real driver, real selection; the failure is an injected feed refusal.
"""
import pytest

from openace.interfaces.types import OpResult
from tests.klipper.fake_klippy import FakeCommandError
from tests.klipper.test_full_extra import rig, Rig  # noqa: F401
from tests.klipper.test_start_boundary import vendor_printer
from tests.klipper.test_native_resume_request import install

GATE = 'is paused after a failed'


def refuse_feeds(r, monkeypatch):
    driver = r.obj.units['ace0'].driver
    original = driver.feed
    monkeypatch.setattr(driver, 'feed', lambda slot, mm, timeout, op, **kwargs:
                        OpResult(False, op, 'injected feed refusal'))
    return lambda: monkeypatch.setattr(driver, 'feed', original)


def settle_head(r):
    """What a person does after a failed load: the filament is pulled back out of the head.

    Rule encoded (owner, 2026-11-29, "Auto-check"): its slot still reads present, so a plain RECOVER
    keeps the incoming source on record (it may still sit in the shared path); the next load or
    unload brings it to the head sensor and pulls it back clear of the hub with no further action.
    The park macro moves to its target here so that unload can complete, as `booted` does."""
    gcode = r.printer.lookup_object("gcode")
    r.printer.lookup_object("gcode_macro _OPENACE_ZRU_PARK").on_call = \
        lambda gcmd: (gcode.run("G90"), gcode.run("G0 X-13 Y285 F6000"))
    sensor = r.printer.lookup_object('filament_switch_sensor filament0')
    # The extruder's pull-back takes the tip off the sensor, as on the machine.
    r.printer.lookup_object('gcode_macro _OPENACE_ZRU_RETRACT').on_call = lambda gcmd: sensor.set(False)
    sensor.set(False)
    r.run('OPENACE_RECOVER HEAD=h0')
    load = r.obj.store.loaded.get('h0')
    assert load.moving and load.destination is not None and load.destination.slot == 0, load


def test_a_failed_load_outside_a_print_does_not_refuse_the_next_load(rig, monkeypatch):
    r = rig()
    r.setup_map()
    allow = refuse_feeds(r, monkeypatch)
    with pytest.raises(FakeCommandError, match='injected feed refusal'):
        r.run('OPENACE_SELECT TOOL=0')
    assert r.obj.coordinator.paused, 'the failed load left its record'
    assert not r.obj.job_active
    allow()
    settle_head(r)
    r.run('OPENACE_SELECT TOOL=0')                       # no RESUME is possible here, and none is needed
    assert r.obj.store.loaded.get('h0').verified
    assert r.obj.coordinator.paused is None
    assert not any(GATE in m for m in r.printer.lookup_object('gcode').responses)


def test_a_failed_load_outside_a_print_does_not_refuse_an_unload(rig, monkeypatch):
    r = rig()
    r.setup_map()
    allow = refuse_feeds(r, monkeypatch)
    with pytest.raises(FakeCommandError, match='injected feed refusal'):
        r.run('OPENACE_SELECT TOOL=0')
    assert r.obj.coordinator.paused
    allow()
    settle_head(r)
    count = len(r.device.moves)
    # No refusal. The stranded slot is brought to the sensor and pulled back clear (owner 2026-11-29).
    r.run('OPENACE_UNLOAD HEAD=h0')
    assert r.obj.coordinator.paused is None
    assert r.obj.store.loaded.get('h0').verified_empty
    assert any(m[0] == 0 for m in r.device.moves[count:]), r.device.moves[count:]
    assert not any(GATE in m for m in r.printer.lookup_object('gcode').responses)


def paused_on_a_failed_file_change(rig, tmp_path, monkeypatch):
    r = rig()
    r.setup_map()
    pr, events, name = vendor_printer(r, tmp_path)
    install(r, pr, events, 'M24')
    (tmp_path / name).write_text('T0\nG1 X1 Y2\n')
    r.run('SDCARD_PRINT_FILE FILENAME="%s"' % name)
    r.printer.lookup_object('extruder').get_heater().set_temp(210)
    allow = refuse_feeds(r, monkeypatch)
    sd = r.printer.lookup_object('virtual_sdcard')
    sd.run_sd_line(r.printer.lookup_object('gcode'), 'T0')
    record = r.obj.resume_transaction.pending
    assert pr.is_paused and r.obj.coordinator.paused and r.obj.coordinator.paused['tool'] == 0
    assert record.required_tool == 0
    allow()
    return r, pr, events, record


def spy_on_selection(r, monkeypatch):
    calls = []
    real = r.obj.routing.select
    def select(tool, destination, **kwargs):
        calls.append(tool)
        return real(tool, destination, **kwargs)
    monkeypatch.setattr(r.obj.routing, 'select', select)
    return calls


def test_a_load_asked_for_on_a_paused_print_proceeds_and_resume_continues(rig, tmp_path, monkeypatch):
    r, pr, events, record = paused_on_a_failed_file_change(rig, tmp_path, monkeypatch)
    gcode = r.printer.lookup_object('gcode')
    settle_head(r)
    r.run('OPENACE_SELECT TOOL=0')                       # the screen's Load
    assert r.obj.store.loaded.get('h0').verified
    assert not any(GATE in m for m in gcode.responses)
    assert pr.is_paused and r.obj.resume_transaction.pending is record
    assert record.required_tool == 0, 'the print still needs the tool its file asked for'
    r.run('RESUME')
    assert not pr.is_paused and r.obj.resume_transaction.pending is None, '\n'.join(gcode.responses[-10:])
    assert events.count('vendor_resume') == 1
    assert r.obj.store.loaded.get('h0').destination == r.obj.store.default_map.get(0)


def test_an_unload_asked_for_on_a_paused_print_proceeds_and_resume_reloads_the_prints_tool(rig, tmp_path, monkeypatch):
    r, pr, events, record = paused_on_a_failed_file_change(rig, tmp_path, monkeypatch)
    gcode = r.printer.lookup_object('gcode')
    settle_head(r)
    r.run('OPENACE_UNLOAD HEAD=h0')                      # the screen's Unload, for a spool swap
    assert not any(GATE in m for m in gcode.responses)
    assert pr.is_paused and r.obj.resume_transaction.pending is record
    assert record.required_tool == 0, 'superseding the old record must not lose what RESUME loads'
    calls = spy_on_selection(r, monkeypatch)
    r.run('RESUME')
    assert calls and set(calls) == {0}, calls
    assert not pr.is_paused and r.obj.resume_transaction.pending is None, '\n'.join(gcode.responses[-10:])
    assert r.obj.store.loaded.get('h0').verified
    assert r.obj.store.loaded.get('h0').destination == r.obj.store.default_map.get(0)
