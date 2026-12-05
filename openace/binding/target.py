"""The per-printer TARGET layer's defaults, and how they meet the operator's [openace] config.

Batch A of the core/target separation (2026-09-21): nothing printer-specific may be a default in the
general config model. A printer adapter supplies `TargetDefaults`; `resolve_target` applies each one
only where the operator left the option UNSET (`None`), so an explicit value always wins and an
explicit empty value is a configuration error, never a silent fallback.
"""
from dataclasses import dataclass, field
from typing import Callable, Dict, Optional, Tuple

from .config_model import ConfigError, OpenACEConfig

MACRO_ROLES = ("change_tool", "park", "purge", "wipe", "home")
FILAMENT_ROLES = ("load", "unload", "retract", "purge")


@dataclass
class FilamentCommand:
    """A vendor per-head filament command openACE routes on ACE-fed heads (batch A3). `role` is what
    the command means (FILAMENT_ROLES); `head_parameter` is the argument that carries the PHYSICAL
    extruder index and `default_index` what an omitted argument means on that printer. The general
    layer never assumes the name, the parameter or its default."""
    name: str
    role: str
    head_parameter: str = "T"
    default_index: int = 0


@dataclass
class TargetDefaults:
    """What a printer adapter knows about its machine that used to be general defaults.

    `macros`: role -> macro name for the roles in MACRO_ROLES the target supports; a missing role means
    the target has no such entry point and the action refuses by name in preflight.
    `mount_hall` / `mount_hall_band`: the target's mount-evidence object and accepted band, or None.
    `dock_sensor`: extruder index -> dock sensor object name, or None when the target has no dock.
    """
    macros: Dict[str, str] = field(default_factory=dict)
    mount_hall: Optional[str] = None
    mount_hall_band: Optional[Tuple[float, float]] = None
    dock_sensor: Optional[Callable[[int], Optional[str]]] = None
    # PURGE-02: the purge every load gets at least (mm^3, unscaled) and Orca's `min_flush_vol` added to
    # the colour formula. A target states its own; these are only what a target that says nothing gets.
    purge_minimum_mm3: float = 15.0
    min_flush_vol_mm3: float = 0.0
    # PURGE-02: the scale on openACE's own computed purge for a head whose `[openace_head]
    # purge_multiplier` is not set (the slicer's table purge is never scaled).
    purge_multiplier: float = 1.0


@dataclass
class ResolvedTarget:
    macros: Dict[str, str]
    mount_hall: str
    mount_hall_band: Optional[Tuple[float, float]]
    dock_sensor: Optional[Callable[[int], Optional[str]]]
    purge_minimum_mm3: float = 15.0
    min_flush_vol_mm3: float = 0.0
    purge_multiplier: float = 1.0


def resolve_target(cfg: OpenACEConfig, defaults: TargetDefaults) -> ResolvedTarget:
    """Operator config where set, target default otherwise; validated once, before any consumer."""
    for role in defaults.macros:
        if role not in MACRO_ROLES:
            raise ConfigError("the printer adapter names an unknown macro role %r" % role)
    macros = {}
    for role in MACRO_ROLES:
        configured = getattr(cfg, "%s_macro" % role)
        name = configured if configured is not None else defaults.macros.get(role)
        if name is not None:
            if not str(name).strip():
                raise ConfigError("[openace] %s_macro must name a macro; leave it out to use the printer "
                                  "adapter's default" % role)
            macros[role] = str(name).strip()
    hall = cfg.mount_hall if cfg.mount_hall is not None else (defaults.mount_hall or "")
    band = cfg.mount_hall_band if cfg.mount_hall_band is not None else defaults.mount_hall_band
    if band is not None:
        band = (float(band[0]), float(band[1]))
        if not band[0] <= band[1]:
            raise ConfigError("the printer adapter's mount_hall_band default is not lo <= hi: %r" % (band,))
    return ResolvedTarget(macros=macros, mount_hall=str(hall).strip(), mount_hall_band=band,
                          dock_sensor=defaults.dock_sensor, purge_minimum_mm3=float(defaults.purge_minimum_mm3),
                          min_flush_vol_mm3=float(defaults.min_flush_vol_mm3),
                          purge_multiplier=float(defaults.purge_multiplier))
