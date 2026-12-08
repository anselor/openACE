"""Plain-data types shared by the coordinator and the hardware contracts."""
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

from ..domain.identity import FilamentIdentity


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


class FailureClass:
    """A motion failure's typed class (recovery tracks 00 §5), carried as `failure_class` in a
    MOTION_FAULT's data. POSSIBLY_EXECUTED: the command may have been written or accepted and its end
    was never observed, so the unit holds a stop obligation. NOT_SUBMITTED: the unit explicitly
    refused it, or it never reached the wire; nothing moved and nothing is held."""
    POSSIBLY_EXECUTED = "possibly_executed"
    NOT_SUBMITTED = "not_submitted"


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


# OpResult.reason for a protocol method the unit implements but whose capability it does not declare.
UNSUPPORTED = "unsupported"


# Assist kinds a unit can declare (docs/design/2026-09-28-unit-contract.md).
ASSIST_NONE = "none"          # the unit cannot push filament on its own
ASSIST_BUFFER = "buffer"      # the unit follows the extruder's pull until told to stop
ASSIST_BOUNDED = "bounded"    # the unit's own assist ends by itself after a bounded distance or time


class AssistUse:
    """Why an assist session exists.

    The caller names the use on `assist(...)`; telemetry classifies the session's observations by it.
    """
    UNLOADED_PROBE = "unloaded_probe"
    REGULATED_PULL = "regulated_pull"


@dataclass(frozen=True)
class FinishLoadReport:
    """Target evidence for completed extruder travel during ``finish_load``."""
    extruded_mm: Optional[float]
    complete: bool
    source: str


@dataclass(frozen=True)
class AssistCaps:
    kind: str = ASSIST_NONE
    rollback: bool = False                 # it can also assist toward the unit (protocol support only)
    bounded: bool = False                  # the device, not the host, ends the assist
    # An idle unit blocks the extruder pulling filament, so a load must keep assist on while it pulls.
    required_while_loading: bool = False


@dataclass(frozen=True)
class SpeedCaps:
    """`feed`/`retract` accept `speed_mm_s` in [min_mm_s, max_mm_s]; `default_mm_s` is used without it."""
    min_mm_s: int
    max_mm_s: int
    default_mm_s: int


@dataclass(frozen=True)
class ParkCaps:
    native_unload: bool = False    # the unit has its own unload-to-park operation (`unload_to_park`)
    reports_parked: bool = False   # the unit reports `position` in its slot snapshots


@dataclass(frozen=True)
class CounterSamplingCaps:
    """Burst-local assist counters can be sampled without overlapping device reads."""
    assist_bursts: bool = False
    min_interval_s: float = 0.2
    max_interval_s: float = 0.5
    max_window_s: float = 600.0   # a purge after a colour change runs well past 30 s
    fields: Tuple[str, ...] = ("steps", "length", "decoder")


@dataclass(frozen=True)
class UnitCapabilities:
    """What a unit can do (docs/design/2026-09-28-unit-contract.md). Every optional behaviour is
    declared here and nowhere else; the core never probes a unit for one."""
    rfid: bool
    dryer: bool
    max_feed_mm: int
    max_feed_s: float
    concurrent_slots: bool
    stop_survives_disconnect: bool
    slots: int = 4
    measures_travel: bool = False             # completion events carry measured Observations
    assist_probe_travel: bool = False         # unloaded assist has qualified session-wide counters
    assist: AssistCaps = AssistCaps()
    speeds: Optional[SpeedCaps] = None        # None: `speed_mm_s` is refused
    max_feed_chunk_mm: Optional[int] = None   # the core feeds min(its own chunk, this)
    recovers_errors: bool = False             # `recover_error` can clear a latched slot error
    feeds_unflagged: bool = False             # `feed_regardless` feeds a slot that reads empty, as a tracked move
    park: ParkCaps = ParkCaps()
    counter_sampling: CounterSamplingCaps = CounterSamplingCaps()
    experimental: bool = False                # unverified declarations; shown, never used for control


BURST_VERIFIED = "verified"
BURST_ACTIVITY = "activity"
BURST_NO_OBSERVATION = "no_observation"


@dataclass(frozen=True)
class BurstCounterSample:
    requested_at: float
    received_at: float
    steps: Optional[float]
    length: Optional[float]
    decoder: Optional[float]
    valid: bool
    reason: str = ""
    reset: bool = False
    ambiguous_reset: bool = False


@dataclass(frozen=True)
class BurstWindowResult:
    unit: str
    device: str
    session: int
    slot: int
    assist_op_id: str
    window_id: str
    direction: str
    opened_at: float
    closed_at: float
    interval_s: float
    required_mm: float
    decoder_lower_bound_mm: float
    length_lower_bound_mm: float
    steps_lower_bound: float
    verdict: str
    samples: Tuple[BurstCounterSample, ...] = ()
    reset_epochs: int = 0
    gaps: int = 0
    reason: str = ""
    baseline_at: Optional[float] = None
    actual_interval_s: Optional[float] = None

    def status(self) -> Dict[str, Any]:
        return {
            "unit": self.unit, "device": self.device, "session": self.session,
            "slot": self.slot, "assist_op_id": self.assist_op_id,
            "window_id": self.window_id, "direction": self.direction,
            "opened_at": self.opened_at, "closed_at": self.closed_at,
            "baseline_at": self.baseline_at, "interval_s": self.interval_s,
            "actual_interval_s": self.actual_interval_s, "required_mm": self.required_mm,
            "decoder_lower_bound_mm": self.decoder_lower_bound_mm,
            "length_lower_bound_mm": self.length_lower_bound_mm,
            "steps_lower_bound": self.steps_lower_bound, "verdict": self.verdict,
            "samples": [dict(requested_at=s.requested_at, received_at=s.received_at,
                             steps=s.steps, length=s.length, decoder=s.decoder,
                             valid=s.valid, reason=s.reason, reset=s.reset,
                             ambiguous_reset=s.ambiguous_reset) for s in self.samples],
            "reset_epochs": self.reset_epochs, "gaps": self.gaps, "reason": self.reason,
        }


# Observation.status values.
OBS_MEASURED = "measured"        # every integrity check passed; travel_mm is trustworthy
OBS_UNMEASURED = "unmeasured"    # the unit cannot measure travel; travel_mm is None
OBS_REJECTED = "rejected"        # the unit measures travel, but this reading failed a check


@dataclass(frozen=True)
class Observation:
    """What a unit observed of ONE motion operation. Never reused for another operation.

    `op_id` is the motion operation that caused the travel, even when a stop ended it (the event carries
    that stop's id as `stop_op_id`). `travel_mm` is signed, + toward the head, and is only set when
    `status == OBS_MEASURED`.

    RB-34: a unit with two counts (an ACE's filament encoder and motor) that can disagree either way reports
    `travel_mm` as the SMALLER usable count (its magnitude; the credit for progress, hub clearance and
    far-out ends) and `high_mm` as the LARGER (near-rest ends and eject bounds only). `decoder_mm` (signed)
    and `motor_mm` (magnitude) are the raw counts, None when the unit has no such counter or the count was
    unusable (`unusable_counts` names those, as plain str). A unit with one count leaves `high_mm` None
    (read as |travel_mm|). `detail` is plain device evidence for diagnostics; core logic never reads it.
    """
    unit: str
    session: int
    slot: int
    op_id: str
    status: str
    travel_mm: Optional[float] = None
    reason: str = ""
    detail: Dict[str, Any] = field(default_factory=dict)
    high_mm: Optional[float] = None
    decoder_mm: Optional[float] = None
    motor_mm: Optional[float] = None
    unusable_counts: Tuple[str, ...] = ()
    commanded_mm: Optional[float] = None      # RB-34: the move's commanded length, for the evidence line

    @property
    def measured(self) -> bool:
        return self.status == OBS_MEASURED and self.travel_mm is not None


# StopStatus.delivery values.
STOP_NOT_ADMITTED = "not_admitted"
STOP_QUEUED = "queued"
STOP_WRITTEN = "written"
STOP_TIMED_OUT = "timed_out"
STOP_FAILED = "failed"
STOP_DELIVERY_UNKNOWN = "unknown"
# StopStatus.confirmation values.
STOP_CONFIRMING = "confirming"      # the driver still owns this stop and will emit a terminal event
STOP_CONFIRMED = "confirmed"
STOP_FAULTED = "faulted"
STOP_SUPERSEDED = "superseded"
STOP_DISCONNECTED = "disconnected"
STOP_CONFIRMATION_UNKNOWN = "unknown"


@dataclass(frozen=True)
class StopStatus:
    """The driver's verdict on one stop. Retained for STOP_STATUS_RETAIN_S after it is final, while the
    same session stays active; after that (or on a session change) both fields read `unknown`."""
    unit: str
    session: int
    slot: int
    op_id: str
    delivery: str = STOP_DELIVERY_UNKNOWN
    confirmation: str = STOP_CONFIRMATION_UNKNOWN
    detail: Dict[str, Any] = field(default_factory=dict)


STOP_STATUS_RETAIN_S = 60.0


# SlotSnapshot.position values; only units with `park.reports_parked` report anything but unknown.
POSITION_UNKNOWN = "unknown"
POSITION_PARKED = "parked"
POSITION_LOADED_TO_FEEDER = "loaded_to_feeder"
POSITION_UNLOADED = "unloaded"


@dataclass(frozen=True)
class DeviceIdentity:
    """Which physical unit this is. `key` is the stable correlation key; the rest is display."""
    key: str
    model: str = ""
    firmware: str = ""
    serial: str = ""


@dataclass(frozen=True)
class SpoolTag:
    """Identity evidence owned by a filament unit, before application translation."""
    tag_id: str = ""
    sku: str = ""
    material: str = ""
    color: str = ""
    detail: Dict[str, Any] = field(default_factory=dict)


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
    position: str = POSITION_UNKNOWN
    tag: Optional[SpoolTag] = None
    # The unit's own word for the slot's motion state ("assist_error", "motor_error", ...), when it
    # reports one. Evidence, and how a latched error is told apart (TIP-02 §3.2); None when unknown.
    motion_word: Optional[str] = None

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
    # A tuple from the ACE drivers and the identity overlay (REL-04 F1): their snapshots are shared
    # between readers, so a reader cannot change one. Other units may still build a list.
    slots: Sequence[SlotSnapshot]
    fault: Optional[str]
    device: Optional[DeviceIdentity] = None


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
    heat_while_parked: bool      # the target tolerates heating a head that is parked / not mounted
    nozzle: float
    #: Which of the four states above applies. Empty = derived from `toolhead_sensor` (qualified or
    #: none), for a Printer that has no unqualified or motion sensors to report.
    sensor_state: str = ""
    #: The configured object's name, so a refusal can say which sensor it is talking about.
    sensor_name: str = ""
    #: Capture: `[openace_head] capture_mm`, inlet switch to gear nip plus
    #: margin, whole millimetres; 0 = unset, and a sensor-guided load is refused naming the option.
    capture_mm: int = 0
    #: `[openace_head] capture_step_mm`: the largest COMMANDED relative displacement between the ACE
    #: and the extruder during capture, 1..10.
    capture_step_mm: int = 5
    #: PURGE-02: `[openace_head] sensor_to_nozzle_mm`, the measured length from the head sensor's
    #: trigger to first plastic; None = not measured (the purge macro's `load_mm` is pushed instead).
    sensor_to_nozzle_mm: Optional[int] = None
    #: Track 1 I6 hook (track 5 owns the contract): the target declares that its purge may legitimately
    #: clear the inlet, so a clear reading at the load's commit is an expected transition. Default and
    #: every shipped target: not declared, and a clear inlet after the purge refuses the verified commit.
    purge_clears_inlet: bool = False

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
