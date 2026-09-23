"""Per-head loaded state. Never derived from maps; carries the evidence it rests on."""
import enum
from dataclasses import dataclass
from typing import Callable, Dict, Iterable, Optional

from .topology import Destination


class Evidence(enum.Enum):
    NONE = "none"
    PERSISTED = "persisted"          # remembered across restart; historical, not verified
    ACE_ONLY = "ace_only"            # unit reports the slot is fed out
    TOOLHEAD_SENSOR = "toolhead"     # toolhead sensor observed filament after a bounded feed
    BOTH = "both"
    LENGTH_ONLY = "length_only"      # sensorless head: calibrated length strategy completed
    USER_CONFIRMED = "user_confirmed" # sensorless head confirmed by the user in this session


VERIFIED = (Evidence.ACE_ONLY, Evidence.TOOLHEAD_SENSOR, Evidence.BOTH, Evidence.LENGTH_ONLY, Evidence.USER_CONFIRMED)


@dataclass(frozen=True)
class FilamentIdentity:
    material: str = ""
    color: str = ""                  # "#RRGGBB"
    nozzle_temp: int = 0
    bed_temp: int = 0
    name: str = ""
    spool_id: Optional[int] = None
    weight: Optional[int] = None
    source: str = "user"             # "user" | "rfid"

    def __post_init__(self) -> None:
        if self.source not in ("user", "rfid"):
            raise ValueError("FilamentIdentity.source must be 'user' or 'rfid'")


@dataclass(frozen=True)
class HeadLoad:
    state: str                       # "unknown" | "empty" | "loaded"
    destination: Optional[Destination]
    identity: Optional[FilamentIdentity]
    evidence: Evidence

    @classmethod
    def unknown(cls) -> "HeadLoad":
        return cls("unknown", None, None, Evidence.NONE)

    @classmethod
    def empty(cls, evidence: Evidence) -> "HeadLoad":
        return cls("empty", None, None, evidence)

    @classmethod
    def loaded(cls, destination: Destination, identity: FilamentIdentity, evidence: Evidence) -> "HeadLoad":
        return cls("loaded", destination, identity, evidence)

    @property
    def verified(self) -> bool:
        return self.state == "loaded" and self.evidence in VERIFIED

    @property
    def verified_empty(self) -> bool:
        return self.state == "empty" and self.evidence in VERIFIED


class LoadedRegistry:
    """What each head holds. `on_change(head, load)` (set by the binding) fires after every record
    change so the owner can persist it: live 2026-09-20, a swap that reused a saved hub clearance never
    reached the disk, and the restart recovered the previous filament as loaded while a different one
    sat in the head."""

    def __init__(self, head_ids: Iterable[str]) -> None:
        self._loads = {h: HeadLoad.unknown() for h in head_ids}  # type: Dict[str, HeadLoad]
        self.on_change = None  # type: Optional[Callable[..., None]]

    def get(self, head: str) -> HeadLoad:
        return self._loads[head]

    def set(self, head: str, load: HeadLoad) -> None:
        if head not in self._loads:
            raise KeyError("unknown head %s" % head)
        self._replace(head, load)

    def mark_unknown(self, head: str, interrupted: bool = False):
        """`interrupted=True` says a filament CHANGE was cut short (or is about to start): the
        filament may move, so the owner persists the unknown; a plain
        unknown is a session-level loss of visibility (disconnect, shutdown) and the disk keeps the
        last verified fact. Returns the owner's answer: False when the persist was attempted and
        failed, so a caller about to move filament can refuse."""
        return self._replace(head, HeadLoad.unknown(), interrupted=interrupted)

    def mark_unit_unknown(self, unit_id: str) -> None:
        for head, load in list(self._loads.items()):
            if load.destination is not None and load.destination.unit == unit_id:
                self._replace(head, HeadLoad.unknown())

    def demote_unit_to_persisted(self, unit_id: str) -> None:
        """A unit's link is gone but nothing moved: its heads keep their destinations as historical
        records (the same evidence a restart leaves), so recovery can corroborate them by the head
        sensor once the unit is back (operator, 2026-09-20: a disconnect mid-print must not turn
        into a refusal)."""
        for head, load in list(self._loads.items()):
            if load.destination is not None and load.destination.unit == unit_id and load.state == "loaded":
                self._replace(head, HeadLoad("loaded", load.destination, load.identity, Evidence.PERSISTED))

    def _replace(self, head: str, load: HeadLoad, interrupted: bool = False):
        changed = self._loads.get(head) != load
        self._loads[head] = load
        if (changed or interrupted) and self.on_change is not None:
            return self.on_change(head, load, interrupted)
        return None

    def demote_to_persisted(self) -> None:
        for head, load in self._loads.items():
            if load.state == "loaded":
                self._loads[head] = HeadLoad("loaded", load.destination, load.identity, Evidence.PERSISTED)
            elif load.state == "empty" and load.evidence in VERIFIED:
                self._loads[head] = HeadLoad("empty", None, None, Evidence.PERSISTED)

    def all(self) -> Dict[str, HeadLoad]:
        return dict(self._loads)
