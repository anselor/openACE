"""Physical heads/units and the routes declared by the persistent tool table."""
from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Optional, Tuple


class TopologyError(Exception):
    """Raised when an operation would violate a topology invariant."""


@dataclass(frozen=True, repr=False)
class Head:
    id: str
    extruder: str          # Klipper extruder name, e.g. "extruder1"
    toolhead_sensor: Optional[str] = None
    physical_index: Optional[int] = None   # declared [openace_head] extruder_index; None = derived from the name

    def __post_init__(self):
        if self.physical_index is None and derived_extruder_index(self.extruder) is None:
            raise TopologyError("head %s: extruder %r does not follow the extruder/extruderN naming, so "
                                "declare extruder_index in its [openace_head] section" % (self.id, self.extruder))

    def __repr__(self):
        # The learned-clearance fingerprint hashes repr(topology.heads) (adaptive_flow), so the
        # historical dataclass format is kept byte-for-byte while `physical_index` is unset; a
        # declared index is real geometry and appears (and so legitimately changes the fingerprint).
        # 2026-09-24: `feed` left this repr when it stopped being a property of the head at all (see
        # Topology.feed). That is a ONE-TIME change to every learned clearance, which is the honest
        # outcome: the fingerprint is meant to describe the route, and the route description changed.
        text = "Head(id=%r, extruder=%r, toolhead_sensor=%r" % (self.id, self.extruder,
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


# Slots a unit has when its registration does not say: every current generation has 4.
DEFAULT_UNIT_SLOTS = 4


@dataclass(frozen=True)
class Unit:
    id: str
    generation: str        # "ace" | "ace2"
    binding: str           # "usb_serial:<sn>" or "usb_path:<port>"
    slots: int = DEFAULT_UNIT_SLOTS   # validation reads this, never a constant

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
    wiring: Dict[Tuple[str, int], str] = field(default_factory=dict, init=False)
    _destinations: frozenset = field(default_factory=frozenset, init=False, repr=False)

    def feed(self, head_id: str) -> str:
        """How a head is fed, DERIVED from the wiring rather than declared.

        Operator, 2026-09-24: "either the head has at least 1 slot assigned and is ACE fed or it's
        external. There's no unassigned ACE as a concept. It makes no sense."

        He was right, and the old model let the two disagree. A head declared ace-fed with nothing wired
        to it produced NO destination at all -- it could not be selected or loaded, and nothing said why.
        Deriving it removes the third state: wiring a slot is what makes a head ACE-fed, and unwiring its
        last slot makes it external again, both at runtime with no restart.
        """
        self._head(head_id)
        return "unit" if any(h == head_id for h in self.wiring.values()) else "direct"

    def validate_destination(self, d: Destination) -> None:
        """Validate one tool destination without consulting an existing route table."""
        self._head(d.head)
        if d.is_direct:
            if d.slot is not None:
                raise TopologyError("direct destination %s has a slot without a unit" % d.head)
            return
        if d.slot is None or isinstance(d.slot, bool) or not isinstance(d.slot, int):
            raise TopologyError("destination for head %s on unit %s needs an integer slot"
                                % (d.head, d.unit))
        unit = self._unit(d.unit)
        if not 0 <= d.slot < unit.slots:
            raise TopologyError("slot %d out of range for unit %s" % (d.slot, d.unit))

    def rebuild_routes(self, destinations: Iterable[Destination]) -> None:
        """Atomically derive the route index from the complete persistent tool table.

        Several tools may alias one destination and several slots may merge into one head.  A
        physical source may not fork to different heads.
        """
        routes = frozenset(destinations)
        derived = {}  # type: Dict[Tuple[str, int], str]
        for d in routes:
            self.validate_destination(d)
            if d.is_direct:
                continue
            key = (d.unit, d.slot)
            owner = derived.get(key)
            if owner is not None and owner != d.head:
                raise TopologyError("slot %s:%d cannot feed both %s and %s"
                                    % (d.unit, d.slot, owner, d.head))
            derived[key] = d.head
        self.wiring = derived
        self._destinations = routes

    def destinations(self) -> List[Destination]:
        return sorted(self._destinations,
                      key=lambda d: (d.head, d.unit is None, d.unit or "", -1 if d.slot is None else d.slot))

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
