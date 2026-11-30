"""Per-head loaded state. Never derived from maps; carries the evidence it rests on."""
import enum
from dataclasses import dataclass
from typing import Callable, Dict, Iterable, Optional

from ..domain.identity import FilamentIdentity
from .topology import Destination


class Evidence(enum.Enum):
    NONE = "none"
    PERSISTED = "persisted"          # remembered across restart; historical, not verified
    ACE_ONLY = "ace_only"            # unit reports the slot is fed out
    TOOLHEAD_SENSOR = "toolhead"     # toolhead sensor observed filament after a bounded feed
    BOTH = "both"
    LENGTH_ONLY = "length_only"      # sensorless head: calibrated length strategy completed
    USER_CONFIRMED = "user_confirmed" # sensorless head confirmed by the user in this session
    # Track 1 I6/I7: an `unknown` that keeps the source it came from as history, because fresh head
    # evidence failed that source's continuity -- the inlet read clear or unreadable at the commit of a
    # load, or a verified load's inlet reads clear/unreadable at recovery. Never verified, and never
    # upgraded by a presence that returns later (N1): only the operator settles it.
    CONTINUITY_UNESTABLISHED = "continuity_unestablished"
    # A filament change is under way (or was cut short) and `destination` names the ONLY source whose
    # filament can be in the head: the outgoing one until its unload completes, the incoming one after.
    # Which spool is therefore known; whether it is in the head is the head sensor's to say, so the
    # next selection or OPENACE_RECOVER settles this record from the sensor alone, with no question
    # for the operator (2026-11-26: a failed swap must not erase what the head holds).
    IN_TRANSIT = "in_transit"
    # The same statement for the filament LEAVING a head: it was in the head when the change began, so
    # a clear sensor afterwards does not say the tube is empty.
    IN_TRANSIT_OUT = "in_transit_out"
    # An in-transit strand that nothing can move any more (its slot reads empty, its unit is gone or
    # rewired), and the person has been told to pull it back by hand. The next load or unload with the
    # head sensor still clear takes that as done (owner 2026-11-29: no recovery ceremony).
    STRANDED_WARNED = "stranded_warned"


def route_key(head, unit, slot):
    """The one spelling of a slot's route to its head: `h3<-ace1:0`."""
    return "%s<-%s:%d" % (head, unit, int(slot))


def destination_key(d: Destination) -> str:
    return route_key(d.head, d.unit, d.slot)


VERIFIED = (Evidence.ACE_ONLY, Evidence.TOOLHEAD_SENSOR, Evidence.BOTH, Evidence.LENGTH_ONLY, Evidence.USER_CONFIRMED)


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

    @classmethod
    def in_transit(cls, destination: Destination, identity: Optional[FilamentIdentity],
                   outgoing: bool = False) -> "HeadLoad":
        return cls("unknown", destination, identity, Evidence.IN_TRANSIT_OUT if outgoing else Evidence.IN_TRANSIT)

    @property
    def moving(self) -> bool:
        """A change was recorded as moving this source and has not been recorded as finished."""
        return self.evidence in (Evidence.IN_TRANSIT, Evidence.IN_TRANSIT_OUT, Evidence.STRANDED_WARNED)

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
        # Heads whose `unknown` is a deliberate statement -- a change was cut short, or the operator said
        # FORGET -- as opposed to a head nobody has recorded yet. Only these unknowns are saved, so after
        # a restart a head with no saved entry is known to be merely unrecorded (Codex review 2026-09-24:
        # settling from the sensor must never erase deliberate uncertainty).
        self._held = set()
        # The last record worth keeping on disk, per head. A plain unknown (a disconnect, a shutdown) is
        # about the SESSION, so an unrelated write keeps saving this instead (Codex review 2026-09-24).
        self._durable = {}  # type: Dict[str, HeadLoad]
        # RB-25: where openACE left a slot's filament out of rest, per route (`route_key`):
        # {"head", "unit", "slot", "out_mm" (None = unknown), "exact"}. No entry = at rest.
        self._parked = {}  # type: Dict[str, dict]

    # ----- parked filament (RB-25) -----
    def parked(self, d: Destination) -> Optional[dict]:
        entry = self._parked.get(destination_key(d))
        return dict(entry) if entry is not None else None

    def parked_records(self) -> Dict[str, dict]:
        return {k: dict(v) for k, v in self._parked.items()}

    def restore_parked(self, records: Dict[str, dict]) -> None:
        """Loaded from disk: no persistence call."""
        self._parked = {k: dict(v) for k, v in (records or {}).items()}

    def set_parked(self, d: Destination, out_mm: Optional[float], exact: bool = False,
                   low_mm: Optional[float] = None, approx: bool = False, clean: bool = False,
                   back_mm: Optional[float] = None, from_mm: Optional[float] = None, clear: bool = False,
                   cmd_mm: Optional[float] = None):
        """Persisted at once (before the next motion). Returns the owner's answer, as `mark_unknown`:
        True saved, False refused, None when nothing could save it. See persistence.validated_parked."""
        if out_mm is not None:
            out_mm = max(0.0, float(out_mm))
        exact = bool(exact and out_mm is not None)
        entry = {"head": d.head, "unit": d.unit, "slot": int(d.slot), "out_mm": out_mm, "exact": exact}
        if out_mm is not None and low_mm is not None and (not exact or (approx and out_mm)):
            entry["low_mm"] = min(out_mm, max(0.0, float(low_mm)))
        if exact and approx and out_mm:
            entry["approx"] = True
        if exact and clean and out_mm == 0.0:
            entry["clean"] = True
        if out_mm is None and clear:
            entry["clear"] = True
        elif out_mm is None and back_mm is not None:
            entry["back_mm"] = max(0.0, float(back_mm))
        if exact and out_mm == 0.0 and back_mm is not None and from_mm is not None:
            entry["back_mm"], entry["from_mm"] = max(0.0, float(back_mm)), max(0.0, float(from_mm))
            if cmd_mm is not None:
                entry["cmd_mm"] = max(0.0, float(cmd_mm))
        key = destination_key(d)
        if self._parked.get(key) == entry:
            return None
        self._parked[key] = entry
        return self._notify_parked(d.head)

    def clear_parked(self, d: Destination):
        if self._parked.pop(destination_key(d), None) is None:
            return None
        return self._notify_parked(d.head)

    def _notify_parked(self, head):
        if self.on_change is None or head not in self._loads:
            return None
        return self.on_change(head, self._loads[head], True)

    def get(self, head: str) -> HeadLoad:
        return self._loads[head]

    def set(self, head: str, load: HeadLoad) -> None:
        if head not in self._loads:
            raise KeyError("unknown head %s" % head)
        self._replace(head, load)

    def hold_unknown(self, head: str) -> None:
        """Mark the head's current unknown as deliberate, so it is saved and survives a restart."""
        if self._loads[head].state == "unknown":
            self._held.add(head)
            self._durable.pop(head, None)

    def is_held_unknown(self, head: str) -> bool:
        return head in self._held and self._loads[head].state == "unknown"

    def persistable(self) -> Dict[str, HeadLoad]:
        """What belongs on disk: each head's current record, except that an unknown nobody declared is
        a loss of visibility, not a fact -- the last durable record stands in for it, and a head that
        never had one is left out, which is how a restart knows it was never recorded."""
        out = {}
        for h, l in self._loads.items():
            if l.state != "unknown" or h in self._held:
                out[h] = l
            elif h in self._durable:
                out[h] = self._durable[h]
        return out

    def mark_unknown(self, head: str, interrupted: bool = False):
        """`interrupted=True` says a filament CHANGE was cut short (or is about to start): the
        filament may move, so the owner persists the unknown; a plain
        unknown is a session-level loss of visibility (disconnect, shutdown) and the disk keeps the
        last verified fact. Returns the owner's answer: False when the persist was attempted and
        failed, so a caller about to move filament can refuse."""
        current = self._loads.get(head)
        if current is not None and current.moving:
            # The change already recorded which source is in play; an abort or a lost link does not
            # make that less true. The record stays for the sensor to settle.
            return None
        return self._replace(head, HeadLoad.unknown(), interrupted=interrupted)

    def mark_in_transit(self, head: str, destination: Destination, identity: Optional[FilamentIdentity],
                        outgoing: bool = False):
        """Persisted before filament moves. Returns the owner's answer, as `mark_unknown` does."""
        return self._replace(head, HeadLoad.in_transit(destination, identity, outgoing), interrupted=True)

    def mark_stranded_warned(self, head: str):
        """The person was told to pull this head's in-transit strand back by hand: saved with it."""
        load = self._loads[head]
        if not load.moving or load.evidence == Evidence.STRANDED_WARNED:
            return None
        return self._replace(head, HeadLoad("unknown", load.destination, load.identity,
                                            Evidence.STRANDED_WARNED), interrupted=True)

    def mark_continuity_unestablished(self, head: str, destination: Optional[Destination],
                                      identity: Optional[FilamentIdentity]):
        """`continuity_unestablished(source)`: the head is unknown, held on purpose (saved, never settled
        from the sensor), with `destination` kept as the historical source. Returns the owner's answer,
        as `mark_unknown` does."""
        load = HeadLoad("unknown", destination, identity, Evidence.CONTINUITY_UNESTABLISHED)
        return self._replace(head, load, interrupted=True)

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
        if load.state != "unknown":
            self._held.discard(head)
            self._durable[head] = load
        elif interrupted:
            self._held.add(head)
            self._durable.pop(head, None)
        if (changed or interrupted) and self.on_change is not None:
            return self.on_change(head, load, interrupted)
        return None

    def demote_to_persisted(self) -> None:
        for head, load in self._loads.items():
            if load.state == "loaded":
                self._loads[head] = HeadLoad("loaded", load.destination, load.identity, Evidence.PERSISTED)
            elif load.state == "empty" and load.evidence in VERIFIED:
                self._loads[head] = HeadLoad("empty", None, None, Evidence.PERSISTED)
            else:
                continue
            self._durable[head] = self._loads[head]   # what a later write saves must match the demotion

    def all(self) -> Dict[str, HeadLoad]:
        return dict(self._loads)
