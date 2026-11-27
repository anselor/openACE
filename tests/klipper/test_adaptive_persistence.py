"""Learned clearance uses the real save_variables transaction after a completed load."""
import copy

import pytest

from openace.model.topology import Destination
from tests.klipper.test_full_extra import rig  # noqa: F401
from tests.klipper.test_qualify import booted


def pending_at_finish(r, fail=False):
    c = r.obj.coordinator
    source = Destination('h0', 'ace0', 1)
    from openace.interfaces.types import EventKind
    def arrival(event):
        if event.kind == EventKind.ASSIST_READY and event.data.get('slot') == 0:
            c.clock.schedule(c.clock.now() + .05, lambda: r.printer.lookup_object('filament_switch_sensor filament0').set(True))
    r.obj.units['ace0'].driver.subscribe(arrival)
    sv = r.printer.lookup_object('save_variables')
    def finish(gcmd):
        # Simulate the adaptive flow's measured result; the physical finish/load
        # and production cache callback remain real command-path operations.
        assert r.obj.store.learned_paths == {}
        assert c.loaded.get('h0').state != 'loaded'
        c._adaptive_pending = (source, 125.0)
        c.adaptive_status = {'learned': None}
        if fail:
            # The loaded record is persisted on its own right after the load (2026-09-20), so the
            # injected failure must hit the learned-path write itself, not whichever write comes first.
            original = sv.cmd_SAVE_VARIABLE
            def failing(gcmd):
                if "'clearance_mm'" in gcmd.get('VALUE'):
                    raise RuntimeError('injected disk full')
                return original(gcmd)
            sv.cmd_SAVE_VARIABLE = failing
    r.printer.lookup_object('gcode_macro _OPENACE_ZRU_PURGE').on_call = finish
    return source


def test_successful_load_persists_cache_without_config_or_job_revision_change(rig):
    r = booted(rig)
    source = pending_at_finish(r)
    rev, job = r.obj.store.config_revision, copy.deepcopy(r.obj.job)
    r.run('OPENACE_SELECT TOOL=0')
    assert r.obj.store.loaded.get('h0').verified
    fingerprint = r.obj.coordinator._adaptive_fingerprint(source)
    assert r.obj.coordinator.config.read_learned_path(source, fingerprint) == 125
    assert r.obj.store.config_revision == rev and r.obj.job == job
    saved = r.printer.lookup_object('save_variables').allVariables['openace_state']
    assert saved['learned_paths']['h0']['clearance_mm'] == 125   # keyed by head (2026-09-20)


def test_cache_survives_reconstructed_extra_and_a_map_edit_keeps_it(rig):
    """Operator (2026-09-20): keyed by head, and identity/map edits never move the hub."""
    r = booted(rig)
    source = pending_at_finish(r)
    r.run('OPENACE_SELECT TOOL=0')
    fingerprint = r.obj.coordinator._adaptive_fingerprint(source)
    r.close()
    r2 = rig()
    c2 = r2.obj.coordinator
    assert c2.config.adaptive_config_fingerprint == r.obj.coordinator.config.adaptive_config_fingerprint
    assert c2._unit_identity(c2.units['ace0']) == r.obj.coordinator._unit_identity(r.obj.coordinator.units['ace0'])
    assert repr(c2.topology) == repr(r.obj.coordinator.topology)
    assert c2._adaptive_fingerprint(source) == fingerprint
    assert c2.config.read_learned_path(source, fingerprint) == 125
    # An ALIAS -- another tool naming a source that already has one -- changes no hardware, so it must
    # not throw the learned clearance away (Codex, 2026-09-24: aliases are excluded from the fingerprint).
    r2.run('OPENACE_MAP_TOOL TOOL=7 HEAD=%s UNIT=%s SLOT=%d' % (source.head, source.unit, source.slot))
    assert c2.config.read_learned_path(source, fingerprint) == 125
    r2.run('OPENACE_SET_FILAMENT HEAD=h0 UNIT=ace0 SLOT=1 MATERIAL=PLA TEMP=215 COLOR=112233')
    assert c2.config.read_learned_path(source, fingerprint) == 125
    saved = r2.printer.lookup_object('save_variables').allVariables['openace_state']['learned_paths']
    assert saved['h0']['clearance_mm'] == 125


def test_cache_save_failure_does_not_unload_or_unverify_successful_load(rig):
    r = booted(rig)
    pending_at_finish(r, fail=True)
    rev = r.obj.store.config_revision
    r.run('OPENACE_SELECT TOOL=0')
    assert r.obj.store.loaded.get('h0').verified
    assert r.obj.store.loaded.get('h0').state == 'loaded'
    assert not r.obj.store.learned_paths
    assert r.obj.store.config_revision == rev
    assert 'load succeeded but learned clearance could not be saved' in r.obj.coordinator.last_note
    assert 'disk full' in r.obj.coordinator.last_note


def test_purge_load_distance_configuration_change_invalidates_persisted_cache(rig, monkeypatch):
    from tests.klipper import test_full_extra
    r = booted(rig)
    source = Destination('h0', 'ace0', 1)
    c = r.obj.coordinator
    fingerprint = c._adaptive_fingerprint(source)
    c.config.save_learned_path(source, 125, fingerprint)
    r.close()
    monkeypatch.setattr(test_full_extra, 'CFG', test_full_extra.CFG.replace(
        'variable_load_mm: 100', 'variable_load_mm: 101'))
    r2 = rig()
    c2 = r2.obj.coordinator
    assert c2._adaptive_fingerprint(source) != fingerprint
    assert c2.config.read_learned_path(source, c2._adaptive_fingerprint(source)) is None


def test_adaptive_status_is_top_level_live_and_retained_after_operation_end(rig):
    r = booted(rig)
    c = r.obj.coordinator
    assert r.obj.get_status(0)['adaptive_swap']['state'] == 'idle'
    c.adaptive_status = {'state': 'probing', 'attempts': [{'source': 'ace0:1'}],
                         'source': 'h0 <- ace0:1', 'learned': None, 'reason': ''}
    live = r.obj.get_status(0)
    assert live['adaptive_swap'] == c.adaptive_status
    assert live['devices']['adaptive_swap'] == c.adaptive_status
    c.operation_manager.ensure('status-test', 'h0')
    c.adaptive_status['state'] = 'failed'
    c.adaptive_status['reason'] = 'two sources meet at the merger'
    c.operation_manager.resolve('status-test')
    retained = r.obj.get_status(0)['adaptive_swap']
    assert retained['state'] == 'failed'
    assert retained['attempts'] == [{'source': 'ace0:1'}]


def test_the_learned_clearance_fingerprint_is_unchanged_by_the_unset_extruder_index(rig):
    """Batch C: `extruder_index` is skipped from the geometry fingerprint while unset, so every
    clearance learned before the option existed (live: h0 = 1094 mm) still matches; the other
    nullable fields (dock_sensor, usb_path) stay in it exactly as before."""
    import json
    from dataclasses import fields
    r = rig()
    host = r.obj
    def old_geometry(cfg, drop=("feed_speed", "retract_speed", "name")):
        items = {f.name: getattr(cfg, f.name) for f in fields(cfg) if f.name != "extruder_index"}
        return sorted((k, str(v)) for k, v in items.items() if k not in drop)
    expected = json.dumps({
        "heads": [old_geometry(c) for c in host._head_cfgs],
        "units": [old_geometry(c) for c in host._unit_cfgs],
        "paths": sorted((k, str(v)) for k, v in host.path_clear_mm.items()),
        "unload_modes": sorted((k, str(v)) for k, v in host.unload_modes.items()),
    }, sort_keys=True, default=str)
    actual = host.coordinator.config.adaptive_config_fingerprint
    assert actual == expected
    assert "extruder_index" not in actual and "dock_sensor" in actual and "usb_path" in actual


def test_the_route_fingerprint_hashes_the_historical_head_repr_while_extruder_index_is_unset(rig):
    """Batch C follow-up (live 2026-09-22): the saved clearance's fingerprint hashes repr(topology.heads);
    the new Head field must not appear in that repr unless declared, or every learned distance is lost."""
    from openace.model.topology import Head
    # 2026-09-24: `feed` left this repr when it stopped being a property of the head at all -- the
    # wiring says how a head is fed now. That changes every stored clearance's fingerprint ONCE, which
    # is the honest outcome: the fingerprint describes the route, and its description changed.
    assert repr(Head("h0", "extruder", "filament_switch_sensor filament0")) == \
        "Head(id='h0', extruder='extruder', toolhead_sensor='filament_switch_sensor filament0')"
    assert repr(Head("h1", "extruder1")) == "Head(id='h1', extruder='extruder1', toolhead_sensor=None)"
    assert repr(Head("h2", "left", None, 2)).endswith(", physical_index=2)")
    r = rig()
    from openace.model.topology import Destination
    parts = dict(r.obj.coordinator._adaptive_fingerprint_parts(Destination("h0", "ace0", 0)))
    assert "physical_index" not in parts["heads"]
