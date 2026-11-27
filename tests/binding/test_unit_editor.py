"""Command edits persist a complete candidate before any runtime activation."""
import ast

from openace.binding.state_store import StateStore
from openace.binding.unit_settings import UnitSettingsEditor
from openace.model.topology import Destination, Head, Topology


def setup_editor(persist=None, active=False, busy=None):
    store = StateStore(Topology({'h0': Head('h0', 'extruder')}, {}), 32,
                       registration_overrides={}, source_overrides={})
    writes, activations = [], []
    def save(literal, revision):
        writes.append((ast.literal_eval(literal), revision))
        assert store.registrations == {}, 'candidate became live before the write'
        if persist:
            persist(literal, revision)
    editor = UnitSettingsEditor(store, save, lambda: active,
                                lambda uid: (busy or {}).get(uid, ''),
                                lambda previous, current: activations.append((previous, current)))
    return store, editor, writes, activations


def test_add_persists_before_activation_and_restart_restores_registration():
    store, editor, writes, activations = setup_editor()
    result = editor.add('ace0', {'generation': 'ace2', 'usb_serial': 'SERIAL'})
    assert result.ok, result.message
    assert store.topology.units['ace0'].binding == 'usb_serial:SERIAL'
    assert len(writes) == len(activations) == 1
    restored = StateStore(Topology({'h0': Head('h0', 'extruder')}, {}), 32,
                          registration_overrides={}, source_overrides={})
    assert restored.load_document(writes[0][0]) == []
    assert restored.topology.units['ace0'] == store.topology.units['ace0']


def test_failed_save_leaves_no_registration_or_activation():
    def fail(*args):
        raise OSError('disk full')
    store, editor, writes, activations = setup_editor(persist=fail)
    result = editor.add('ace0', {'usb_serial': 'SERIAL'})
    assert not result.ok and 'disk full' in result.message
    assert store.registrations == {} and store.topology.units == {}
    assert not activations and store.config_revision == 0


def test_activation_failure_keeps_saved_registration_and_reports_unavailable():
    store, editor, writes, _ = setup_editor()
    editor.activate = lambda *args: (_ for _ in ()).throw(OSError('port unavailable'))
    result = editor.add('ace0', {'usb_serial': 'SERIAL'})
    assert result.ok and 'saved' in result.message and 'unavailable' in result.message
    assert 'ace0' in store.registrations and len(writes) == 1


def test_in_use_and_print_edits_refuse_without_write():
    for active, busy in ((True, {}), (False, {'ace0': 'head h0 holds filament'})):
        store, editor, writes, activations = setup_editor(active=active, busy=busy)
        result = editor.add('ace0', {'usb_serial': 'SERIAL'})
        assert not result.ok and not writes and not activations


def test_remove_refuses_mapped_unit_and_never_deletes_tools():
    store, editor, writes, activations = setup_editor()
    assert editor.add('ace0', {'usb_serial': 'SERIAL'}).ok
    store.default_map.assign(0, Destination('h0', 'ace0', 0), store.topology)
    before = len(writes)
    result = editor.remove('ace0')
    assert not result.ok and 'T0' in result.message
    assert len(writes) == before and store.default_map.get(0) is not None


def test_source_changes_preserve_other_saved_fields_and_reset_only_named_settings():
    store, editor, writes, _ = setup_editor()
    assert editor.add('ace0', {'usb_serial': 'SERIAL'}).ok
    # Subsequent saves inspect the authoritative pre-edit state, not an empty one.
    editor.persist = lambda literal, revision: writes.append((ast.literal_eval(literal), revision))
    assert editor.set_source('ace0', 0, {'feeder_hold_mm': 50, 'feeder_to_inlet_mm': 1100}).ok
    assert editor.set_source('ace0', 0, {'unload_mode': 'rollback_assist'}).ok
    assert store.effective_source_settings('ace0:0')['feeder_to_inlet_mm'] == 1100
    result = editor.reset_source('ace0', 0, ('unload_mode',))
    assert result.ok, result.message
    assert 'unload_mode' not in store.effective_source_settings('ace0:0')
    assert store.effective_source_settings('ace0:0')['feeder_hold_mm'] == 50
    assert writes[-1][0]['registrations']['ace0']['usb_serial'] == 'SERIAL'
