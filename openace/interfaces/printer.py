"""Printer contract implemented by every printer TARGET (openace_printer_<model>.py) and by the test simulator.

Separation batch A4 (2026-09-21): the coordinator reaches every method through `getattr(printer, name,
None)`, so this file is the ONE statement of what a target must provide. `REQUIRED_PRINTER_METHODS` is
the motion-target contract itself: a printer object missing any of them is refused at start-up, before
any hook or timer is installed and before any device port opens (`missing_printer_methods`).
`OPTIONAL_PRINTER_METHODS` are capability-gated: their absence is "this target cannot do that" and the
operation that needs one refuses by name. Nothing here names a printer model; the words for mount
evidence, dock state and sensors are the target's own.
"""
from dataclasses import dataclass
from typing import Callable, Dict, Iterable, List, Optional, Protocol, Tuple

from .types import Event, OpResult, PrinterCapabilities, PrinterSnapshot


@dataclass(frozen=True)
class PrinterHead:
    id: str
    extruder: str
    physical_index: int
    toolhead_sensor: Optional[str] = None
    # PURGE-02: `[openace_head] sensor_to_nozzle_mm` (head sensor trigger to first plastic); None = not measured.
    sensor_to_nozzle_mm: Optional[int] = None


class PrinterHeads:
    """Immutable printer-facing projection of configured heads."""
    def __init__(self, heads: Iterable[PrinterHead]):
        self._heads = dict((h.id, h) for h in heads)  # type: Dict[str, PrinterHead]
        self._by_extruder = dict((h.extruder, h.id) for h in self._heads.values())

    def ids(self):
        return tuple(sorted(self._heads))

    def get(self, head: str) -> PrinterHead:
        return self._heads[head]

    def head_for_extruder(self, extruder: str) -> Optional[str]:
        return self._by_extruder.get(extruder)

REQUIRED_PRINTER_METHODS = (
    "capabilities", "snapshot", "subscribe", "start", "stop", "begin_operation", "end_operation",
    "preflight", "select_head", "set_temp", "park", "settle_motion", "verify_motion_stopped",
    "read_presence", "mounted",
)
OPTIONAL_PRINTER_METHODS = (
    "finish_load", "auto_unload_recipe", "preflight_load",
    "extrude", "retract", "at_park",
    "quiet_sensor", "restore_sensor", "mount_evidence", "sensor_modes", "sensor_notes",
    "capture_resume_state", "restore_resume_state", "verify_print_ready", "prepare_resume_handoff",
    "is_safety_exception", "prepare_return_state", "capture_interrupt_state", "capture_print_intent",
    "bind_interrupt_state", "restore_wait_target",
    "run_checked_temperature_wait", "wait_for_physical_heater", "min_extrude_temp",
    "tip_limits", "heat_and_settle", "save_tip_state", "run_tip_segment", "restore_tip_state",
    "is_shutdown", "home_axes",
)


def missing_printer_methods(printer) -> List[str]:
    """The required methods `printer` does not provide as callables, in contract order."""
    return [name for name in REQUIRED_PRINTER_METHODS if not callable(getattr(printer, name, None))]


class Printer(Protocol):
    def run_checked_temperature_wait(self, gcmd, original, checkpoint: Callable,
                                     prepare: Callable) -> bool:
        """Optional qualified native wait; False preserves opaque original dispatch."""
        ...

    def restore_wait_target(self, sensor: str, intent: Optional[Dict]) -> None:
        """Optional non-waiting restore of captured physical heat before sensor-wait replay.

        Never infer a target from the command's temperature bounds; non-heater
        sensors have no target. Missing original heater intent refuses replay.
        """
        ...

    def is_safety_exception(self, exc: Exception) -> bool:
        """Optional target classifier for safety precedence when exception cleanup also fails.

        Klipper targets recognise their own unclassified command errors. Simulator targets may
        omit this port; core never interprets an exception message or imports a host error type.
        """
        ...

    def capture_interrupt_state(self) -> Dict:
        """Optional synchronous native modal/coordinate snapshot before park or recovery.

        No G-code dispatch, mutex wait or physical movement. Unavailable/non-finite evidence raises
        rather than supplying an invented return position.
        """
        ...

    def capture_print_intent(self) -> Dict:
        """Optional physical heater-target snapshot, preserving deliberate zero separately from absent.

        Measured temperature and recovery loading heat are not original sliced target evidence.
        """
        ...

    def bind_interrupt_state(self, saved: Dict, interrupted: Dict) -> Dict:
        """Optional binding of original return metadata to this pause's target-owned states.

        Keeps newly established vendor park metadata and issues no return MOVE.
        """
        ...

    def prepare_return_state(self, saved: Dict, head: str) -> Dict:
        """Optional: rebase original logical return metadata into the selected head's frame.

        Does not move. Preserves E and modal state, verifies the required head, and rejects an
        unreadable native frame rather than inventing coordinates. Returns the complete metadata.
        """
        ...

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
        """Every reason the named actions (change_tool, park, purge, wipe) could not be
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

    def home_axes(self, head: str, axes, op_id: str) -> OpResult:
        """Home whichever of `axes` are not homed, with the printer's own homing routine (which routine
        is the target's business). ACTION_DONE / ACTION_FAILED with `op` "home"; done at once when
        nothing needs homing. Refused (failed, never raised) inside a print. Called before every park;
        absent: the park itself decides what an unhomed printer means."""
        ...

    def feed_positions(self, head: str) -> int:
        """How many alternate feed positions this printer offers for `head` (0: none). When a load
        does not make it into the head, the coordinator retries from each in turn."""
        ...

    def feed_position(self, head: str, index: int, op_id: str) -> OpResult:
        """Move the mounted head to alternate feed position `index` (1..feed_positions), or back to
        the filament-change position with `index` 0. Where the positions are and how the head gets
        there are the target's business; ACTION_DONE when it is there."""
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
    # things, stated per method below: the OPERATION that needs it refuses by name (tip shaping,
    # finish_load, extrude, retract, auto_unload_recipe, at_park,
    # ...), or the CHECK it would add is simply not made (preflight_load, quiet_sensor /
    # restore_sensor, mount_evidence, sensor_modes / sensor_notes). A target without a runout sensor
    # to quiet is therefore fine; a target that has one but omits quiet_sensor will have it fire
    # mid-change.

    # ---- tip shaping (TIP-01): openACE's coordinator runs the sequence; the target only runs moves.
    def tip_limits(self, head: str):
        """`(HeadLimits, "")` (openace/domain/tip_recipe.py): the head's extrude-only distance and
        speed limits, load and capture distances and heater range; or `(None, why not readable)`."""
        ...

    def heat_and_settle(self, head: str, target_c: float, op_id: str, abort_check: Callable = None,
                        timeout_s: float = 300.0, settle_s: float = 3.0, band_c: float = 2.0) -> OpResult:
        """Heat or cool the head to `target_c` through the physical heater, and settle within `band_c`
        for `settle_s`. Polls `abort_check`; ACTION_DONE / ACTION_FAILED with `op` "tip_heat"
        (`stopped` True in the data when a stop ended it)."""
        ...

    def save_tip_state(self, head: str, op_id: str) -> Tuple[bool, str]:
        """Save the print's G-code state once, before the first segment."""
        ...

    def run_tip_segment(self, head: str, moves, op_id: str) -> OpResult:
        """Run `moves` ((E mm, F mm/min, dwell s), ...) back to back at 100 % speed and flow, relative
        E, with a stop checkpoint between moves, then a barrier. ACTION_DONE / ACTION_FAILED with `op`
        "tip_segment". Never saves or restores state itself."""
        ...

    def restore_tip_state(self, head: str, op_id: str) -> Tuple[bool, str]:
        """Restore the state `save_tip_state` saved (no move), on every exit; not after a shutdown."""
        ...

    def finish_load(self, head: str, purge_mm3: float, op_id: str, push_mm: Optional[float] = None,
                    step_down_c: Optional[float] = None, prime_mm3: Optional[float] = None,
                    on_step=None) -> OpResult:
        """Push `push_mm` to the nozzle (None: the target's own load length), purge `purge_mm3`, and
        wipe after a load; with `step_down_c`, then set and wait for that temperature and purge
        `prime_mm3` there (PURGE-02). `on_step(key)` says "push" and "purge" as each starts. Without
        it no load completes."""
        ...

    def auto_unload_recipe(self, head: str, profile):
        """`({"remainders": {profile name: mm}, "profile": name}, problems)`: what the extruder still
        retracts after `profile`'s tip shape on this head (`load_mm + capture_mm + margin - net`), and
        every target prerequisite of the automatic unload that is missing."""
        ...

    def is_shutdown(self) -> bool:
        """Whether the printer has shut down (no G-code may be sent: tip shaping restores nothing)."""
        ...

    def extrude(self, head: str, mm: int, op_id: str) -> OpResult:
        """One capture half-step: the extruder ALONE pushes `mm` whole
        millimetres, 1..10, at 100% speed and flow, and completes only after the motion barrier.
        `OpResult.ok` False = refused before anything was issued; otherwise the outcome arrives as
        ACTION_DONE / ACTION_FAILED with `data["op"] == "extrude"`. A target without this method
        cannot load a head whose `capture_mm` is set."""
        ...

    def retract(self, head: str, mm: int, op_id: str) -> OpResult:
        """The extruder ALONE pulls back `mm` whole millimetres, 1..40, at 100% speed and flow, completing
        after the motion barrier (the paired reverse of an automatic unload). Same contract as `extrude`
        otherwise."""
        ...

    def at_park(self, head: str) -> Tuple[bool, str]:
        """C1 revalidation: is the toolhead within the target's tolerance of its park position, in the
        same offset frame the park commands in? `(ok, reason)`, read fresh; observation only."""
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
