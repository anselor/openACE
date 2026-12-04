"""DRY-01 §3 drying profiles, user profiles, and where the H1 outcome lives (T26)."""
import inspect

import pytest

from openace.model import drying


@pytest.mark.parametrize("family,temp,min_min", [
    ("PLA", 45, 360), ("PETG", 65, 360), ("TPU", 60, 300), ("ABS", 65, 240), ("ASA", 65, 240),
    ("PA", 65, 480), ("PC", 65, 480), ("PVA", 45, 480)])
def test_builtin_profiles(family, temp, min_min):
    p = drying.profile(family, 1440)
    assert p == {"material": family, "temp_c": temp, "min_min": min_min, "max_min": 2 * min_min,
                 "level_rh": drying.DEFAULT_LEVEL, "builtin": True}


def test_max_is_capped_by_the_unit_maximum():
    assert drying.profile("PA", 600)["max_min"] == 600
    assert drying.profile("PA", 300)["min_min"] == 300


def test_user_profile_overrides_and_validation():
    user = {"PLA": {"temp_c": 40, "level_rh": 15, "min_min": 120, "max_min": 240}}
    p = drying.profile("PLA", 1440, user)
    assert (p["temp_c"], p["level_rh"], p["min_min"], p["max_min"], p["builtin"]) == (40, 15, 120, 240, False)
    assert drying.check_profile("PLA", 40, 15, 120, 240, 15, 65, 1440) == ""
    assert "above" in drying.check_profile("PLA", 50, 15, 120, 240, 15, 65, 1440)   # PLA ceiling 45
    assert drying.check_profile("PLA", 40, 70, 120, 240, 15, 65, 1440)              # humidity 5..60
    assert drying.check_profile("PLA", 40, 15, 300, 240, 15, 65, 1440)              # min > max
    assert drying.check_profile("PLA", 40, 15, 120, 2000, 15, 65, 1440)             # above unit maximum
    assert drying.check_profile("NOPE", 40, 15, 120, 240, 15, 65, 1440)


def test_malformed_user_profiles_are_ignored():
    assert drying.user_profiles_from({"PLA": {"temp_c": "hot"}, "XX": {}, 3: 4}) == {}
    good = {"PLA": {"temp_c": 40, "level_rh": 15, "min_min": 120, "max_min": 240}}
    assert drying.user_profiles_from(good) == good


def test_policy_choices_carry_times():
    block = drying.policy({"ace0:0": "PLA"}, 15, 65, 1440, False)
    pla = [c for c in block["choices"] if c["material"] == "PLA"][0]
    assert pla["min_min"] == 360 and pla["max_min"] == 720


def test_the_h1_outcome_is_a_driver_profile_entry_not_printer_cfg():
    """T26: the reading source, its resolution and min_samples are a code constant / driver profile."""
    from openace.drivers import profiles
    assert profiles.ACE2.dryer_humidity is True and profiles.ACE1.dryer_humidity is False
    assert profiles.ACE2.humidity_reading is None          # H1 not passed yet: the gate is closed
    r = profiles.HumidityReading("status", 1.0, 20)
    assert (r.source, r.resolution_rh, r.min_samples) == ("status", 1.0, 20)
    from openace.binding import config_model
    assert "humidity" not in inspect.getsource(config_model).lower()


def test_dryer_status_carries_the_humidity_capability_through_the_unit_contract():
    """The host learns whether a unit reports humidity, and H1's outcome, from `dryer_status()`, never
    by reaching into the driver's profile."""
    from types import SimpleNamespace
    from openace.drivers import profiles
    from openace.drivers.dryer import DryerControl

    def runtime(profile):
        return SimpleNamespace(profile=profile, unit_id="ace0", session=SimpleNamespace(session=1),
                               snapshot=lambda: SimpleNamespace(connected=True), _now=lambda: 0.0)
    row = DryerControl(runtime(profiles.ACE2)).status()
    assert row["humidity_supported"] is True and row["humidity_reading"] is None
    assert DryerControl(runtime(profiles.ACE1)).status()["humidity_supported"] is False
    passed = profiles.ACE2.__class__(**dict(profiles.ACE2.__dict__,
                                            humidity_reading=profiles.HumidityReading("env", 0.1, 12)))
    assert DryerControl(runtime(passed)).status()["humidity_reading"] == {
        "source": "env", "resolution_rh": 0.1, "min_samples": 12, "resolution_c": 1.0}


def test_a_dryer_status_that_is_not_a_known_state_is_abnormal():
    """§1.10: an undecodable dryer block or an unknown enum is not normal; an absent block is stop."""
    from types import SimpleNamespace
    from openace.drivers import profiles
    from openace.drivers.dryer import DryerControl
    rt = SimpleNamespace(profile=profiles.ACE2, unit_id="ace0", session=SimpleNamespace(session=1),
                         snapshot=lambda: SimpleNamespace(connected=True), _now=lambda: 0.0)
    dc = DryerControl(rt)
    dc.observe({"dryer_status": {"status": "unknown"}})
    assert dc.status()["abnormal"] is True
    dc.observe({"dryer_status": {"status": "keeping", "target_temp": 45}})
    assert dc.status()["abnormal"] is False
    dc.observe({})
    assert dc.status()["abnormal"] is False and dc.status()["state"] == "unknown"
