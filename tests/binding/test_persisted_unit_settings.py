import ast
import pytest
from openace.binding.state_store import StateStore
from openace.model.persistence import PersistenceError, RuntimeState, to_document
from openace.model.topology import Destination, Head, Topology, Unit


def store(**kwargs):
    return StateStore(Topology({'h0': Head('h0', 'extruder')}, {}), 32, **kwargs)


def document():
    return to_document(RuntimeState(registrations={'ace0': {'usb_serial': 'X', 'feed_speed': 40}},
        source_settings={'ace0:0': {'feeder_hold_mm': 10, 'feeder_to_inlet_mm': 120}},
        default_map={0: Destination('h0', 'ace0', 0)}, wiring={('ace0', 0): 'h0'}))


def test_restore_registration_before_routes_and_preserve_all_write_paths():
    s = store(registration_overrides={})
    assert s.load_document(document()) == []
    assert s.topology.units['ace0'].binding == 'usb_serial:X'
    assert s.default_map.get(0) == Destination('h0', 'ace0', 0)
    for doc in (ast.literal_eval(s.to_literal()), ast.literal_eval(s.candidate_literal(*s.copies())),
                to_document(s.slot_distance_candidate(Destination('h0', 'ace0', 0), 'fingerprint', head_mm=1000))):
        assert doc['registrations']['ace0']['usb_serial'] == 'X'
        assert doc['source_settings']['ace0:0']['feeder_hold_mm'] == 10


def test_explicit_overrides_merge_per_field_and_report_origins():
    s = store(registration_overrides={'ace0': {'feed_speed': '60'}},
              source_overrides={'ace0:0': {'feeder_to_inlet_mm': '140'}})
    assert s.load_document(document()) == []
    assert s.effective_registrations()['ace0'] == {'usb_serial': 'X', 'feed_speed': 60}
    assert s.setting_origins('registration', 'ace0') == {'usb_serial': 'persisted', 'feed_speed': 'config'}
    assert s.effective_source_settings('ace0:0') == {'feeder_hold_mm': 10, 'feeder_to_inlet_mm': 140}
    assert s.setting_origins('source', 'ace0:0')['feeder_to_inlet_mm'] == 'config'
    assert s.snapshot().registrations['ace0']['feed_speed'] == 40


def test_corrupt_or_duplicate_registration_does_not_partially_mutate_store():
    for registrations in ([], {'a': {'usb_serial': 'X'}, 'b': {'usb_serial': 'X'}}):
        s = store(registration_overrides={})
        doc = document()
        doc['registrations'] = registrations
        assert s.load_document(doc)
        assert s.document_status == 'corrupt'
        assert s.topology.units == {} and not s.default_map.assigned()


def test_complete_candidate_is_detached_and_rejects_dangling_routes():
    s = store(registration_overrides={})
    s.load_document(document())
    with pytest.raises(PersistenceError):
        s.candidate_config({}, {})
    candidate = s.candidate_config({'ace0': {'usb_serial': 'Y'}}, {'ace0:0': {'path_clear_mm': 150}})
    assert s.topology.units['ace0'].binding == 'usb_serial:X'
    assert ast.literal_eval(s.candidate_config_literal(candidate))['registrations']['ace0']['usb_serial'] == 'Y'
    s.apply_config(candidate, 1)
    assert s.topology.units['ace0'].binding == 'usb_serial:Y'
    assert s.config_revision == 1


def test_legacy_none_preserves_configured_topology_and_fresh_explicit_inventory_is_empty():
    topology = Topology({'h0': Head('h0', 'extruder')}, {'old': Unit('old', 'ace', 'usb_serial:OLD')})
    s = StateStore(topology, 32)
    s.load_document(to_document(RuntimeState()))
    assert 'old' in s.topology.units
    fresh = store(registration_overrides={'ace0': {'usb_serial': 'X'}})
    fresh.load_document(None)
    assert 'ace0' in fresh.topology.units


def test_source_geometry_is_validated_after_override_merge_and_before_mutation():
    s = store(registration_overrides={}, source_overrides={'ace0:0': {'feeder_hold_mm': 150}})
    assert s.load_document(document())
    assert s.document_status == 'corrupt' and s.topology.units == {}


def test_stale_candidate_cannot_revert_a_later_edit():
    s = store(registration_overrides={})
    s.load_document(document())
    candidate = s.candidate_config(s.registrations, s.source_settings)
    s.apply(*s.copies(), revision=1)
    with pytest.raises(PersistenceError, match='stale'):
        s.apply_config(candidate, 2)


def test_future_feature_settings_warn_about_exact_dropped_fields():
    s = store(registration_overrides={})
    doc = document()
    doc['features'] += 1
    doc['registrations']['ace0']['future_setting'] = 42
    doc['source_settings']['ace0:0']['future_evidence'] = {'qualified': True}
    warnings = s.load_document(doc)
    assert s.document_status == 'ok'
    assert any('registrations.ace0.future_setting' in warning for warning in warnings)
    assert 'source_settings.ace0:0.future_evidence' in s.take_write_loss_warning()
    written = ast.literal_eval(s.to_literal())
    assert 'future_setting' not in written['registrations']['ace0']


def test_source_outside_inventory_is_corrupt_and_candidate_cannot_introduce_it():
    s = store(registration_overrides={})
    s.load_document(document())
    with pytest.raises(PersistenceError):
        s.candidate_config(s.registrations, {'ace0:4': {'path_clear_mm': 100}})
    doc = document()
    doc['source_settings']['missing:0'] = {'path_clear_mm': 100}
    untouched = store(registration_overrides={})
    assert untouched.load_document(doc)
    assert untouched.document_status == 'corrupt' and untouched.topology.units == {}


@pytest.mark.parametrize('section', ('registration_overrides', 'source_overrides'))
def test_malformed_explicit_override_is_not_empty_configuration(section):
    with pytest.raises(PersistenceError):
        store(**{section: []})


def test_resolution_is_detached_and_binding_kind_can_be_explicitly_replaced():
    s = store(registration_overrides={'ace0': {'usb_serial': None, 'usb_path': '1-2'}})
    assert s.load_document(document()) == []
    assert s.topology.units['ace0'].binding == 'usb_path:1-2'
    effective = s.effective_registrations()
    effective['ace0']['usb_path'] = 'mutated'
    assert s.effective_registrations()['ace0']['usb_path'] == '1-2'
    sources = s.effective_source_settings()
    sources['ace0:0']['feeder_hold_mm'] = 999
    assert s.effective_source_settings('ace0:0')['feeder_hold_mm'] == 10


def test_effective_l_must_exceed_default_h_before_store_or_editor_commit():
    from openace.binding.unit_settings import UnitSettingsEditor
    s = store(registration_overrides={})
    s.load_document(document())
    writes, activations = [], []
    editor = UnitSettingsEditor(s, lambda *args: writes.append(args), lambda: False,
                                lambda uid: '', lambda *args: activations.append(args))
    # A short L is valid with an explicitly smaller H.
    assert editor.set_source('ace0', 0, {'feeder_hold_mm': 20, 'feeder_to_inlet_mm': 50}).ok
    assert len(writes) == len(activations) == 1
    # Resetting H falls back to 100; the complete effective geometry is invalid.
    result = editor.reset_source('ace0', 0, ('feeder_hold_mm',))
    assert not result.ok and 'feeder' in result.message
    assert len(writes) == len(activations) == 1
    assert s.effective_source_settings('ace0:0')['feeder_hold_mm'] == 20
    with pytest.raises(PersistenceError):
        s.candidate_config(s.registrations, {'ace0:0': {'feeder_to_inlet_mm': 50}})


def test_bad_default_geometry_in_saved_document_is_corrupt_without_partial_restore():
    doc = document()
    doc['source_settings']['ace0:0'] = {'feeder_to_inlet_mm': 50}
    s = store(registration_overrides={})
    assert s.load_document(doc)
    assert s.document_status == 'corrupt' and not s.topology.units


@pytest.mark.parametrize('field', ('feed_speed', 'retract_speed'))
def test_editor_speed_overflow_refused_before_write_and_activation(field):
    from openace.binding.unit_settings import UnitSettingsEditor
    s = store(registration_overrides={})
    writes, activations = [], []
    editor = UnitSettingsEditor(s, lambda *args: writes.append(args), lambda: False,
                                lambda uid: '', lambda *args: activations.append(args))
    assert not editor.add('ace0', {'usb_serial': 'X', field: 101}).ok
    assert not writes and not activations and not s.registrations


@pytest.mark.parametrize('field', ('feed_speed', 'retract_speed'))
def test_editor_set_speed_bound_preserves_previous_authority_on_refusal(field):
    from openace.binding.unit_settings import UnitSettingsEditor
    s = store(registration_overrides={})
    s.load_document(document())
    writes, activations = [], []
    editor = UnitSettingsEditor(s, lambda *args: writes.append(args), lambda: False,
                                lambda uid: '', lambda *args: activations.append(args))
    assert editor.set_unit('ace0', {field: '100'}).ok
    assert s.effective_registrations()['ace0'][field] == 100
    assert not editor.set_unit('ace0', {field: 101}).ok
    assert len(writes) == len(activations) == 1
    assert s.effective_registrations()['ace0'][field] == 100


def test_configuration_topology_is_validated_and_detached_for_passive_binding_checks():
    s = store(registration_overrides={})
    s.load_document(document())
    candidate = s.candidate_config({'ace0': {'usb_serial': 'Y'}}, {})
    topology = s.configuration_topology(candidate)
    assert topology.units['ace0'].binding == 'usb_serial:Y'
    assert topology.head_for_slot('ace0', 0) == 'h0'
    topology.units.clear()
    topology.heads.clear()
    topology.wiring.clear()
    assert s.configuration_topology(candidate).units['ace0'].binding == 'usb_serial:Y'
    assert s.topology.units['ace0'].binding == 'usb_serial:X'
    candidate.wiring.clear()
    with pytest.raises(PersistenceError):
        s.configuration_topology(candidate)
