"""Per-head loaded state. Never derived from maps; carries the evidence it rests on."""
import enum
import math
from dataclasses import dataclass
from typing import Callable, Dict, Iterable, Optional

from ..domain.identity import FilamentIdentity
from ..domain.purge_rule import is_clear, normalise_colour, status_colour
from .topology import Destination


class Evidence(enum.Enum):
    NONE = "none"
    PERSISTED = "persisted"          # remembered across restart; historical, not verified
    ACE_ONLY = "ace_only"            # unit reports the slot is fed out
    TOOLHEAD_SENSOR = "toolhead"     # toolhead sensor observed filament after a bounded feed
    BOTH = "both"
    # A filament change is under way (or was cut short) and `destination` names the ONLY source whose
    # filament can be in the head: the outgoing one until its unload completes, the incoming one after.
    # Which spool is therefore known; whether it is in the head is the head sensor's to say, so the
    # next selection or OPENACE_RECOVER settles this record from the sensor alone, with no question
    # for the operator (2026-11-26: a failed swap must not erase what the head holds).
    IN_TRANSIT = "in_transit"
    # The same statement for the filament LEAVING a head: it was in the head when the change began, so
    # a clear sensor afterwards does not say the tube is empty.
    IN_TRANSIT_OUT = "in_transit_out"


def route_key(head, unit, slot):
    """The one spelling of a slot's route to its head: `h3<-ace1:0`."""
    return "%s<-%s:%d" % (head, unit, int(slot))


def destination_key(d: Destination) -> str:
    return route_key(d.head, d.unit, d.slot)


VERIFIED = (Evidence.ACE_ONLY, Evidence.TOOLHEAD_SENSOR, Evidence.BOTH)


def last_through_record(identity: Optional[FilamentIdentity]) -> dict:
    """PURGE-02 §D: what a load leaves in the nozzle, from its identity (colour normalised once)."""
    identity = identity or FilamentIdentity()
    temp = identity.nozzle_temp
    return {"material": identity.material or None, "color": normalise_colour(identity.color),
            "additional_colors": [], "appearance": None,
            "nozzle_temp": temp if isinstance(temp, (int, float)) and not isinstance(temp, bool) and temp > 0
            else None}


def last_through_status(record: Optional[dict]) -> dict:
    """`openace_ui.heads[].last_through`: JSON only; all null and `known: false` when unknown. COLOR-01:
    `color` is "#RRGGBB" and `transparent` says clear (false when the colour alone is unknown)."""
    if record is None:
        return {"material": None, "color": None, "transparent": None, "additional_colors": None,
                "appearance": None, "nozzle_temp": None, "known": False}
    return {"material": record.get("material"), "color": status_colour(record.get("color")),
            "transparent": is_clear(record.get("color")),
            "additional_colors": [status_colour(c) for c in record.get("additional_colors") or []],
            "appearance": record.get("appearance"), "nozzle_temp": record.get("nozzle_temp"), "known": True}


def _mm(value):
    """A load record's optional distance: a finite number >= 0, else None (never an error)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
        return None
    return float(value)


#: Why an in-transit record exists when it is not an interrupted change (see HeadLoad.cause).
LOAD_CAUSES = ("failed_load",)


@dataclass(frozen=True)
class HeadLoad:
    state: str                       # "unknown" | "empty" | "loaded"
    destination: Optional[Destination]
    identity: Optional[FilamentIdentity]
    evidence: Evidence
    # An in-transit record only: why it is in transit when that was not an interrupted change.
    # "failed_load": a load that used all its attempts without reaching the head's sensor (rb26-review).
    cause: Optional[str] = None
    # RB-25C (docs/design/2026-12-07-rb25-unknown-routes-converge.md). In transit: `fed_mm`, a lower bound
    # of how far this load moved the filament forward from where it started (never behind its start).
    # Loaded: `run_mm`, the load's measured forward run from its start to the head's sensor, and
    # `start_back_mm`, the ACE's reverse count from this head's sensor to that start when openACE's own
    # retract put it there. Both bound any later retract (a slot never goes behind where its load started).
    fed_mm: Optional[float] = None
    run_mm: Optional[float] = None
    start_back_mm: Optional[float] = None

    @classmethod
    def unknown(cls) -> "HeadLoad":
        return cls("unknown", None, None, Evidence.NONE)

    @classmethod
    def empty(cls, evidence: Evidence) -> "HeadLoad":
        return cls("empty", None, None, evidence)

    @classmethod
    def loaded(cls, destination: Destination, identity: FilamentIdentity, evidence: Evidence,
               run_mm: Optional[float] = None, start_back_mm: Optional[float] = None) -> "HeadLoad":
        return cls("loaded", destination, identity, evidence, None, None, _mm(run_mm), _mm(start_back_mm))

    @classmethod
    def in_transit(cls, destination: Destination, identity: Optional[FilamentIdentity],
                   outgoing: bool = False, cause: Optional[str] = None,
                   fed_mm: Optional[float] = None) -> "HeadLoad":
        return cls("unknown", destination, identity, Evidence.IN_TRANSIT_OUT if outgoing else Evidence.IN_TRANSIT,
                   cause if cause in LOAD_CAUSES else None, _mm(fed_mm))

    @property
    def moving(self) -> bool:
        """A change was recorded as moving this source and has not been recorded as finished."""
        return self.evidence in (Evidence.IN_TRANSIT, Evidence.IN_TRANSIT_OUT)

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
        # RB-28 P3: per head, the slot whose strand no slot grips any more and that may still be in this
        # head's tube ({"unit", "slot"}). While it stands, every incoming load on the head is probed
        # first; only filament reaching the head's sensor clears it.
        self._strands = {}  # type: Dict[str, dict]
        # PURGE-02: per head, the filament last through its nozzle (`last_through_record`), kept through
        # unload because its residue is still there; absent = unknown.
        self._last_through = {}  # type: Dict[str, dict]

    # ----- the filament last through the nozzle (PURGE-02) -----
    def last_through(self, head: str) -> Optional[dict]:
        record = self._last_through.get(head)
        return dict(record) if record is not None else None

    def last_through_records(self) -> Dict[str, dict]:
        return {h: dict(v) for h, v in self._last_through.items()}

    def restore_last_through(self, records: Dict[str, dict]) -> None:
        """Loaded from disk: no persistence call."""
        self._last_through = {h: dict(v) for h, v in (records or {}).items() if h in self._loads}

    def commit_load(self, head: str, load: HeadLoad):
        """A verified load commit: the record and its `last_through` are saved in one write. A failed
        save leaves `last_through` unknown, never stale. Returns the owner's answer."""
        self._last_through[head] = last_through_record(load.identity)
        result = self._replace(head, load, interrupted=True)
        if result is False:
            self._last_through.pop(head, None)
        return result

    def forget_last_through(self, head: str):
        """Filament openACE did not load is in the head: what went through before is unknown. Saved at
        once, by itself: a load record set right after may be unchanged and save nothing. Returns the
        owner's answer (None when there was nothing to forget)."""
        if self._last_through.pop(head, None) is None:
            return None
        return self._notify_parked(head)

    # ----- parked filament (RB-25) -----
    def parked(self, d: Destination) -> Optional[dict]:
        entry = self._parked.get(destination_key(d))
        return dict(entry) if entry is not None else None

    def parked_records(self) -> Dict[str, dict]:
        return {k: dict(v) for k, v in self._parked.items()}

    # ----- loose strands (RB-28 P3) -----
    def strand(self, head: str) -> Optional[Destination]:
        entry = self._strands.get(head)
        return Destination(head, entry["unit"], int(entry["slot"])) if entry else None

    def strand_records(self) -> Dict[str, dict]:
        return {h: dict(v) for h, v in self._strands.items()}

    def restore_strands(self, records: Dict[str, dict]) -> None:
        """Loaded from disk: no persistence call."""
        self._strands = {h: dict(v) for h, v in (records or {}).items() if h in self._loads}

    def set_strand(self, d: Destination):
        """Persisted at once, as a parked record is. Returns the owner's answer."""
        entry = {"unit": d.unit, "slot": int(d.slot)}
        if self._strands.get(d.head) == entry:
            return None
        self._strands[d.head] = entry
        return self._notify_parked(d.head)

    def clear_strand(self, head: str):
        if self._strands.pop(head, None) is None:
            return None
        return self._notify_parked(head)

    def restore_parked(self, records: Dict[str, dict]) -> None:
        """Loaded from disk: no persistence call."""
        self._parked = {k: dict(v) for k, v in (records or {}).items()}

    def set_parked(self, d: Destination, out_mm: Optional[float], exact: bool = False,
                   low_mm: Optional[float] = None, approx: bool = False, clean: bool = False,
                   back_mm: Optional[float] = None, from_mm: Optional[float] = None, clear: bool = False,
                   cmd_mm: Optional[float] = None, p1_net_back: Optional[float] = None,
                   from_hi_mm: Optional[float] = None, unproven: bool = False,
                   back_hi_mm: Optional[float] = None, pulled_home: bool = False):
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
            if back_mm is not None:
                # RB-25C: behind the hub, and how far it came back from the head's sensor (ACE count).
                entry["back_mm"] = max(0.0, float(back_mm))
            if unproven:
                # RB-25C: parked by its learned clearance with nothing passing after it (an Unload): behind
                # the hub only as far as the count says, until another slot passes the merge.
                entry["unproven"] = True
        elif out_mm is None and back_mm is not None:
            entry["back_mm"] = max(0.0, float(back_mm))
        if exact and out_mm == 0.0 and back_mm is not None and from_mm is not None:
            entry["back_mm"], entry["from_mm"] = max(0.0, float(back_mm)), max(0.0, float(from_mm))
            if cmd_mm is not None:
                entry["cmd_mm"] = max(0.0, float(cmd_mm))
            if from_hi_mm is not None and float(from_hi_mm) > entry["from_mm"]:
                entry["from_hi_mm"] = float(from_hi_mm)
            if pulled_home:
                # RB-36: withdrawn home from the head's sensor (or a failed load's pull-back home)
                entry["pulled_home"] = True
        if p1_net_back:
            # RB-28 P1: kept only by identification's own writes; any other move rewrites the record.
            entry["p1_net_back"] = max(0.0, float(p1_net_back))
        if "back_mm" in entry and back_hi_mm is not None and float(back_hi_mm) >= entry["back_mm"]:
            # (RB-33: an equal larger count is kept, so "both counts known and equal" is told from "unknown")
            # RB-34: the larger ACE count of the same withdrawal (near-rest and eject uses only)
            entry["back_hi_mm"] = float(back_hi_mm)
        # RB-34 (N3): written under the smaller/larger counting rule (see persistence.counts_rule_record)
        entry["counts"] = 2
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
        """Mark the head's current unknown as deliberate, so it is saved and survives a restart. Only a
        record that names its source (RB-28 Invariant S): a sourceless unknown is filament openACE did not
        put there, and nothing about it is worth pinning across a restart."""
        load = self._loads[head]
        if load.state == "unknown" and load.destination is not None:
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

    def mark_uncertain(self, head: str, destination: Destination, moved: bool,
                       identity: Optional[FilamentIdentity] = None):
        """openACE is no longer sure of `head`, but it knows the source in play (RB-28 Invariant S): the
        record keeps `destination` and its identity, and is saved before the next motion. `moved`: that
        filament may have moved (IN_TRANSIT, settled by the sensor at the next press); otherwise the
        record stays as history (PERSISTED, corroborated at the next press). Returns the owner's answer,
        as `mark_unknown` does."""
        if destination is None:
            raise ValueError("mark_uncertain needs the source openACE knew (Invariant S)")
        current = self._loads[head]
        if identity is None and current.destination == destination:
            identity = current.identity
        if moved:
            return self._replace(head, HeadLoad.in_transit(destination, identity), interrupted=True)
        return self._replace(head, HeadLoad("loaded", destination, identity, Evidence.PERSISTED), interrupted=True)

    def mark_in_transit(self, head: str, destination: Destination, identity: Optional[FilamentIdentity],
                        outgoing: bool = False, cause: Optional[str] = None, fed_mm: Optional[float] = None):
        """Persisted before filament moves. Returns the owner's answer, as `mark_unknown` does. With no
        `cause`, a still-in-transit record of the same slot keeps its own (rb26-review: the next press
        re-marks the head before its reseat); a loaded or empty record in between has ended it."""
        current = self._loads.get(head)
        same = current is not None and current.moving and current.destination == destination
        if cause is None and same:
            cause = getattr(current, "cause", None)
        if fed_mm is None and same:
            # RB-25C: a re-mark (an Unload marks the stranded slot outgoing) keeps how far its load fed.
            fed_mm = getattr(current, "fed_mm", None)
        return self._replace(head, HeadLoad.in_transit(destination, identity, outgoing, cause, fed_mm),
                             interrupted=True)

    def set_fed(self, head: str, destination: Destination, fed_mm: Optional[float]):
        """RB-25C: how far the in-transit load of `destination` has moved its filament forward from where
        it started (a lower bound). Only on that slot's own in-transit (incoming) record."""
        current = self._loads.get(head)
        if current is None or not current.moving or current.destination != destination:
            return None
        return self._replace(head, HeadLoad.in_transit(destination, current.identity,
                                                      current.evidence == Evidence.IN_TRANSIT_OUT, current.cause,
                                                      fed_mm), interrupted=True)

    def demote_unit_to_persisted(self, unit_id: str) -> None:
        """A unit's link is gone but nothing moved: its heads keep their destinations as historical
        records (the same evidence a restart leaves), so recovery can corroborate them by the head
        sensor once the unit is back (operator, 2026-09-20: a disconnect mid-print must not turn
        into a refusal)."""
        for head, load in list(self._loads.items()):
            if load.destination is not None and load.destination.unit == unit_id and load.state == "loaded":
                self._replace(head, HeadLoad("loaded", load.destination, load.identity, Evidence.PERSISTED,
                                             None, None, load.run_mm, load.start_back_mm))

    def _replace(self, head: str, load: HeadLoad, interrupted: bool = False):
        changed = self._loads.get(head) != load
        self._loads[head] = load
        if load.state != "unknown":
            self._held.discard(head)
            self._durable[head] = load
        elif interrupted and load.destination is not None:
            # Only an unknown that names its source is held (RB-28 Invariant S); a sourceless one is
            # filament openACE did not put there, and the disk keeps the last durable fact.
            self._held.add(head)
            self._durable.pop(head, None)
        elif interrupted:
            self._held.discard(head)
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
