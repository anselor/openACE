import pytest
from openace.model.persistence import PersistenceError, RuntimeState, from_document, to_document
from openace.model.unit_settings import validated_registration, validated_source_settings


def test_sparse_registration_is_detached_and_does_not_materialize_defaults():
    raw = {'usb_serial': 'X'}
    assert validated_registration('ace0', raw) == raw
    assert validated_registration('ace0', raw) is not raw


@pytest.mark.parametrize('value', [
    {'generation': 'other'}, {'slots': 0}, {'slots': True},
    {'usb_serial': 'X', 'usb_path': 'Y'}, {'feed_speed': float('nan')},
    {'assist_mode': 'invented'}, {'stop_survives_disconnect': 'maybe'},
    {'generation': 'ace', 'assist_mode': 'buffer'}, {'unknown': 1},
])
def test_registration_rejects_invalid_authority(value):
    with pytest.raises(PersistenceError):
        validated_registration('ace0', value)


def test_config_strings_are_canonical_values():
    assert validated_registration('ace0', {'slots': '4', 'stop_survives_disconnect': 'false'}) == {
        'slots': 4, 'stop_survives_disconnect': False}


@pytest.mark.parametrize('value', [
    {'feeder_hold_mm': 0}, {'feeder_to_inlet_mm': float('inf')},
    {'feeder_hold_mm': 20, 'feeder_to_inlet_mm': 20},
    {'path_clear_mm': True}, {'unload_mode': 'guess'}, {'measured_l_mm': 120},
])
def test_source_rejects_invalid_geometry_or_fabricated_evidence(value):
    with pytest.raises(PersistenceError):
        validated_source_settings('ace0:0', value)


def test_source_roundtrip_and_authoritative_sections_are_strict():
    state = RuntimeState(registrations={'ace0': {'usb_serial': 'X'}},
                         source_settings={'ace0:0': {'feeder_hold_mm': 10, 'feeder_to_inlet_mm': 120}})
    restored = from_document(to_document(state))
    assert restored.registrations == state.registrations
    assert restored.source_settings == state.source_settings
    for key in ('registrations', 'source_settings'):
        doc = to_document(state)
        doc[key] = []
        with pytest.raises(PersistenceError):
            from_document(doc)


@pytest.mark.parametrize('field', ('feed_speed', 'retract_speed'))
@pytest.mark.parametrize('value', (0, 101, 1000))
def test_registration_speed_is_within_device_contract(field, value):
    with pytest.raises(PersistenceError):
        validated_registration('ace0', {field: value})


def test_sparse_l_below_default_h_is_not_rejected_without_effective_context():
    assert validated_source_settings('ace0:0', {'feeder_to_inlet_mm': 50}) == {'feeder_to_inlet_mm': 50}
