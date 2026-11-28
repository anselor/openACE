"""Virtual tool maps: the persistent default map and the per-print job map."""
from typing import Dict, List, Optional

from .topology import Destination, Topology, TopologyError


class MapError(Exception):
    """Raised for invalid map edits or invalid job-map payloads."""


class DefaultToolMap:
    def __init__(self, max_tools: int = 32) -> None:
        self.max_tools = max_tools
        self._map = {}  # type: Dict[int, Destination]

    def assign(self, tool: int, d: Destination, topology: Topology) -> None:
        self._check_tool(tool)
        try:
            topology.validate_destination(d)
            proposed = dict(self._map)
            proposed[tool] = d
            topology.rebuild_routes(proposed.values())
        except TopologyError as exc:
            raise MapError(str(exc))
        self._map = proposed

    def unassign(self, tool: int, topology: Topology) -> None:
        self._map.pop(tool, None)
        topology.rebuild_routes(self._map.values())

    def get(self, tool: int) -> Optional[Destination]:
        return self._map.get(tool)

    def assigned(self) -> Dict[int, Destination]:
        return dict(self._map)

    def tools_using(self, d: Destination) -> List[int]:
        return sorted(t for t, dest in self._map.items() if dest == d)

    def regenerate(self, topology: Topology, layout: str = "head_major") -> None:
        if layout not in ("head_major", "unit_major"):
            raise MapError("unknown layout %r" % layout)
        ace_dests = [d for d in topology.destinations() if not d.is_direct]
        direct = [d for d in topology.destinations() if d.is_direct]
        if layout == "head_major":
            head_order = list(topology.heads.keys())
            ace_dests.sort(key=lambda d: (head_order.index(d.head), d.unit, d.slot))
        else:
            unit_order = list(topology.units.keys())
            ace_dests.sort(key=lambda d: (unit_order.index(d.unit), d.slot))
        self._map = {}
        for tool, d in enumerate(ace_dests + direct):
            if tool >= self.max_tools:
                break
            self._map[tool] = d
        topology.rebuild_routes(self._map.values())

    def _check_tool(self, tool: int) -> None:
        if not 0 <= tool < self.max_tools:
            raise MapError("tool %d out of range 0..%d" % (tool, self.max_tools - 1))


class JobMap:
    """Frozen per-print mapping: sliced tool -> destination, with the default captured."""

    def __init__(self, resolved: Dict[int, Destination], captured_default: Dict[int, Destination]) -> None:
        self._resolved = dict(resolved)
        self._default = dict(captured_default)

    @classmethod
    def from_pairs(cls, pairs: List[List[int]], default: DefaultToolMap,
                   max_sliced: Optional[int] = None) -> "JobMap":
        limit = default.max_tools if max_sliced is None else max_sliced
        resolved = {}  # type: Dict[int, Destination]
        for pair in pairs:
            if not isinstance(pair, (list, tuple)) or len(pair) != 2:
                raise MapError("each pair must be [sliced, virtual]: %r" % (pair,))
            sliced, virtual = pair
            for v in (sliced, virtual):
                if not isinstance(v, int) or isinstance(v, bool):
                    raise MapError("pair value %r is not an integer" % (v,))
                if v < 0:
                    raise MapError("pair value %d is negative" % v)
            if sliced >= limit:
                raise MapError("sliced tool %d exceeds the advertised limit %d" % (sliced, limit))
            if sliced in resolved:
                raise MapError("duplicate sliced tool %d" % sliced)
            if virtual >= default.max_tools:
                raise MapError("virtual tool %d out of range" % virtual)
            d = default.get(virtual)
            if d is None:
                raise MapError("virtual tool %d is unassigned" % virtual)
            resolved[sliced] = d
        return cls(resolved, default.assigned())

    def resolve(self, tool: int) -> Optional[Destination]:
        if tool in self._resolved:
            return self._resolved[tool]
        return self._default.get(tool)

    def pairs(self) -> Dict[int, Destination]:
        return dict(self._resolved)

    def with_substitution(self, old: Destination, new: Destination) -> "JobMap":
        """The same print with every tool that used `old` now using `new` (endless spool: a slot ran
        out and another one holds the same filament). The original map is not altered."""
        resolved = {t: (new if d == old else d) for t, d in self._resolved.items()}
        for tool, d in self._default.items():
            if d == old and tool not in resolved:
                resolved[tool] = new
        return JobMap(resolved, self._default)

    def assigned(self) -> Dict[int, Destination]:
        """Every tool this map resolves: the captured default with the job's overrides on top."""
        out = dict(self._default)
        out.update(self._resolved)
        return out


def resolve(tool: int, job: Optional[JobMap], default: DefaultToolMap) -> Optional[Destination]:
    """Spec section 1 resolution rule: job map (with its captured default) else live default."""
    if job is not None:
        return job.resolve(tool)
    return default.get(tool)
