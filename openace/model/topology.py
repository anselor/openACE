"""Physical topology: heads, ACE units, slots, and the wiring between them."""
from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Optional, Tuple


class TopologyError(Exception):
    """Raised when an operation would violate a topology invariant."""


@dataclass(frozen=True, repr=False)
class Head:
    id: str
    extruder: str          # Klipper extruder name, e.g. "extruder1"
    feed: str              # "ace" | "direct"
    toolhead_sensor: Optional[str] = None
    physical_index: Optional[int] = None   # declared [openace_head] extruder_index; None = derived from the name

    def __post_init__(self):
        if self.feed not in ("ace", "direct"):
            raise TopologyError("head %s: feed must be 'ace' or 'direct'" % self.id)
        if self.physical_index is None and derived_extruder_index(self.extruder) is None:
            raise TopologyError("head %s: extruder %r does not follow the extruder/extruderN naming, so "
                                "declare extruder_index in its [openace_head] section" % (self.id, self.extruder))

    def __repr__(self):
        # The learned-clearance fingerprint hashes repr(topology.heads) (adaptive_flow), so the
        # historical dataclass format is kept byte-for-byte while `physical_index` is unset; a
        # declared index is real geometry and appears (and so legitimately changes the fingerprint).
        text = "Head(id=%r, extruder=%r, feed=%r, toolhead_sensor=%r" % (self.id, self.extruder, self.feed,
                                                                         self.toolhead_sensor)
        if self.physical_index is not None:
            text += ", physical_index=%r" % (self.physical_index,)
        return text + ")"

    @property
    def extruder_index(self) -> int:
        """The PHYSICAL extruder index the printer target names this head by (T=<n> on a ZR-Ultra, the
        heater primitive's index): declared explicitly, else the AFC naming convention
        ('extruder' -> 0, 'extruderN' -> N). Separation batch C (2026-09-21): a naming convention
        is not physical topology, so a printer whose extruders are named otherwise declares it."""
        if self.physical_index is not None:
            return int(self.physical_index)
        return derived_extruder_index(self.extruder)


def derived_extruder_index(extruder: str) -> Optional[int]:
    """'extruder' -> 0, 'extruderN' -> N, anything else -> None."""
    if extruder == "extruder":
        return 0
    if extruder.startswith("extruder") and extruder[len("extruder"):].isdigit():
        return int(extruder[len("extruder"):])
    return None


@dataclass(frozen=True)
class Unit:
    id: str
    generation: str        # "ace" | "ace2"
    binding: str           # "usb_serial:<sn>" or "usb_path:<port>"
    slots: int = 4         # current generations have 4; validation reads this, never a constant

    def __post_init__(self):
        if self.generation not in ("ace", "ace2"):
            raise TopologyError("unit %s: generation must be 'ace' or 'ace2'" % self.id)
        if self.slots < 1:
            raise TopologyError("unit %s: slots must be >= 1" % self.id)


@dataclass(frozen=True)
class Destination:
    head: str
    unit: Optional[str] = None
    slot: Optional[int] = None

    @property
    def is_direct(self) -> bool:
        return self.unit is None

    def __str__(self) -> str:
        if self.is_direct:
            return "%s(direct)" % self.head
        return "%s<-%s:%d" % (self.head, self.unit, self.slot)


@dataclass
class Topology:
    heads: Dict[str, Head]
    units: Dict[str, Unit]
    # wiring[(unit_id, slot)] = head_id
    wiring: Dict[Tuple[str, int], str] = field(default_factory=dict)

    def wire(self, head_id: str, unit_id: str, slots: Iterable[int]) -> None:
        head = self._head(head_id)
        unit = self._unit(unit_id)
        if head.feed != "ace":
            raise TopologyError("%s is a direct head and cannot be wired" % head_id)
        slots = list(slots)
        for s in slots:
            if not 0 <= s < unit.slots:
                raise TopologyError("slot %d out of range for unit %s" % (s, unit_id))
            owner = self.wiring.get((unit_id, s))
            if owner is not None and owner != head_id:
                raise TopologyError("slot %s:%d already feeds %s" % (unit_id, s, owner))
        # replace this head's slot set for this unit
        for key in [k for k, h in self.wiring.items() if h == head_id and k[0] == unit_id]:
            del self.wiring[key]
        for s in slots:
            self.wiring[(unit_id, s)] = head_id

    def unwire(self, head_id: str, unit_id: Optional[str] = None) -> None:
        self._head(head_id)
        for key in [k for k, h in self.wiring.items()
                    if h == head_id and (unit_id is None or k[0] == unit_id)]:
            del self.wiring[key]

    def destinations(self) -> List[Destination]:
        out = []  # type: List[Destination]
        for head in self.heads.values():
            if head.feed == "direct":
                out.append(Destination(head.id))
        for (unit_id, slot), head_id in sorted(self.wiring.items()):
            out.append(Destination(head_id, unit_id, slot))
        return out

    def has_destination(self, d: Destination) -> bool:
        return d in self.destinations()

    def head_for_slot(self, unit_id: str, slot: int) -> Optional[str]:
        return self.wiring.get((unit_id, slot))

    def head_for_extruder(self, extruder: Optional[str]) -> Optional[str]:
        """Which head drives this Klipper extruder, or None (M2).

        One implementation, because two callers need it -- the printer adapter, to know which head is
        active, and heater routing, to know which head a bare M104 means. They had a copy each, and two
        copies of the same lookup are free to drift into two answers to the same question.
        """
        for head in self.heads.values():
            if head.extruder == extruder:
                return head.id
        return None

    def _head(self, head_id: str) -> Head:
        try:
            return self.heads[head_id]
        except KeyError:
            raise TopologyError("unknown head %s" % head_id)

    def _unit(self, unit_id: str) -> Unit:
        try:
            return self.units[unit_id]
        except KeyError:
            raise TopologyError("unknown unit %s" % unit_id)
