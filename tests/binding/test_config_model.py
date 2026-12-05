import pytest
from openace.binding.config_model import ConfigError, OpenACEConfig, build_topology, parse_config


def base():
    return ({"printer_adapter": "zr_ultra"},
            {"h0": {"extruder": "extruder", "toolhead_sensor": "filament_switch_sensor filament0"},
             "h1": {"extruder": "extruder1", "toolhead_sensor": "filament_switch_sensor filament1"}},
            {"ace0": {"generation": "ace2", "usb_serial": "ABC"}})


def test_a_head_without_a_filament_sensor_is_a_config_error_naming_it():
    """RB-28 T-Cfg (owner, Q3): heads without a filament sensor are not supported."""
    main, heads, units = base()
    del heads["h1"]["toolhead_sensor"]
    with pytest.raises(ConfigError, match=r"\[openace_head h1\] toolhead_sensor is required"):
        parse_config(main, heads, units)


def test_a_motion_sensor_is_accepted_as_the_heads_sensor():
    """The U1 configures motion sensors; the config check accepts any configured sensor."""
    main, heads, units = base()
    heads["h1"]["toolhead_sensor"] = "filament_motion_sensor e1_filament"
    parse_config(main, heads, units)


def test_defaults_and_parsing():
    cfg, heads, units = parse_config(*base())
    assert cfg.max_virtual_tools == 32 and cfg.temp_tolerance == 10 and cfg.job_poll_interval == 2.0
    # Ownership defaults to `auto`: recognised vendor tool commands are taken over unless the target declines.
    assert cfg.own_tool_commands == "auto"
    assert heads[0].toolhead_sensor == "filament_switch_sensor filament0"
    # 2026-09-24: heads no longer declare how they are fed; the wiring says, and an unwired head is
    # external. A config that still declares it is refused by name rather than quietly ignored.
    assert not hasattr(heads[0], "feed")
    assert units[0].generation == "ace2" and units[0].slots == 4
    topo = build_topology(heads, units)
    assert set(topo.heads) == {"h0", "h1"} and "ace0" in topo.units


def test_ownership_can_be_opted_in():
    cfg, _, _ = parse_config({"printer_adapter": "zr_ultra", "own_tool_commands": "auto"}, base()[1], base()[2])
    assert cfg.own_tool_commands == "auto"


def test_vendor_macro_names_are_unset_in_the_general_model_and_come_from_the_target():
    """Separation batch A (2026-09-21): no printer's macro names are defaults of the general model; the
    adapter's TargetDefaults fill what the operator left unset, an explicit value wins, an explicit
    blank is an error rather than a silent fallback (Codex)."""
    from openace.binding.target import TargetDefaults, resolve_target
    cfg, _, _ = parse_config(*base())
    assert (cfg.change_tool_macro, cfg.park_macro, cfg.purge_macro,
            cfg.wipe_macro, cfg.mount_hall, cfg.mount_hall_band) == (None,) * 6
    assert not hasattr(cfg, "unload_prep_macro")           # TIP-01: tip shaping is openACE's own
    target = TargetDefaults(macros={"park": "MY_PARK", "wipe": "MY_WIPE"}, mount_hall="hall",
                            mount_hall_band=(1.0, 2.0))
    resolved = resolve_target(cfg, target)
    assert resolved.macros == {"park": "MY_PARK", "wipe": "MY_WIPE"}       # no entry for roles the target lacks
    assert resolved.mount_hall == "hall" and resolved.mount_hall_band == (1.0, 2.0)
    cfg, _, _ = parse_config({"printer_adapter": "zr_ultra", "park_macro": "PARK_TOOLHEAD",
                              "mount_hall": "other", "mount_hall_band": "3, 4"}, base()[1], base()[2])
    assert cfg.park_macro == "PARK_TOOLHEAD"
    resolved = resolve_target(cfg, target)
    assert resolved.macros["park"] == "PARK_TOOLHEAD" and resolved.macros["wipe"] == "MY_WIPE"
    assert resolved.mount_hall == "other" and resolved.mount_hall_band == (3.0, 4.0)
    with pytest.raises(ConfigError, match="park_macro"):
        parse_config({"printer_adapter": "zr_ultra", "park_macro": "  "}, base()[1], base()[2])
    assert resolve_target(parse_config(*base())[0], TargetDefaults()).macros == {}


def test_printer_adapter_must_be_a_discovered_adapter_when_the_host_says_which_exist():
    with pytest.raises(ConfigError, match="openace_adapter_prusa.py"):
        parse_config({"printer_adapter": "prusa"}, base()[1], base()[2], adapters={"zr_ultra", "u1"})
    cfg, _, _ = parse_config({"printer_adapter": "prusa"}, base()[1], base()[2])   # no view: not checked here
    assert cfg.printer_adapter == "prusa"


def test_moonraker_url_accepts_http_and_https():
    cfg, _, _ = parse_config({"printer_adapter": "zr_ultra", "moonraker_url": "https://host:7125"},
                             base()[1], base()[2])
    assert cfg.moonraker_url == "https://host:7125"


# ------------------------------------------------- hw fixes round 2, D6: capture options and the gate token


def test_capture_options_default_to_unset_and_step_5():
    _cfg, heads, _units = parse_config(*base())
    assert heads[0].capture_mm == 0 and heads[0].capture_step_mm == 5
    assert heads[1].capture_mm == 0 and heads[1].capture_step_mm == 5


def test_capture_options_are_whole_millimetres():
    main, heads, units = base()
    heads["h0"] = dict(heads["h0"], capture_mm="23", capture_step_mm=" 4 ")
    _cfg, parsed, _units = parse_config(main, heads, units)
    assert parsed[0].capture_mm == 23 and parsed[0].capture_step_mm == 4
    assert isinstance(parsed[0].capture_mm, int) and isinstance(parsed[0].capture_step_mm, int)


def test_buffer_mode_is_the_default_for_both_generations_and_can_be_turned_off():
    """Owner, 2026-11-28: an ACE 1 runs feed assist while printing too (stock firmware and nearly
    every other ACE 1 driver do). An explicit value still wins."""
    main, heads, units = base()
    units['ace0'].pop('assist_mode', None)
    for generation in ('ace2', 'ace'):
        units['ace0']['generation'] = generation
        cfg, _, parsed = parse_config(main, heads, units)
        assert parsed[0].assist_mode == 'buffer'
    units['ace0']['assist_mode'] = 'disabled'
    cfg, _, parsed = parse_config(main, heads, units)
    assert parsed[0].assist_mode == 'disabled'


@pytest.mark.parametrize('value', ['nan', 'inf', '-inf', '-1'])
def test_standby_temperature_must_be_finite_and_nonnegative(value):
    main, heads, units = base()
    main['standby_temp'] = value
    with pytest.raises(ConfigError, match='standby_temp'):
        parse_config(main, heads, units)


def test_standby_default_and_warm_setting():
    main, heads, units = base()
    assert parse_config(main, heads, units)[0].standby_temp == 0
    assert OpenACEConfig('zr_ultra').standby_temp == 0
    main['standby_temp'] = '140.5'
    assert parse_config(main, heads, units)[0].standby_temp == 140.5


def test_installation_geometry_options_default_to_the_former_literals_and_are_bounded():
    """Separation batch C (2026-09-21): the hub's spring travel, the pre-clear, the normal rollback, the
    assisted reverse step and the feed envelope are [openace] options with the coordinator's former
    literals as defaults, whole millimetres where commands are integers, cross-checked."""
    cfg, _, _ = parse_config(*base())
    assert (cfg.hub_spring_mm, cfg.preclear_mm, cfg.retract_mm, cfg.assisted_reverse_step_mm,
            cfg.fast_load_speed, cfg.fast_load_fraction, cfg.feed_to_sensor_mm) == (30, 50, 900, 25, 100, 0.85, 1200)
    cfg, _, _ = parse_config({"printer_adapter": "zr_ultra", "hub_spring_mm": "40", "preclear_mm": "70",
                              "retract_mm": "1100", "assisted_reverse_step_mm": "40", "fast_load_speed": "0",
                              "fast_load_fraction": "0.5", "feed_to_sensor_mm": "1500"}, base()[1], base()[2])
    assert (cfg.hub_spring_mm, cfg.preclear_mm, cfg.retract_mm, cfg.assisted_reverse_step_mm,
            cfg.fast_load_speed, cfg.fast_load_fraction, cfg.feed_to_sensor_mm) == (40, 70, 1100, 40, 0, 0.5, 1500)
    for bad in ({"assisted_reverse_step_mm": "41"},          # beyond the target's retract contract (1..40)
                {"assisted_reverse_step_mm": "2.5"},         # commands are whole millimetres
                {"preclear_mm": "30"},                       # must exceed hub_spring_mm (30)
                {"hub_spring_mm": "60"},                     # preclear 50 no longer exceeds it
                {"feed_to_sensor_mm": "150"},                # feed_retry_mm 200 must stay below it
                {"fast_load_fraction": "1.5"}, {"fast_load_fraction": "nan"}, {"retract_mm": "10"}):
        with pytest.raises(ConfigError):
            parse_config(dict({"printer_adapter": "zr_ultra"}, **bad), base()[1], base()[2])


def test_physical_extruder_index_is_declared_or_derived_and_must_be_a_permutation():
    """Batch C: the physical index is declared with extruder_index, else derived from the
    extruder/extruderN name; a custom name needs the option; duplicates and sparse layouts are
    refused because tool-command takeover scans T0..T<heads-1> by index."""
    cfg, heads, units = parse_config(*base())
    topo = build_topology(heads, units)
    assert [topo.heads[h].extruder_index for h in ("h0", "h1")] == [0, 1]
    heads_cfg = {"h0": {"extruder": "left_hotend", "extruder_index": "1", "toolhead_sensor": "filament_switch_sensor x"},
                 "h1": {"extruder": "right_hotend", "extruder_index": "0", "toolhead_sensor": "filament_switch_sensor x"}}
    _, heads, units = parse_config({"printer_adapter": "zr_ultra"}, heads_cfg, base()[2])
    topo = build_topology(heads, units)
    assert topo.heads["h0"].extruder_index == 1 and topo.heads["h1"].extruder_index == 0
    assert topo.head_for_extruder("right_hotend") == "h1"
    with pytest.raises(ConfigError, match="extruder_index"):
        parse_config({"printer_adapter": "zr_ultra"}, {"h0": {"extruder": "left_hotend", "toolhead_sensor": "filament_switch_sensor x"}}, base()[2])
    with pytest.raises(ConfigError, match="already used"):
        parse_config({"printer_adapter": "zr_ultra"},
                     {"h0": {"extruder": "extruder", "toolhead_sensor": "filament_switch_sensor x"}, "h1": {"extruder": "extruder1", "extruder_index": "0", "toolhead_sensor": "filament_switch_sensor x"}}, base()[2])
    with pytest.raises(ConfigError, match="exactly 0..1"):
        parse_config({"printer_adapter": "zr_ultra"},
                     {"h0": {"extruder": "extruder", "toolhead_sensor": "filament_switch_sensor x"}, "h1": {"extruder": "extruder3", "toolhead_sensor": "filament_switch_sensor x"}}, base()[2])


def test_declaring_how_a_head_is_fed_is_refused_by_name():
    """Operator, 2026-09-24: "either the head has at least 1 slot assigned and is ACE fed or it's
    external. There's no unassigned ACE as a concept." A head declared ace-fed with nothing wired to it
    had NO destination at all -- it could not be selected or loaded, and nothing said why."""
    with pytest.raises(ConfigError, match="feed no longer exists"):
        parse_config({"printer_adapter": "zr_ultra"},
                     {"h0": {"extruder": "extruder", "feed": "ace"}}, base()[2])


def test_the_zr_ultra_target_states_its_purge_minimum_and_min_flush_vol():
    """PURGE-02 §G: the minimum prime and Orca's min_flush_vol are target numbers, not core ones."""
    from openace.binding.target import resolve_target
    from tests.klipper.loader import load_extra
    target = load_extra("openace_adapter_zr_ultra").ZrUltraAdapter().target_defaults()
    resolved = resolve_target(parse_config(*base())[0], target)
    assert (resolved.purge_minimum_mm3, resolved.min_flush_vol_mm3) == (15.0, 0.0)
    # The owner's FastPurge calibration (2026-12-05): the ZR-Ultra's own purge multiplier.
    assert resolved.purge_multiplier == 0.38
    from openace.binding.target import TargetDefaults
    assert resolve_target(parse_config(*base())[0], TargetDefaults()).purge_multiplier == 1.0


def test_sensor_to_nozzle_is_absent_by_default_and_a_whole_length_in_10_to_150():
    """PURGE-02 §A: the measured head-sensor-to-first-plastic length, read like capture_mm."""
    _cfg, heads, _units = parse_config(*base())
    assert heads[0].sensor_to_nozzle_mm is None
    main, heads, units = base()
    heads["h0"] = dict(heads["h0"], sensor_to_nozzle_mm=" 62 ")
    assert parse_config(main, heads, units)[1][0].sensor_to_nozzle_mm == 62
    for bad in ("9", "151", "62.5", "x"):
        heads["h0"] = dict(heads["h0"], sensor_to_nozzle_mm=bad)
        with pytest.raises(ConfigError, match="sensor_to_nozzle_mm"):
            parse_config(main, heads, units)


def test_purge_multiplier_is_per_head_positive_and_unset_by_default():
    """PURGE-02 (owner, 2026-12-05): scales openACE's own computed purge on that head; unset = the
    printer target's default."""
    _cfg, heads, _units = parse_config(*base())
    assert heads[0].purge_multiplier is None
    main, heads, units = base()
    heads["h0"] = dict(heads["h0"], purge_multiplier=" 1.25 ")
    assert parse_config(main, heads, units)[1][0].purge_multiplier == 1.25
    for bad in ("0", "-1", "nan", "inf", "x"):
        heads["h0"] = dict(heads["h0"], purge_multiplier=bad)
        with pytest.raises(ConfigError, match="purge_multiplier"):
            parse_config(main, heads, units)
