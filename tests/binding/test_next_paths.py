import pytest
from openace.binding.config_model import parse_paths, UnitConfig, ConfigError


@pytest.mark.parametrize('source,options', [('ace9:0', {'path_clear_mm': '50'}),
    ('ace0:4', {'path_clear_mm': '50'}), ('ace0:x', {'path_clear_mm': '50'}),
    ('ace0:0', {}), ('ace0:0', {'path_clear_mm': '0'}),
    ('ace0:0', {'path_clear_mm': '1001'}), ('ace0:0', {'path_clear_mm': '2.5'}),
    ('ace0:0', {'path_clear_mm': '50', 'path_sensor': 'not-qualified'})])
def test_source_clearance_rejects_invalid_config(source, options):
    with pytest.raises(ConfigError):
        parse_paths({source: options}, {'ace0': UnitConfig('ace0', 'ace2')})


def test_source_clearance_isolated_and_no_default():
    units = {'ace0': UnitConfig('ace0', 'ace2')}
    assert parse_paths({}, units) == {}
    assert parse_paths({'ace0:0': {'path_clear_mm': '250'}, 'ace0:3': {'path_clear_mm': '1000'}}, units) == {'ace0:0': 250, 'ace0:3': 1000}
    with pytest.raises(ConfigError, match='duplicate'):
        parse_paths({'ace0:0': {'path_clear_mm': '250'}, 'ace0:00': {'path_clear_mm': '250'}}, units)


def test_source_unload_mode_is_explicit_with_pairs_default():
    from openace.binding.config_model import parse_unload_modes
    units = {'ace0': UnitConfig('ace0', 'ace2')}
    sections = {'ace0:0': {'path_clear_mm': '250'},
                'ace0:3': {'path_clear_mm': '80', 'unload_mode': 'rollback_assist'}}
    assert parse_unload_modes(sections, units) == {'ace0:0': 'pairs', 'ace0:3': 'rollback_assist'}
    with pytest.raises(ConfigError, match='unload_mode'):
        parse_paths({'ace0:0': {'path_clear_mm': '50', 'unload_mode': 'auto'}}, units)
