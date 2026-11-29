"""What a unit declares it can do, as the core asks it (docs/design/2026-09-28-unit-contract.md).

The core reads unit behaviour ONLY through `capabilities()`: never a driver attribute, never a driver's
configuration. These helpers are the questions the core asks, named for what it needs to know.
"""
from ..interfaces.types import ASSIST_BUFFER


def measures_travel(unit) -> bool:
    """The unit's completions carry measured travel (an Observation that can be `measured`)."""
    return bool(unit.capabilities().measures_travel)


def assist_probe_travel(unit) -> bool:
    """An unloaded assist session has qualified, session-wide stop-time travel."""
    return bool(unit.capabilities().assist_probe_travel)


def buffer_assist(unit) -> bool:
    """The unit's assist follows the extruder's pull until it is told to stop."""
    return unit.capabilities().assist.kind == ASSIST_BUFFER


def assist_required_while_loading(unit) -> bool:
    """An idle unit blocks the extruder pulling filament, so a load must keep assist on."""
    return bool(unit.capabilities().assist.required_while_loading)


def default_speed(unit):
    """The unit's default move speed in mm/s, or None when it takes no per-move speed."""
    speeds = unit.capabilities().speeds
    return speeds.default_mm_s if speeds is not None else None


def accepts_speed(unit) -> bool:
    return unit.capabilities().speeds is not None


def holds_filament_when_idle(unit) -> bool:
    """An idle unit grips its filament, so nothing else can push or pull it through the unit.

    The same physical fact as `assist_required_while_loading`, asked from the other side: an ACE 2
    clamps whenever it is neither feeding nor assisting, an ACE 1 lets go by itself (three other
    projects' drivers agree; docs/research/ace-v1-external-sources.md). Not measured by us on an ACE 1.
    """
    return bool(unit.capabilities().assist.required_while_loading)
