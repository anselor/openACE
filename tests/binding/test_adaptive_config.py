"""Adaptive budgets are explicit, independent, finite and bounded operator settings."""
import pytest
from openace.binding.config_model import ConfigError, OpenACEConfig, parse_config
from tests.binding.test_config_model import base

BUDGETS = [
    ('adaptive_timeout_s', 1800, 60, 7200, False),
    ('adaptive_probe_s', 30, 1, 60, False),
    ('adaptive_attempts', 300, 10, 1000, True),
    ('adaptive_corrections', 30, 1, 100, True),
    ('adaptive_backoff_mm', 20, 5, 50, True),
    ('adaptive_clearance_mm', 3000, 100, 10000, True),
    ('adaptive_travel_mm', 6000, 100, 20000, True),
]


def config(key, value):
    main, heads, units = base()
    main[key] = value
    return parse_config(main, heads, units)[0]


@pytest.mark.parametrize('key,default,low,high,integer', BUDGETS)
def test_defaults_and_inclusive_bounds(key, default, low, high, integer):
    assert getattr(parse_config(*base())[0], key) == default
    assert getattr(OpenACEConfig('zr_ultra'), key) == default
    assert getattr(config(key, str(low)), key) == low
    assert getattr(config(key, str(high)), key) == high
    if integer:
        assert type(getattr(config(key, str(low)), key)) is int


@pytest.mark.parametrize('key,default,low,high,integer', BUDGETS)
@pytest.mark.parametrize('bad', [True, False, None, 'bad', 'nan', 'inf', float('nan'), float('inf'), 10**500])
def test_invalid_values_are_named_refusals(key, default, low, high, integer, bad):
    with pytest.raises(ConfigError, match=key):
        config(key, bad)


@pytest.mark.parametrize('key,default,low,high,integer', BUDGETS)
def test_outside_bounds_and_fractional_count_values_refuse(key, default, low, high, integer):
    for value in [low - 1, high + 1] + ([low + .5, str(low) + '.0', float(low)] if integer else []):
        with pytest.raises(ConfigError, match=key):
            config(key, value)
    if not integer:
        assert getattr(config(key, low + .5), key) == low + .5


def test_budgets_are_not_forced_to_a_duration_or_distance_ratio():
    main, heads, units = base()
    main.update(adaptive_timeout_s='60', adaptive_probe_s='60', adaptive_attempts='1000',
                adaptive_corrections='100', adaptive_backoff_mm='50',
                adaptive_clearance_mm='10000', adaptive_travel_mm='100')
    cfg = parse_config(main, heads, units)[0]
    assert cfg.adaptive_attempts == 1000 and cfg.adaptive_travel_mm == 100


def test_extra_main_keys_include_every_budget():
    from tests.klipper.loader import load_extra
    keys = load_extra().MAIN_KEYS
    assert all(key in keys for key, *_ in BUDGETS)


def test_load_verification_contract_options_are_parsed_but_do_not_replace_legacy_retries_yet():
    cfg = parse_config(*base())[0]
    assert (cfg.load_attempts, cfg.load_verify_fraction, cfg.unload_attempts) == (5, .3, 5)
    assert config("load_attempts", "1").load_attempts == 1
    assert config("load_attempts", "20").load_attempts == 20
    assert config("unload_attempts", "1").unload_attempts == 1
    assert config("unload_attempts", "20").unload_attempts == 20
    assert config("load_verify_fraction", "0").load_verify_fraction == 0
    assert config("load_verify_fraction", "1").load_verify_fraction == 1
    for key, values in (("load_attempts", (0, 21, 1.5)),
                        ("unload_attempts", (0, 21, 1.5)),
                        ("load_verify_fraction", (-.1, 1.1, "nan", "inf"))):
        for value in values:
            with pytest.raises(ConfigError, match=key):
                config(key, value)
    from tests.klipper.loader import load_extra
    assert {"load_attempts", "load_verify_fraction", "unload_attempts"} <= set(load_extra().MAIN_KEYS)
