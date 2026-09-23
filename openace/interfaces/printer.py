"""Printer contract implemented by every printer TARGET (openace_printer_<model>.py) and by the test simulator.

Separation batch A4 (2026-09-21): the coordinator reaches every method through `getattr(printer, name,
None)`, so this file is the ONE statement of what a target must provide. `REQUIRED_PRINTER_METHODS` is
the motion-target contract itself: a printer object missing any of them is refused at start-up, before
any hook or timer is installed and before any device port opens (`missing_printer_methods`).
`OPTIONAL_PRINTER_METHODS` are capability-gated: their absence is "this target cannot do that" and the
operation that needs one refuses by name. Nothing here names a printer model; the words for mount
evidence, dock state and sensors are the target's own.
"""
from typing import Callable, List, Optional, Protocol, Tuple

from .types import Event, OpResult, PrinterCapabilities, PrinterSnapshot

REQUIRED_PRINTER_METHODS = (
    "capabilities", "snapshot", "subscribe", "start", "stop", "begin_operation", "end_operation",
    "preflight", "select_head", "set_temp", "park", "settle_motion", "verify_motion_stopped",
    "read_presence", "mounted",
)
OPTIONAL_PRINTER_METHODS = (
    "unload_prep", "finish_load", "auto_unload_recipe", "preflight_auto_unload", "preflight_load",
    "preflight_qualify", "preflight_reverse", "extrude", "retract", "assist_pull", "at_park",
    "quiet_sensor", "restore_sensor", "mount_evidence", "sensor_modes", "sensor_notes",
)


def missing_printer_methods(printer) -> List[str]:
    """The required methods `printer` does not provide as callables, in contract order."""
    return [name for name in REQUIRED_PRINTER_METHODS if not callable(getattr(printer, name, None))]


class Printer(Protocol):
    # ------------------------------------------------------------------ required
    def capabilities(self) -> PrinterCapabilities:
        """What is QUALIFIED on this machine, per head; never what is merely registered."""
        ...

    def snapshot(self) -> PrinterSnapshot:
        """Session, sequence, active head, per-head mounted/temps/sensors, read fresh."""
        ...

    def subscribe(self, callback: Callable[[Event], None]) -> None:
        """Deliver every printer event (ACTION_DONE / ACTION_FAILED / SENSOR_CHANGED / ...) to `callback`."""
        ...

    def start(self) -> None:
        """Install the target's hooks; an idle printer must run no openACE timer afterwards."""
        ...

    def stop(self) -> None:
        """Remove every hook and timer `start` installed and put the vendor's objects back as found."""
        ...

    def begin_operation(self, seconds: float) -> None:
        """An operation is starting and may last `seconds`: sample (heaters, fallback presence) for
        exactly that long and no longer."""
        ...

    def end_operation(self) -> None:
        """The operation ended: drop its sampling and any heat watch it armed. Idempotent."""
        ...

    def preflight(self, actions) -> List[str]:
        """Every reason the named actions (change_tool, park, unload_prep, purge, wipe) could not be
        carried out, found BEFORE anything moves: a missing macro, an unqualified token, an unchecked
        unit. Empty = nothing wrong. Each problem names what to fix."""
        ...

    def select_head(self, head: str, op_id: str) -> OpResult:
        """Make `head` the mounted, active head. The outcome is ACTION_DONE / ACTION_FAILED for op_id."""
        ...

    def set_temp(self, head: str, target: float, op_id: str) -> OpResult:
        """Heat `head` to `target`; ACTION_DONE when within the ready band."""
        ...

    def park(self, head: str, op_id: str) -> OpResult:
        """Move the mounted head to the target's filament-change position; never unmount it."""
        ...

    def settle_motion(self) -> Tuple[bool, str]:
        """The printer's motion barrier (`toolhead.wait_moves()`), run before anything reads position,
        mount or temperature: `gcode_position` is the commanded endpoint, not where the machine is.
        `(ok, reason)`; False when the barrier raised or the printer is shut down. Only a barrier
        that RETURNS is evidence that the machine is idle."""
        ...

    def verify_motion_stopped(self) -> Tuple[bool, str]:
        """Recovery's re-run of the barrier for an operation whose toolhead state is unknown."""
        ...

    def read_presence(self, head: str) -> Optional[bool]:
        """The head's presence sensor, read fresh: True / False, or None when the head has no
        presence sensor (a motion sensor is NOT presence evidence). Required as a method; a target
        without sensors answers None."""
        ...

    def mounted(self, head: str) -> bool:
        """The ONE mount predicate: has the target positively verified that `head` is on the
        carriage and usable? Read fresh; fails closed. `snapshot().mounted` is this, per head."""
        ...

    # ------------------------------------------------------------------ capability-gated
    # The coordinator looks each of these up with `getattr(..., None)`. Absence means one of two
    # things, stated per method below: the OPERATION that needs it refuses by name (unload_prep,
    # finish_load, extrude, retract, assist_pull, auto_unload_recipe, at_park, preflight_qualify,
    # preflight_reverse), or the CHECK it would add is simply not made (preflight_load, quiet_sensor /
    # restore_sensor, mount_evidence, sensor_modes / sensor_notes). A target without a runout sensor
    # to quiet is therefore fine; a target that has one but omits quiet_sensor will have it fire
    # mid-change.

    def unload_prep(self, head: str, material: str, op_id: str) -> OpResult:
        """Tip shaping / the vendor's unload preparation for `material`. Without it no ACE unload."""
        ...

    def finish_load(self, head: str, purge_mm3: float, op_id: str) -> OpResult:
        """Purge `purge_mm3` and wipe after a load. Without it no load completes."""
        ...

    def auto_unload_recipe(self, head: str, material: str):
        """The target's unload recipe for `material` (remainders, classes) for the automatic ACE
        retract, or a reason it has none."""
        ...

    def preflight_auto_unload(self, head: str, material: str) -> List[str]:
        """Every reason the automatic unload could not run for `material`, before it begins."""
        ...

    def extrude(self, head: str, mm: int, op_id: str) -> OpResult:
        """One capture half-step: the extruder ALONE pushes `mm` whole
        millimetres, 1..10, at 100% speed and flow, and completes only after the motion barrier.
        `OpResult.ok` False = refused before anything was issued; otherwise the outcome arrives as
        ACTION_DONE / ACTION_FAILED with `data["op"] == "extrude"`. A target without this method
        cannot load a head whose `capture_mm` is set."""
        ...

    def retract(self, head: str, mm: int, op_id: str) -> OpResult:
        """The cleanup retract of a capture qualification trial (plan 2026-09-18): the extruder ALONE
        pulls back `mm` whole millimetres, 1..40, at 100% speed and flow, completing after the motion
        barrier. Same contract as `extrude` otherwise. A target without it cannot begin a
        qualification trial."""
        ...

    def assist_pull(self, head: str, mm: int, op_id: str) -> OpResult:
        """FORWARD: the extruder pulls `mm` whole millimetres (1..100) of filament IN from the ACE
        while the ACE's feed assist is on (the assisted capture step). Not a retract. Same
        completion contract as `extrude`; without it an assisted capture refuses by name."""
        ...

    def at_park(self, head: str) -> Tuple[bool, str]:
        """C1 revalidation: is the toolhead within the target's tolerance of its park position, in the
        same offset frame the park commands in? `(ok, reason)`, read fresh; observation only."""
        ...

    def preflight_qualify(self, head: str, target_c: float) -> List[str]:
        """Q-preflight, the target's half: the frozen target against `min_extrude_temp`, the
        extrude/retract entry points present, the park target declared, the mount evidence objects
        present. Nothing about purge or wipe. Empty = nothing wrong."""
        ...

    def preflight_reverse(self, head: str, target_c: float) -> List[str]:
        """Every reason a reverse (unload-side) qualification could not run."""
        ...

    def preflight_load(self, head: str, target_c: float, purge_mm3: float,
                       capture_mm: Optional[float] = None) -> List[str]:
        """Every load number checked BEFORE selection, park or feed (R-preflight): the TARGET
        temperature against `min_extrude_temp` (a cold head is a valid start), the whole extrude-only
        distance (load + capture + purge in mm) against `max_extrude_only_distance`, and every entry
        point and object the load needs, each named in its own problem string. Empty = nothing wrong.
        `capture_mm` defaults to the target's configured value for the head. Absent: these checks
        are not made (the coordinator's own number checks still run)."""
        ...

    def quiet_sensor(self, head: str) -> Tuple[bool, str]:
        """Disable `head`'s runout sensor for the filament manipulation that follows (R-runout),
        recording the state the vendor left it in and cancelling any pause the vendor had scheduled.
        Called after selection and park. `(ok, reason)`; a False fails the operation before any feed,
        and `restore_sensor` must still be called (a partial setup is restored). Absent: nothing
        is quieted and the operation proceeds (right only for a target with no runout sensor)."""
        ...

    def restore_sensor(self, head: str) -> Tuple[bool, str]:
        """Put `head`'s runout sensor back exactly as recorded, on EVERY exit of the operation
        (success, failure, abort). Never raises: on a shutdown the sensor is left disabled, the fact is
        logged and recorded for status, and the original failure stays what the operator sees."""
        ...

    def mount_evidence(self, head: str) -> str:
        """The target's own words for its mount evidence, naming the piece that failed. Without it
        the coordinator reports "not mounted" with no detail."""
        ...

    def sensor_modes(self):
        """`{head: "event" | "sampled" | "none"}` for status: sampled arrival is weaker evidence."""
        ...

    def sensor_notes(self):
        """`{head: note}` for a sensor the target could not restore, for status."""
        ...
