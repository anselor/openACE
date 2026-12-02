"""Humidity physics and the trend test for humidity-controlled drying (DRY-01 §0, §1.4).

Pure: plain numbers in, plain numbers out. Relative humidity depends on the air's temperature, so the
controller works in absolute humidity (g/m3), which does not change when air is merely heated, and shows
it back as the relative humidity the same air would read at room temperature.
"""
import math
from typing import Iterable, List, Optional, Sequence, Tuple


def vapour_pressure(t_c: float) -> float:
    """Saturation vapour pressure over water, hPa (Magnus, 6.112 / 17.62 / 243.12)."""
    return 6.112 * math.exp(17.62 * t_c / (243.12 + t_c))


def ah(t_c: float, rh: float) -> float:
    """Absolute humidity, g/m3, of air at `t_c` C reading `rh` % RH."""
    return 216.7 * (rh / 100.0) * vapour_pressure(t_c) / (t_c + 273.15)


def rh_at(t_c: float, ah_g: float) -> float:
    """The relative humidity, %, that air holding `ah_g` g/m3 reads at `t_c` C."""
    return 100.0 * ah_g * (t_c + 273.15) / (216.7 * vapour_pressure(t_c))


def room_step(t_c: float, room_c: float, resolution_rh: float) -> float:
    """How many points of room-temperature humidity one reading step (`resolution_rh` % at `t_c`) is."""
    return rh_at(room_c, ah(t_c, resolution_rh))


def fit(samples: Sequence[Tuple[float, float]]) -> Optional[Tuple[float, float]]:
    """Least-squares slope of (seconds, value) samples, per HOUR, and its standard error. None when it
    cannot be computed (fewer than three samples, or no spread in time)."""
    n = len(samples)
    if n < 3:
        return None
    mx = sum(t for t, _ in samples) / n
    my = sum(v for _, v in samples) / n
    sxx = sum((t - mx) ** 2 for t, _ in samples)
    if sxx <= 0:
        return None
    slope = sum((t - mx) * (v - my) for t, v in samples) / sxx
    resid = sum((v - (my + slope * (t - mx))) ** 2 for t, v in samples)
    se = math.sqrt(resid / (n - 2) / sxx)
    return slope * 3600.0, se * 3600.0


def trend(samples: Sequence[Tuple[float, float]], min_samples: int, slope_max: float,
          resolution: Optional[float] = None) -> str:
    """`falling`, `rising`, `level` or `unknown` (§1.4).

    falling: slope + 2 SE < 0; rising: slope - 2 SE > 0; level: |slope| + 2 SE < `slope_max` (per hour).
    Fewer than `min_samples` samples is unknown. `resolution` (the size of one reading step) guards the
    staircase of coarse data (N1): a window too short for a slope of `slope_max` to have moved the reading
    by one step cannot show that the series is level, so it is unknown, never level."""
    if len(samples) < max(3, int(min_samples)):
        return "unknown"
    result = fit(samples)
    if result is None:
        return "unknown"
    slope, se = result
    if slope + 2 * se < 0:
        return "falling"
    if slope - 2 * se > 0:
        return "rising"
    if abs(slope) + 2 * se < slope_max:
        if resolution is not None and resolution > 0:
            span_h = (samples[-1][0] - samples[0][0]) / 3600.0
            if slope_max * span_h < resolution:
                return "unknown"
        return "level"
    return "unknown"


def vent(samples: Sequence[Tuple[float, float]], step: float, steps: int, within_s: float = 300.0) -> bool:
    """A vent: the newest reading is at least `steps` reading steps below some reading of the last
    `within_s` seconds (§1.4). A single one-step change is not a vent."""
    if not samples or step <= 0:
        return False
    t_last, v_last = samples[-1]
    recent = [v for t, v in samples if t_last - t <= within_s]
    return bool(recent) and max(recent) - v_last >= steps * step - 1e-9
