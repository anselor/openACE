"""Plain-data types shared by the coordinator and the hardware contracts."""
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from ..model.loaded import FilamentIdentity


class EventKind:
    ASSIST_READY = "assist_ready"
    SLOT_INSERTED = "slot_inserted"
    SLOT_REMOVED = "slot_removed"
    # A slot's tri-state presence as REPORTED changed (True/False/None). Informational: it is never a
    # removal, and the coordinator does not act on it; publication republishes lane_data from it.
    SLOT_PRESENCE_CHANGED = "slot_presence_changed"
    MOTION_DONE = "motion_done"
    MOTION_FAULT = "motion_fault"
    MOTION_STOPPED = "motion_stopped"
    ACTION_DONE = "action_done"
    CONNECTION_LOST = "connection_lost"
    CONNECTION_RESTORED = "connection_restored"
    SENSOR_CHANGED = "sensor_changed"
    HEAD_SELECTED = "head_selected"
    HEATER_READY = "heater_ready"
    ACTION_FAILED = "action_failed"


@dataclass(frozen=True)
class Event:
    kind: str
    source: str
    session: int
    seq: int
    op_id: Optional[str]
    data: Dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class OpResult:
    ok: bool
    op_id: str
    reason: str = ""


@dataclass(frozen=True)
class UnitCapabilities:
    feed_assist: bool
    rfid: bool
    dryer: bool
    max_feed_mm: int
    max_feed_s: float
    concurrent_slots: bool
    stop_survives_disconnect: bool
    assist_device_bounded: bool
    slots: int = 4
    rollback_assist: bool = False  # protocol support, NOT hardware qualification


@dataclass(frozen=True)
class SlotSnapshot:
    index: int
    present: Optional[bool]
    has_identity: bool
    # idle | feeding | retracting | assisting | error | unknown. `unknown` means the driver has no
    # observation of this slot, which is NOT the same as observing that it is idle (phase-3 R4).
    motion: str
    identity: Optional[FilamentIdentity]
    firmware_identified: bool = False
    filament_state: Optional[int] = None
    filament_word: Optional[str] = None

    @property
    def moving(self) -> bool:
        return self.motion in ("feeding", "retracting", "assisting")

    @property
    def known_idle(self) -> bool:
        """The unit REPORTED this slot not moving. Absence of a report is not this.

        `not moving` and `known_idle` differ exactly on `unknown`, and that difference is what keeps an
        unobserved slot from being read as a confirmed stop.
        """
        return self.motion == "idle"


def slot_presence_refusal(unit: str, slot: int, slots: List[SlotSnapshot]) -> str:
    entry = next((s for s in slots if s.index == slot), None)
    if entry is not None and entry.present is True:
        return ""
    if entry is not None and entry.present is False:
        return "slot %s:%d is empty (the unit reports no filament)" % (unit, slot)
    return ("presence of slot %s:%d is not available (filament state %r/%r); "
            "positive presence evidence is required" %
            (unit, slot, entry.filament_state if entry else None,
             entry.filament_word if entry else None))


@dataclass(frozen=True)
class UnitSnapshot:
    unit: str
    session: int
    seq: int
    connected: bool
    slots: List[SlotSnapshot]
    fault: Optional[str]


# What a head's toolhead sensor is, as four separate answers (D2, ruling 6). "No toolhead sensor" used
# to be the message for all four, which sent an operator whose sensors were wired, configured and
# working off to look for a sensor that was already there.
SENSOR_NONE = "none"              # nothing is configured for this head
SENSOR_MOTION = "motion"          # a motion sensor: it reports movement, never presence
SENSOR_UNQUALIFIED = "unqualified"  # a presence sensor whose per-head contract has not been checked
SENSOR_QUALIFIED = "qualified"    # a presence sensor openACE may treat as evidence


@dataclass(frozen=True)
class HeadCapabilities:
    #: True only for a QUALIFIED presence sensor: the one state in which a reading may be promoted to
    #: verified evidence (a sensor-terminated feed, `Evidence.TOOLHEAD_SENSOR`).
    toolhead_sensor: bool
    tip_shaping: bool
    heat_while_docked: bool      # the target tolerates heating a head that is parked / not mounted (token name kept for config compatibility)
    nozzle: float
    #: Which of the four states above applies. Left empty by a caller that predates the distinction,
    #: and then derived from `toolhead_sensor` so nothing changes meaning underneath it.
    sensor_state: str = ""
    #: The configured object's name, so a refusal can say which sensor it is talking about.
    sensor_name: str = ""
    #: Capture: `[openace_head] capture_mm`, inlet switch to gear nip plus
    #: margin, whole millimetres; 0 = unset, and a sensor-guided load is refused naming the option.
    capture_mm: int = 0
    #: `[openace_head] capture_step_mm`: the largest COMMANDED relative displacement between the ACE
    #: and the extruder during capture, 1..10.
    capture_step_mm: int = 5

    @property
    def sensor(self) -> str:
        return self.sensor_state or (SENSOR_QUALIFIED if self.toolhead_sensor else SENSOR_NONE)

    @property
    def sensor_reports_presence(self) -> bool:
        """Can this sensor be ASKED whether filament is there? Qualification is a separate question."""
        return self.sensor in (SENSOR_QUALIFIED, SENSOR_UNQUALIFIED)


@dataclass(frozen=True)
class PrinterCapabilities:
    heads: Dict[str, HeadCapabilities]


@dataclass(frozen=True)
class PrinterSnapshot:
    session: int
    seq: int
    active_head: Optional[str]
    #: head -> on the carriage by the adapter's ONE mount predicate (D3): active extruder AND dock
    #: switch AND hall band, read fresh in one pass and failing closed. Not "is the active extruder".
    mounted: Dict[str, bool]
    temps: Dict[str, Tuple[float, float]]        # head -> (current, target)
    sensors: Dict[str, Optional[bool]]           # head -> filament present, None = no sensor / unknown
