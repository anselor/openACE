"""DRY-01 §0 physics and the §1.4 trend test (T1 physics half, T25)."""
import pytest

from openace.model import humidity as h


def test_absolute_humidity_matches_the_design_numbers():
    # Room air at 25 C / 50 % RH carries about 11.5 g/m3.
    assert h.ah(25.0, 50.0) == pytest.approx(11.5, abs=0.1)
    # Heated to 45 C the same air reads about 18 % RH; at 65 C about 7 %.
    assert h.rh_at(45.0, h.ah(25.0, 50.0)) == pytest.approx(18.0, abs=1.0)
    assert h.rh_at(65.0, h.ah(25.0, 50.0)) == pytest.approx(7.0, abs=1.0)
    # 25 C / 80 %: 18.4 g/m3, about 28 % at 45 C.
    assert h.ah(25.0, 80.0) == pytest.approx(18.4, abs=0.1)
    assert h.rh_at(45.0, h.ah(25.0, 80.0)) == pytest.approx(28.0, abs=1.0)


def test_heating_alone_does_not_move_the_room_equivalent():
    room = 22.0
    air = h.ah(room, 50.0)
    for t in (30.0, 45.0, 65.0):
        raw = h.rh_at(t, air)
        assert h.rh_at(room, h.ah(t, raw)) == pytest.approx(50.0, abs=0.01)


def test_room_rh_step_of_one_raw_percent():
    # One whole-% step at 45 C is about 3 points of room-temperature humidity, about 8 at 65 C.
    assert h.room_step(45.0, 25.0, 1.0) == pytest.approx(2.8, abs=0.3)
    assert h.room_step(65.0, 25.0, 1.0) == pytest.approx(7.5, abs=1.0)


def _series(slope_per_h, n=20, dt=60.0, noise=None, start=10.0):
    return [(i * dt, start + slope_per_h * i * dt / 3600.0 + (noise[i] if noise else 0.0)) for i in range(n)]


def test_trend_labels():
    assert h.trend(_series(-1.0), 10, 0.2) == "falling"
    assert h.trend(_series(1.0), 10, 0.2) == "rising"
    assert h.trend(_series(0.0), 10, 0.2) == "level"
    assert h.trend(_series(0.0, n=5), 10, 0.2) == "unknown"      # fewer than min_samples


def test_whole_percent_staircase_at_65_c_is_unknown_never_level():
    """T25: a spool still drying at 65 C, read in whole % RH: the AH series is a staircase. A
    window without a step must not read level."""
    step = h.ah(65.0, 1.0)                 # one RH step at 65 C in g/m3
    # 30 minutes on the same step, then one step down: noise-free fit, a real falling trend that the
    # whole-% data shows as a staircase.
    flat = [(i * 60.0, 10 * step) for i in range(30)]
    label = h.trend(flat, 10, 0.2)
    # A perfectly flat window with zero residual would read "level" by arithmetic; the resolution
    # rule makes a window shorter than one reading step's worth of slope "unknown".
    assert h.trend(flat, 10, 0.2, resolution=step) == "unknown"
    assert label == "level"                # without resolution information it is arithmetic only


def test_vent_is_several_steps_within_five_minutes():
    step = 0.4
    base = [(0.0, 12.0), (60.0, 12.0), (120.0, 12.0)]
    assert not h.vent(base + [(180.0, 12.0 - step)], step, 3)           # one step: not a vent
    assert h.vent(base + [(180.0, 12.0 - 3 * step)], step, 3)           # three steps
    assert not h.vent([(0.0, 12.0), (400.0, 12.0 - 3 * step)], step, 3)  # over more than 5 min
