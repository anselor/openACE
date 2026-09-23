# openACE Phase 1 (Core Without Hardware) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build and fully test the Klipper-free core of openACE: the topology/mapping model, the ACE and ACE 2 protocol layer with an emulator, and the operation coordinator against fake hardware.

**Architecture:** Pure-Python packages under `openace/` with no Klipper imports. `openace.model` holds data and invariants, `openace.protocol` holds framing and command encoding ported from upstream ACE projects, `openace.interfaces` defines the FilamentUnit and Printer contracts, and `openace.coordinator` sequences bounded, event-driven operations through those contracts. Everything runs under pytest with fakes and a controllable clock.

**Tech Stack:** Python 3.8+ syntax (vendor Klipper installs may be old), standard library only at runtime for phase 1, pytest for tests. No pyserial use in phase 1 (transport is phase 3).

**Spec:** `docs/superpowers/specs/2026-09-12-openace-design.md` (sections 1, 2, 6, 7). Roadmap across phases: `docs/superpowers/plans/2026-09-15-openace-roadmap.md` (Codex).

## Global Constraints

- No `import klippy`, `import serial`, or any Klipper module anywhere under `openace/` in this phase.
- Python 3.8 compatible syntax: no `match`, no `X | Y` type unions, no `list[int]` generics at runtime (use `typing`).
- Reused code from multiACE / DuckACE / ACEResearch keeps its GPL-3.0 notice and an attribution comment naming the upstream file; openACE is GPL-3.0 (user decision 2026-09-09).
- Default virtual tool count 32; heads and slots per unit are not limited to 4 heads, but an ACE unit always has exactly 4 slots.
- Temperature tolerance default 10 °C; material and nozzle diameter exact match.
- `lane_data` projection fields exactly: `lane` (string), `extruder_index` (int), `material`, `color` (`#RRGGBB`), `bed_temp`, `nozzle_temp`, `spool_id`, `weight`.
- Every feed/retract carries a length and time bound; command acknowledgement is never evidence of filament arrival.
- Commit after every task with the message shown; do not squash.

---

## File Structure

```
openACE/
  pyproject.toml                       # package metadata, pytest config
  openace/__init__.py
  openace/model/__init__.py
  openace/model/topology.py            # Head, Unit, Slot, Destination, Topology (wiring + invariants)
  openace/model/maps.py                # DefaultToolMap, JobMap, resolve()
  openace/model/loaded.py              # LoadedState, Evidence
  openace/model/expectations.py        # ToolExpectation, validate()
  openace/model/persistence.py         # to_state()/from_state(), SCHEMA_VERSION, migrations
  openace/model/lane_data.py           # project_lane_data()
  openace/protocol/__init__.py
  openace/protocol/v1.py               # ACE (original) framing + JSON methods   [port]
  openace/protocol/v2.py               # ACE 2 framing + protobuf-ish payloads  [port]
  openace/protocol/common.py           # Request, Response, SlotStatus normalization
  openace/interfaces/__init__.py
  openace/interfaces/types.py          # Capabilities, snapshots, events, Reservation
  openace/interfaces/filament_unit.py  # FilamentUnit Protocol
  openace/interfaces/printer.py        # Printer Protocol
  openace/coordinator/__init__.py
  openace/coordinator/scheduler.py     # Clock, Scheduler (deadline + event wait abstraction)
  openace/coordinator/reservations.py  # per-head / per-unit reservation registry
  openace/coordinator/select.py        # Coordinator.select_tool flow
  openace/coordinator/recovery.py      # abort / recover
  tests/conftest.py                    # shared fixtures (topology builder, fakes, clock)
  tests/model/test_topology.py
  tests/model/test_maps.py
  tests/model/test_loaded.py
  tests/model/test_expectations.py
  tests/model/test_persistence.py
  tests/model/test_lane_data.py
  tests/protocol/test_v1.py
  tests/protocol/test_v2.py
  tests/protocol/fixtures/             # captured byte vectors; populated in phase 3 when a real transport exists
  tests/emulator/__init__.py
  tests/emulator/unit_sim.py           # in-process stateful ACE/ACE2 simulator (FilamentUnit impl)
  tests/emulator/printer_sim.py        # in-process Printer simulator
  tests/coordinator/test_select.py
  tests/coordinator/test_failures.py
```

Each model file owns one concept; the coordinator files split by lifecycle phase (scheduling, reservations, the happy-path flow, failure handling). Fakes live under `tests/` because they are test infrastructure, and the vendored ACEResearch emulator is deferred to phase 3 when a real serial transport exists to talk to it.

---

### Task 1: Package scaffold and test runner

**Files:**
- Create: `pyproject.toml`, `openace/__init__.py`, `openace/model/__init__.py`, `openace/protocol/__init__.py`, `openace/interfaces/__init__.py`, `openace/coordinator/__init__.py`, `tests/__init__.py`, `tests/conftest.py`
- Test: `tests/test_scaffold.py`

**Interfaces:**
- Produces: importable `openace` package with `openace.__version__ = "0.1.0"`; `pytest` runs from the repo root.

- [ ] **Step 1: Write the failing test**

```python
# tests/test_scaffold.py
def test_package_imports():
    import openace
    assert openace.__version__ == "0.1.0"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/test_scaffold.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'openace'`

- [ ] **Step 3: Write minimal implementation**

```toml
# pyproject.toml
[build-system]
requires = ["setuptools>=61"]
build-backend = "setuptools.build_meta"

[project]
name = "openace"
version = "0.1.0"
description = "AnyCubic ACE / ACE 2 support for Klipper tool changers"
license = {text = "GPL-3.0-or-later"}
requires-python = ">=3.8"
dependencies = []

[project.optional-dependencies]
test = ["pytest>=7"]

[tool.setuptools.packages.find]
include = ["openace*"]

[tool.pytest.ini_options]
testpaths = ["tests"]
```

```python
# openace/__init__.py
"""openACE: AnyCubic ACE / ACE 2 filament units on Klipper tool changers.

Licensed GPL-3.0-or-later. Portions derived from multiACE, DuckACE and
ACEResearch; see individual modules for attribution.
"""
__version__ = "0.1.0"
```

Create empty `__init__.py` files in `openace/model`, `openace/protocol`, `openace/interfaces`, `openace/coordinator`, and in `tests/`, `tests/model/`, `tests/protocol/`, `tests/interfaces/`, `tests/emulator/`, `tests/coordinator/` (so `from tests.emulator.clock import FakeClock` works under pytest). Create `tests/conftest.py` containing only `import pytest  # fixtures are added by later tasks`.

- [ ] **Step 4: Run test to verify it passes**

Run: `python -m pip install -e ".[test]" && python -m pytest tests/test_scaffold.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add pyproject.toml openace tests
git commit -m "chore: package scaffold and pytest runner"
```

---

### Task 2: Topology model with wiring invariants

**Files:**
- Create: `openace/model/topology.py`
- Test: `tests/model/test_topology.py`

**Interfaces:**
- Produces:
  - `Head(id: str, extruder: str, feed: str, toolhead_sensor: Optional[str] = None)` with `feed in ("ace", "direct")`.
  - `Unit(id: str, generation: str, binding: str, slots: int = 4)` with `generation in ("ace", "ace2")`; the slot count is a per-unit fact consumed by validation, not a global constant.
  - `Destination(head: str, unit: Optional[str] = None, slot: Optional[int] = None)`; frozen dataclass; `is_direct` property.
  - `Topology(heads: Dict[str, Head], units: Dict[str, Unit])` with methods `wire(head_id, unit_id, slots: Iterable[int]) -> None`, `unwire(head_id, unit_id=None) -> None`, `destinations() -> List[Destination]`, `has_destination(d) -> bool`, `head_for_slot(unit_id, slot) -> Optional[str]`.
  - `TopologyError(Exception)` raised with a message naming the violated invariant.

- [ ] **Step 1: Write the failing tests**

```python
# tests/model/test_topology.py
import pytest
from openace.model.topology import Head, Unit, Destination, Topology, TopologyError


def make_topology():
    heads = {
        "h0": Head("h0", "extruder", "ace"),
        "h1": Head("h1", "extruder1", "ace"),
        "h2": Head("h2", "extruder2", "direct"),
    }
    units = {"ace0": Unit("ace0", "ace2", "usb_serial:ABC123")}
    return Topology(heads, units)


def test_wire_creates_destinations():
    t = make_topology()
    t.wire("h0", "ace0", [0, 1])
    t.wire("h1", "ace0", [2, 3])
    assert Destination("h0", "ace0", 0) in t.destinations()
    assert Destination("h1", "ace0", 3) in t.destinations()
    assert Destination("h2") in t.destinations()  # direct head is a destination by itself


def test_slot_feeds_at_most_one_head():
    t = make_topology()
    t.wire("h0", "ace0", [0, 1])
    with pytest.raises(TopologyError, match="slot ace0:1 already feeds h0"):
        t.wire("h1", "ace0", [1, 2])


def test_wire_replaces_that_heads_slot_set_for_that_unit():
    t = make_topology()
    t.wire("h0", "ace0", [0, 1])
    t.wire("h0", "ace0", [0])
    assert not t.has_destination(Destination("h0", "ace0", 1))
    assert t.has_destination(Destination("h0", "ace0", 0))


def test_direct_head_cannot_be_wired():
    t = make_topology()
    with pytest.raises(TopologyError, match="h2 is a direct head"):
        t.wire("h2", "ace0", [0])


def test_slot_out_of_range_rejected():
    t = make_topology()
    with pytest.raises(TopologyError, match="slot 4 out of range"):
        t.wire("h0", "ace0", [4])


def test_unknown_head_or_unit_rejected():
    t = make_topology()
    with pytest.raises(TopologyError, match="unknown head h9"):
        t.wire("h9", "ace0", [0])
    with pytest.raises(TopologyError, match="unknown unit ace9"):
        t.wire("h0", "ace9", [0])


def test_more_than_four_heads_and_multiple_units():
    heads = {"h%d" % i: Head("h%d" % i, "extruder%d" % i if i else "extruder", "ace") for i in range(6)}
    units = {"ace0": Unit("ace0", "ace2", "usb_serial:A"), "ace1": Unit("ace1", "ace", "usb_path:1-1.3")}
    t = Topology(heads, units)
    for i in range(4):
        t.wire("h%d" % i, "ace0", [i])
    t.wire("h4", "ace1", [0, 1, 2])
    t.wire("h5", "ace1", [3])
    assert len(t.destinations()) == 8
    assert t.head_for_slot("ace1", 2) == "h4"
    assert heads["h5"].extruder_index == 5


def test_head_for_slot_and_unwire():
    t = make_topology()
    t.wire("h0", "ace0", [0, 1])
    assert t.head_for_slot("ace0", 1) == "h0"
    t.unwire("h0")
    assert t.head_for_slot("ace0", 1) is None
    assert Destination("h0") not in t.destinations()  # ace head with no slots is not a destination
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python -m pytest tests/model/test_topology.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'openace.model.topology'`

- [ ] **Step 3: Write minimal implementation**

```python
# openace/model/topology.py
"""Physical topology: heads, ACE units, slots, and the wiring between them."""
from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Optional, Set, Tuple


class TopologyError(Exception):
    """Raised when an operation would violate a topology invariant."""


@dataclass(frozen=True)
class Head:
    id: str
    extruder: str          # Klipper extruder name, e.g. "extruder1"
    feed: str              # "ace" | "direct"
    toolhead_sensor: Optional[str] = None

    def __post_init__(self):
        if self.feed not in ("ace", "direct"):
            raise TopologyError("head %s: feed must be 'ace' or 'direct'" % self.id)

    @property
    def extruder_index(self) -> int:
        """AFC convention: 'extruder' -> 0, 'extruderN' -> N."""
        if self.extruder == "extruder":
            return 0
        return int(self.extruder[len("extruder"):])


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
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `python -m pytest tests/model/test_topology.py -v`
Expected: 8 passed

- [ ] **Step 5: Commit**

```bash
git add openace/model/topology.py tests/model/test_topology.py
git commit -m "feat(model): topology with heads, units, destinations, and wiring invariants"
```

---

### Task 3: Default tool map, job map, and resolution

**Files:**
- Create: `openace/model/maps.py`
- Test: `tests/model/test_maps.py`

**Interfaces:**
- Consumes: `Topology`, `Destination`, `TopologyError` from Task 2.
- Produces:
  - `DefaultToolMap(max_tools: int = 32)` with `assign(tool: int, d: Destination, topology: Topology)`, `unassign(tool)`, `get(tool) -> Optional[Destination]`, `assigned() -> Dict[int, Destination]`, `regenerate(topology, layout: str = "head_major")`, `tools_using(d: Destination) -> List[int]`.
  - `JobMap.from_pairs(pairs: List[List[int]], default: DefaultToolMap, max_sliced: Optional[int] = None) -> JobMap` (frozen at creation; raises `MapError` on duplicates, non-ints, negative values, sliced id >= `max_sliced` (default `default.max_tools`), virtual id out of range, unassigned virtual tool); `JobMap.resolve(tool) -> Optional[Destination]`.
  - `resolve(tool: int, job: Optional[JobMap], default: DefaultToolMap) -> Optional[Destination]`.
  - `MapError(Exception)`.

- [ ] **Step 1: Write the failing tests**

```python
# tests/model/test_maps.py
import pytest
from openace.model.topology import Head, Unit, Destination, Topology
from openace.model.maps import DefaultToolMap, JobMap, MapError, resolve


@pytest.fixture
def topo():
    t = Topology(
        {"h0": Head("h0", "extruder", "ace"), "h1": Head("h1", "extruder1", "ace"),
         "h2": Head("h2", "extruder2", "direct")},
        {"ace0": Unit("ace0", "ace2", "usb_serial:X")},
    )
    t.wire("h0", "ace0", [0, 1])
    t.wire("h1", "ace0", [2, 3])
    return t


def test_assign_requires_existing_destination(topo):
    m = DefaultToolMap()
    m.assign(0, Destination("h0", "ace0", 0), topo)
    with pytest.raises(MapError, match="not wired"):
        m.assign(1, Destination("h1", "ace0", 0), topo)


def test_many_tools_share_a_destination(topo):
    m = DefaultToolMap()
    d = Destination("h0", "ace0", 1)
    m.assign(0, d, topo)
    m.assign(5, d, topo)
    assert m.tools_using(d) == [0, 5]


def test_tool_index_range(topo):
    m = DefaultToolMap(max_tools=8)
    with pytest.raises(MapError, match="tool 8 out of range"):
        m.assign(8, Destination("h2"), topo)


def test_regenerate_head_major(topo):
    m = DefaultToolMap()
    m.regenerate(topo, "head_major")
    assert m.get(0) == Destination("h0", "ace0", 0)
    assert m.get(1) == Destination("h0", "ace0", 1)
    assert m.get(2) == Destination("h1", "ace0", 2)
    assert m.get(3) == Destination("h1", "ace0", 3)
    assert m.get(4) == Destination("h2")
    assert m.get(5) is None


def test_regenerate_unit_major(topo):
    # unit-major: T = unit_index*4 + slot, direct heads appended after all units
    m = DefaultToolMap()
    m.regenerate(topo, "unit_major")
    assert m.get(0) == Destination("h0", "ace0", 0)
    assert m.get(3) == Destination("h1", "ace0", 3)
    assert m.get(4) == Destination("h2")


def test_job_map_freezes_destinations(topo):
    default = DefaultToolMap()
    default.regenerate(topo, "head_major")
    job = JobMap.from_pairs([[0, 3], [1, 3], [2, 4]], default)
    default.unassign(3)  # later edit must not affect the frozen job
    assert job.resolve(0) == Destination("h1", "ace0", 3)
    assert job.resolve(1) == Destination("h1", "ace0", 3)
    assert job.resolve(2) == Destination("h2")


def test_job_map_rejects_bad_pairs(topo):
    default = DefaultToolMap()
    default.regenerate(topo, "head_major")
    with pytest.raises(MapError, match="duplicate sliced tool 0"):
        JobMap.from_pairs([[0, 1], [0, 2]], default)
    with pytest.raises(MapError, match="virtual tool 9 is unassigned"):
        JobMap.from_pairs([[0, 9]], default)
    with pytest.raises(MapError, match="not an integer"):
        JobMap.from_pairs([[0, "1"]], default)  # type: ignore[list-item]
    with pytest.raises(MapError, match="negative"):
        JobMap.from_pairs([[-1, 1]], default)
    with pytest.raises(MapError, match="sliced tool 999 exceeds"):
        JobMap.from_pairs([[999, 0]], default)


def test_resolve_prefers_job_then_default(topo):
    default = DefaultToolMap()
    default.regenerate(topo, "head_major")
    job = JobMap.from_pairs([[0, 3]], default)
    assert resolve(0, job, default) == Destination("h1", "ace0", 3)
    assert resolve(1, job, default) == Destination("h0", "ace0", 1)  # captured default, omitted in pairs
    assert resolve(7, job, default) is None
    assert resolve(0, None, default) == Destination("h0", "ace0", 0)
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python -m pytest tests/model/test_maps.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'openace.model.maps'`

- [ ] **Step 3: Write minimal implementation**

```python
# openace/model/maps.py
"""Virtual tool maps: the persistent default map and the per-print job map."""
from typing import Dict, List, Optional

from .topology import Destination, Topology


class MapError(Exception):
    """Raised for invalid map edits or invalid job-map payloads."""


class DefaultToolMap:
    def __init__(self, max_tools: int = 32) -> None:
        self.max_tools = max_tools
        self._map = {}  # type: Dict[int, Destination]

    def assign(self, tool: int, d: Destination, topology: Topology) -> None:
        self._check_tool(tool)
        if not topology.has_destination(d):
            raise MapError("destination %s is not wired" % d)
        self._map[tool] = d

    def unassign(self, tool: int) -> None:
        self._map.pop(tool, None)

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


def resolve(tool: int, job: Optional[JobMap], default: DefaultToolMap) -> Optional[Destination]:
    """Spec section 1 resolution rule: job map (with its captured default) else live default."""
    if job is not None:
        return job.resolve(tool)
    return default.get(tool)
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `python -m pytest tests/model/test_maps.py -v`
Expected: 8 passed

- [ ] **Step 5: Commit**

```bash
git add openace/model/maps.py tests/model/test_maps.py
git commit -m "feat(model): default tool map, frozen job map, and resolution rule"
```

---

### Task 4: Loaded state with evidence

**Files:**
- Create: `openace/model/loaded.py`
- Test: `tests/model/test_loaded.py`

**Interfaces:**
- Consumes: `Destination` from Task 2.
- Produces:
  - `Evidence` enum: `NONE`, `PERSISTED`, `ACE_ONLY`, `TOOLHEAD_SENSOR`, `BOTH`, `LENGTH_ONLY`, `USER_CONFIRMED` (explicit confirmation in the current session on a sensorless head; verified but flagged weaker; demoted to `PERSISTED` on restart like every other level).
  - `FilamentIdentity(material: str = "", color: str = "", nozzle_temp: int = 0, bed_temp: int = 0, name: str = "", spool_id: Optional[int] = None, weight: Optional[int] = None, source: str = "user")` frozen dataclass; `source in ("user", "rfid")`.
  - `HeadLoad(state: str, destination: Optional[Destination], identity: Optional[FilamentIdentity], evidence: Evidence)` with `state in ("unknown", "empty", "loaded")`; class methods `unknown()`, `empty(evidence)`, `loaded(destination, identity, evidence)`; properties `verified -> bool` (True only when `state == "loaded"` and evidence is a verified level; PERSISTED is never verified) and `verified_empty -> bool` (same rule for `empty`).
  - `LoadedRegistry(head_ids: Iterable[str])` with `get(head) -> HeadLoad`, `set(head, load)`, `mark_unknown(head)`, `mark_unit_unknown(unit_id)` (every head whose load destination uses that unit), `demote_to_persisted()` (called after restart: every `loaded` entry keeps destination/identity but evidence becomes `PERSISTED`).

- [ ] **Step 1: Write the failing tests**

```python
# tests/model/test_loaded.py
from openace.model.topology import Destination
from openace.model.loaded import Evidence, FilamentIdentity, HeadLoad, LoadedRegistry


def test_persisted_is_never_verified():
    d = Destination("h0", "ace0", 1)
    load = HeadLoad.loaded(d, FilamentIdentity("PLA"), Evidence.PERSISTED)
    assert load.state == "loaded"
    assert load.verified is False
    assert HeadLoad.loaded(d, FilamentIdentity("PLA"), Evidence.TOOLHEAD_SENSOR).verified is True
    assert HeadLoad.loaded(d, FilamentIdentity("PLA"), Evidence.LENGTH_ONLY).verified is True


def test_registry_defaults_unknown_and_demotes_after_restart():
    reg = LoadedRegistry(["h0", "h1"])
    assert reg.get("h0").state == "unknown"
    reg.set("h0", HeadLoad.loaded(Destination("h0", "ace0", 0), FilamentIdentity("PETG"), Evidence.BOTH))
    reg.demote_to_persisted()
    assert reg.get("h0").state == "loaded"
    assert reg.get("h0").evidence is Evidence.PERSISTED
    assert reg.get("h0").verified is False


def test_unit_disconnect_marks_fed_heads_unknown():
    reg = LoadedRegistry(["h0", "h1", "h2"])
    reg.set("h0", HeadLoad.loaded(Destination("h0", "ace0", 0), FilamentIdentity("PLA"), Evidence.BOTH))
    reg.set("h1", HeadLoad.loaded(Destination("h1", "ace1", 2), FilamentIdentity("PLA"), Evidence.BOTH))
    reg.set("h2", HeadLoad.loaded(Destination("h2"), FilamentIdentity("ABS"), Evidence.TOOLHEAD_SENSOR))
    reg.mark_unit_unknown("ace0")
    assert reg.get("h0").state == "unknown"
    assert reg.get("h1").state == "loaded"
    assert reg.get("h2").state == "loaded"


def test_direct_head_load_has_no_unit():
    load = HeadLoad.loaded(Destination("h2"), FilamentIdentity("ABS"), Evidence.TOOLHEAD_SENSOR)
    assert load.destination.is_direct
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python -m pytest tests/model/test_loaded.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'openace.model.loaded'`

- [ ] **Step 3: Write minimal implementation**

```python
# openace/model/loaded.py
"""Per-head loaded state. Never derived from maps; carries the evidence it rests on."""
import enum
from dataclasses import dataclass
from typing import Dict, Iterable, Optional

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
    def __init__(self, head_ids: Iterable[str]) -> None:
        self._loads = {h: HeadLoad.unknown() for h in head_ids}  # type: Dict[str, HeadLoad]

    def get(self, head: str) -> HeadLoad:
        return self._loads[head]

    def set(self, head: str, load: HeadLoad) -> None:
        if head not in self._loads:
            raise KeyError("unknown head %s" % head)
        self._loads[head] = load

    def mark_unknown(self, head: str) -> None:
        self._loads[head] = HeadLoad.unknown()

    def mark_unit_unknown(self, unit_id: str) -> None:
        for head, load in self._loads.items():
            if load.destination is not None and load.destination.unit == unit_id:
                self._loads[head] = HeadLoad.unknown()

    def demote_to_persisted(self) -> None:
        for head, load in self._loads.items():
            if load.state == "loaded":
                self._loads[head] = HeadLoad("loaded", load.destination, load.identity, Evidence.PERSISTED)

    def all(self) -> Dict[str, HeadLoad]:
        return dict(self._loads)
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `python -m pytest tests/model/test_loaded.py -v`
Expected: 4 passed

- [ ] **Step 5: Commit**

```bash
git add openace/model/loaded.py tests/model/test_loaded.py
git commit -m "feat(model): per-head loaded state with evidence levels"
```

---

### Task 5: Expectations and validation with temperature tolerance

**Files:**
- Create: `openace/model/expectations.py`
- Test: `tests/model/test_expectations.py`

**Interfaces:**
- Consumes: `FilamentIdentity` from Task 4.
- Produces:
  - `ToolExpectation(tool: int, material: str = "", color: str = "", temp: int = 0, name: str = "", used: bool = True, nozzle: Optional[float] = None, first_temp: Optional[int] = None, bed: Optional[int] = None)`.
  - `ExpectationSet(declared: bool = False)` with `reset(declared: bool)`, `set(exp: ToolExpectation)`, `get(tool) -> Optional[ToolExpectation]`, `set_purge_volumes(matrix: List[List[float]])`, `purge_volume(from_tool, to_tool) -> Optional[float]`.
  - `ValidationResult(ok: bool, severity: str, reason: str)` with `severity in ("ok", "warning", "error")`.
  - `validate(tool: int, expectations: ExpectationSet, identity: Optional[FilamentIdentity], head_nozzle: Optional[float], temp_tolerance: int = 10) -> ValidationResult`.

- [ ] **Step 1: Write the failing tests**

```python
# tests/model/test_expectations.py
from openace.model.loaded import FilamentIdentity
from openace.model.expectations import ExpectationSet, ToolExpectation, validate


def exps(declared=True):
    e = ExpectationSet()
    e.reset(declared=declared)
    e.set(ToolExpectation(0, material="PLA", temp=215, nozzle=0.4))
    return e


def test_match_within_tolerance_passes():
    r = validate(0, exps(), FilamentIdentity("PLA", nozzle_temp=210), head_nozzle=0.4, temp_tolerance=10)
    assert r.ok and r.severity == "ok"


def test_temperature_beyond_tolerance_is_error():
    r = validate(0, exps(), FilamentIdentity("PLA", nozzle_temp=240), head_nozzle=0.4, temp_tolerance=10)
    assert not r.ok and r.severity == "error"
    assert "temperature" in r.reason and "240" in r.reason and "215" in r.reason


def test_material_mismatch_is_error_even_if_temp_close():
    r = validate(0, exps(), FilamentIdentity("PETG", nozzle_temp=215), head_nozzle=0.4)
    assert not r.ok and "material" in r.reason


def test_material_comparison_is_case_insensitive():
    r = validate(0, exps(), FilamentIdentity("pla", nozzle_temp=215), head_nozzle=0.4)
    assert r.ok


def test_nozzle_mismatch_is_error():
    r = validate(0, exps(), FilamentIdentity("PLA", nozzle_temp=215), head_nozzle=0.6)
    assert not r.ok and "nozzle" in r.reason


def test_missing_expectation_warns_when_not_declared_and_errors_when_declared():
    undeclared = ExpectationSet()
    r = validate(3, undeclared, FilamentIdentity("PLA", nozzle_temp=215), head_nozzle=0.4)
    assert r.ok and r.severity == "warning" and "tool 3" in r.reason
    declared = exps(declared=True)
    r = validate(3, declared, FilamentIdentity("PLA", nozzle_temp=215), head_nozzle=0.4)
    assert not r.ok and r.severity == "error"


def test_missing_identity_is_error():
    r = validate(0, exps(), None, head_nozzle=0.4)
    assert not r.ok and "no filament identity" in r.reason


def test_purge_matrix_expansion():
    e = ExpectationSet()
    e.reset(declared=True)
    e.set(ToolExpectation(0)); e.set(ToolExpectation(1))
    e.set_purge_volumes([[0, 120], [90, 0]])
    assert e.purge_volume(0, 1) == 120
    assert e.purge_volume(1, 0) == 90
    assert e.purge_volume(0, 0) == 0
    assert e.purge_volume(5, 0) is None
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python -m pytest tests/model/test_expectations.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'openace.model.expectations'`

- [ ] **Step 3: Write minimal implementation**

```python
# openace/model/expectations.py
"""Per-job slicer expectations (Happy Hare MMU_SLICER_TOOL_MAP vocabulary) and validation."""
from dataclasses import dataclass
from typing import Dict, List, Optional

from .loaded import FilamentIdentity


@dataclass(frozen=True)
class ToolExpectation:
    tool: int
    material: str = ""
    color: str = ""
    temp: int = 0
    name: str = ""
    used: bool = True
    nozzle: Optional[float] = None
    first_temp: Optional[int] = None
    bed: Optional[int] = None


@dataclass(frozen=True)
class ValidationResult:
    ok: bool
    severity: str      # "ok" | "warning" | "error"
    reason: str


class ExpectationSet:
    def __init__(self, declared: bool = False) -> None:
        self.declared = declared
        self._tools = {}  # type: Dict[int, ToolExpectation]
        self._purge = None  # type: Optional[List[List[float]]]

    def reset(self, declared: bool) -> None:
        self.declared = declared
        self._tools = {}
        self._purge = None

    def set(self, exp: ToolExpectation) -> None:
        self._tools[exp.tool] = exp

    def get(self, tool: int) -> Optional[ToolExpectation]:
        return self._tools.get(tool)

    def set_purge_volumes(self, matrix: List[List[float]]) -> None:
        self._purge = [list(row) for row in matrix]

    def purge_volume(self, from_tool: int, to_tool: int) -> Optional[float]:
        if self._purge is None:
            return None
        try:
            return float(self._purge[to_tool][from_tool])   # HH indexes [to][from]
        except IndexError:
            return None


def validate(tool: int, expectations: ExpectationSet, identity: Optional[FilamentIdentity],
             head_nozzle: Optional[float], temp_tolerance: int = 10) -> ValidationResult:
    exp = expectations.get(tool)
    if exp is None:
        if expectations.declared:
            return ValidationResult(False, "error", "tool %d has no declared expectation" % tool)
        return ValidationResult(True, "warning", "tool %d has no expectation; unchecked" % tool)
    if identity is None:
        return ValidationResult(False, "error", "tool %d: destination has no filament identity" % tool)
    if exp.nozzle is not None and head_nozzle is not None and abs(exp.nozzle - head_nozzle) > 1e-6:
        return ValidationResult(False, "error", "tool %d: nozzle %.2f sliced, head has %.2f" % (tool, exp.nozzle, head_nozzle))
    if exp.material and exp.material.strip().lower() != identity.material.strip().lower():
        return ValidationResult(False, "error", "tool %d: material %s sliced, destination has %s" % (tool, exp.material, identity.material or "none"))
    if exp.temp and identity.nozzle_temp and abs(exp.temp - identity.nozzle_temp) > temp_tolerance:
        return ValidationResult(False, "error", "tool %d: temperature %d sliced, destination filament is %d (tolerance %d)" % (tool, exp.temp, identity.nozzle_temp, temp_tolerance))
    return ValidationResult(True, "ok", "")
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `python -m pytest tests/model/test_expectations.py -v`
Expected: 8 passed

- [ ] **Step 5: Commit**

```bash
git add openace/model/expectations.py tests/model/test_expectations.py
git commit -m "feat(model): slicer expectations and validation with temperature tolerance"
```

---

### Task 6: Persistence schema with forward migration

**Files:**
- Create: `openace/model/persistence.py`
- Test: `tests/model/test_persistence.py`

**Interfaces:**
- Consumes: `Topology`, `Destination`, `DefaultToolMap`, `LoadedRegistry`, `HeadLoad`, `FilamentIdentity`, `Evidence`.
- Produces:
  - `SCHEMA_VERSION = 1`.
  - `RuntimeState(wiring: Dict[Tuple[str,int], str], default_map: Dict[int, Destination], identities: Dict[str, FilamentIdentity], loads: Dict[str, HeadLoad], layout: str)` — `identities` keyed by `"<unit>:<slot>"` for slots or `"<head>"` for direct heads.
  - `to_document(state: RuntimeState) -> dict` (JSON-serializable, includes `"schema": SCHEMA_VERSION`).
  - `from_document(doc: dict) -> RuntimeState` (raises `PersistenceError` on unreadable input; migrates older schemas).
  - `PersistenceError(Exception)`.

- [ ] **Step 1: Write the failing tests**

```python
# tests/model/test_persistence.py
import json
import pytest
from openace.model.topology import Destination
from openace.model.loaded import Evidence, FilamentIdentity, HeadLoad
from openace.model.persistence import (SCHEMA_VERSION, PersistenceError, RuntimeState,
                                       from_document, to_document)


def sample_state():
    return RuntimeState(
        wiring={("ace0", 0): "h0", ("ace0", 1): "h0"},
        default_map={0: Destination("h0", "ace0", 0), 1: Destination("h0", "ace0", 1), 2: Destination("h2")},
        identities={"ace0:0": FilamentIdentity("PLA", "#FF0000", 210, 60, spool_id=7),
                    "h2": FilamentIdentity("ABS", "#000000", 250, 100)},
        loads={"h0": HeadLoad.loaded(Destination("h0", "ace0", 0), FilamentIdentity("PLA"), Evidence.BOTH),
               "h2": HeadLoad.unknown()},
        layout="head_major",
    )


def test_round_trip_is_json_safe_and_lossless():
    doc = to_document(sample_state())
    text = json.dumps(doc)               # must be plain JSON
    back = from_document(json.loads(text))
    assert back.wiring == sample_state().wiring
    assert back.default_map == sample_state().default_map
    assert back.identities["ace0:0"].spool_id == 7
    assert back.loads["h0"].destination == Destination("h0", "ace0", 0)
    assert back.loads["h0"].evidence is Evidence.BOTH
    assert back.layout == "head_major"
    assert doc["schema"] == SCHEMA_VERSION


def test_unreadable_document_raises():
    with pytest.raises(PersistenceError):
        from_document({"schema": SCHEMA_VERSION, "wiring": "not-a-list"})


def test_newer_schema_is_refused():
    with pytest.raises(PersistenceError, match="newer"):
        from_document({"schema": SCHEMA_VERSION + 1})


def test_empty_document_yields_empty_state():
    s = from_document({"schema": SCHEMA_VERSION})
    assert s.wiring == {} and s.default_map == {} and s.loads == {} and s.layout == "head_major"
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python -m pytest tests/model/test_persistence.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'openace.model.persistence'`

- [ ] **Step 3: Write minimal implementation**

```python
# openace/model/persistence.py
"""JSON document form of openACE runtime state, stored via Klipper save_variables in phase 2."""
from dataclasses import dataclass, field
from typing import Any, Dict, Tuple

from .loaded import Evidence, FilamentIdentity, HeadLoad
from .topology import Destination

SCHEMA_VERSION = 1


class PersistenceError(Exception):
    pass


@dataclass
class RuntimeState:
    wiring: Dict[Tuple[str, int], str] = field(default_factory=dict)
    default_map: Dict[int, Destination] = field(default_factory=dict)
    identities: Dict[str, FilamentIdentity] = field(default_factory=dict)
    loads: Dict[str, HeadLoad] = field(default_factory=dict)
    layout: str = "head_major"


def _dest_to(d: Destination) -> Dict[str, Any]:
    return {"head": d.head, "unit": d.unit, "slot": d.slot}


def _dest_from(o: Dict[str, Any]) -> Destination:
    return Destination(o["head"], o.get("unit"), o.get("slot"))


def _ident_to(i: FilamentIdentity) -> Dict[str, Any]:
    return {"material": i.material, "color": i.color, "nozzle_temp": i.nozzle_temp,
            "bed_temp": i.bed_temp, "name": i.name, "spool_id": i.spool_id,
            "weight": i.weight, "source": i.source}


def _ident_from(o: Dict[str, Any]) -> FilamentIdentity:
    return FilamentIdentity(o.get("material", ""), o.get("color", ""), int(o.get("nozzle_temp", 0)),
                            int(o.get("bed_temp", 0)), o.get("name", ""), o.get("spool_id"),
                            o.get("weight"), o.get("source", "user"))


def to_document(state: RuntimeState) -> Dict[str, Any]:
    return {
        "schema": SCHEMA_VERSION,
        "layout": state.layout,
        "wiring": [[u, s, h] for (u, s), h in sorted(state.wiring.items())],
        "default_map": {str(t): _dest_to(d) for t, d in state.default_map.items()},
        "identities": {k: _ident_to(v) for k, v in state.identities.items()},
        "loads": {h: {"state": l.state,
                      "destination": _dest_to(l.destination) if l.destination else None,
                      "identity": _ident_to(l.identity) if l.identity else None,
                      "evidence": l.evidence.value}
                  for h, l in state.loads.items()},
    }


def from_document(doc: Dict[str, Any]) -> RuntimeState:
    try:
        schema = int(doc.get("schema", 0))
        if schema > SCHEMA_VERSION:
            raise PersistenceError("state schema %d is newer than supported %d" % (schema, SCHEMA_VERSION))
        # schema 0 (pre-release) and 1 share this shape; future migrations go here.
        wiring = {(u, int(s)): h for u, s, h in doc.get("wiring", [])}
        default_map = {int(t): _dest_from(d) for t, d in doc.get("default_map", {}).items()}
        identities = {k: _ident_from(v) for k, v in doc.get("identities", {}).items()}
        loads = {}
        for h, l in doc.get("loads", {}).items():
            loads[h] = HeadLoad(l["state"],
                                _dest_from(l["destination"]) if l.get("destination") else None,
                                _ident_from(l["identity"]) if l.get("identity") else None,
                                Evidence(l.get("evidence", "none")))
        return RuntimeState(wiring, default_map, identities, loads, doc.get("layout", "head_major"))
    except PersistenceError:
        raise
    except (KeyError, TypeError, ValueError, AttributeError) as e:
        raise PersistenceError("unreadable openACE state: %s" % e)
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `python -m pytest tests/model/test_persistence.py -v`
Expected: 4 passed

- [ ] **Step 5: Commit**

```bash
git add openace/model/persistence.py tests/model/test_persistence.py
git commit -m "feat(model): versioned JSON persistence for runtime state"
```

---

### Task 7: lane_data projection in the exact AFC shape

**Files:**
- Create: `openace/model/lane_data.py`
- Test: `tests/model/test_lane_data.py`

**Interfaces:**
- Consumes: `Topology`, `DefaultToolMap`, `FilamentIdentity`.
- Produces: `project_lane_data(default: DefaultToolMap, topology: Topology, identities: Dict[str, FilamentIdentity]) -> Dict[str, dict]` keyed `openace_tool_<n>`; and `identity_key(d: Destination) -> str` (`"<unit>:<slot>"` or `"<head>"`).

- [ ] **Step 1: Write the failing tests**

```python
# tests/model/test_lane_data.py
from openace.model.topology import Head, Unit, Destination, Topology
from openace.model.maps import DefaultToolMap
from openace.model.loaded import FilamentIdentity
from openace.model.lane_data import identity_key, project_lane_data


def build():
    t = Topology({"h0": Head("h0", "extruder", "ace"), "h1": Head("h1", "extruder1", "ace"),
                  "h2": Head("h2", "extruder2", "direct")},
                 {"ace0": Unit("ace0", "ace2", "usb_serial:X")})
    t.wire("h0", "ace0", [0]); t.wire("h1", "ace0", [3])
    m = DefaultToolMap(); m.regenerate(t, "head_major")   # T0=h0<-ace0:0, T1=h1<-ace0:3, T2=h2
    ids = {"ace0:0": FilamentIdentity("PLA", "#FF6600", 220, 60, spool_id=12, weight=850),
           "h2": FilamentIdentity("ABS", "#101010", 250, 100)}
    return t, m, ids


def test_projection_matches_afc_field_formats():
    t, m, ids = build()
    lanes = project_lane_data(m, t, ids)
    row = lanes["openace_tool_0"]
    assert row == {"lane": "0", "extruder_index": 0, "material": "PLA", "color": "#FF6600",
                   "bed_temp": 60, "nozzle_temp": 220, "spool_id": 12, "weight": 850}
    assert isinstance(row["lane"], str) and isinstance(row["extruder_index"], int)


def test_direct_head_and_empty_slot_rows():
    t, m, ids = build()
    lanes = project_lane_data(m, t, ids)
    assert lanes["openace_tool_2"]["extruder_index"] == 2
    assert lanes["openace_tool_2"]["material"] == "ABS"
    # T1 is assigned but its slot has no identity: row kept, material/color empty
    assert lanes["openace_tool_1"] == {"lane": "1", "extruder_index": 1, "material": "", "color": "",
                                       "bed_temp": 0, "nozzle_temp": 0, "spool_id": None, "weight": None}


def test_unassigned_tools_are_omitted():
    t, m, ids = build()
    lanes = project_lane_data(m, t, ids)
    assert set(lanes) == {"openace_tool_0", "openace_tool_1", "openace_tool_2"}


def test_identity_key():
    assert identity_key(Destination("h0", "ace0", 2)) == "ace0:2"
    assert identity_key(Destination("h2")) == "h2"
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python -m pytest tests/model/test_lane_data.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'openace.model.lane_data'`

- [ ] **Step 3: Write minimal implementation**

```python
# openace/model/lane_data.py
"""Projection of the default map into AFC's Moonraker `lane_data` schema (spec section 3)."""
from typing import Dict

from .loaded import FilamentIdentity
from .maps import DefaultToolMap
from .topology import Destination, Topology

KEY_PREFIX = "openace_tool_"


def identity_key(d: Destination) -> str:
    return d.head if d.is_direct else "%s:%d" % (d.unit, d.slot)


def project_lane_data(default: DefaultToolMap, topology: Topology,
                      identities: Dict[str, FilamentIdentity]) -> Dict[str, dict]:
    out = {}  # type: Dict[str, dict]
    for tool, d in sorted(default.assigned().items()):
        ident = identities.get(identity_key(d), FilamentIdentity())
        out[KEY_PREFIX + str(tool)] = {
            "lane": str(tool),                                   # AFC: string index
            "extruder_index": topology.heads[d.head].extruder_index,  # AFC: int
            "material": ident.material,
            "color": ident.color,                                # "#RRGGBB" as AFC writes it
            "bed_temp": ident.bed_temp,
            "nozzle_temp": ident.nozzle_temp,
            "spool_id": ident.spool_id,
            "weight": ident.weight,
        }
    return out
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `python -m pytest tests/model/test_lane_data.py -v`
Expected: 4 passed

- [ ] **Step 5: Commit**

```bash
git add openace/model/lane_data.py tests/model/test_lane_data.py
git commit -m "feat(model): lane_data projection in AFC schema"
```

---

### Task 8: ACE (V1) framing and JSON methods, ported with receive-side validation

**Files:**
- Create: `openace/protocol/common.py`, `openace/protocol/v1.py`
- Test: `tests/protocol/test_v1.py`

**Interfaces:**
- Produces (`common.py`):
  - `Request(method: str, params: Dict[str, Any], id: int)`; `Response(id: int, code: int, msg: str, result: Dict[str, Any])`.
  - `ProtocolError(Exception)`.
  - `class Framing` abstract base with `encode(req: Request) -> bytes`, `decode(buffer: bytearray) -> List[Response]` (consumes complete frames from the front of `buffer`, leaves partial data), `handshake() -> List[Request]`, `USB_IDS: Tuple[Tuple[str,str], ...]`, `DEFAULT_BAUD: int`.
- Produces (`v1.py`): `V1Framing(Framing)`, `calc_crc(data: bytes) -> int`, constants `FRAME_START = b"\xFF\xAA"`, `FRAME_END = 0xFE`.
- Source: port of `~/source/multiACE/multiace/klipper/extras/ace_protocol_v1.py` (GPL-3.0, derived from DuckACE/ACEResearch). **Change from upstream:** `decode` verifies the received CRC and end marker and drops frames that fail, which upstream did not (spec section 1, driver review). Keep the attribution header.

- [ ] **Step 1: Write the failing tests**

```python
# tests/protocol/test_v1.py
import json
import struct
import pytest
from openace.protocol.common import Request, ProtocolError
from openace.protocol.v1 import V1Framing, calc_crc, FRAME_START, FRAME_END


def frame(payload: bytes, crc=None, end=FRAME_END) -> bytes:
    crc = calc_crc(payload) if crc is None else crc
    return FRAME_START + struct.pack("<H", len(payload)) + payload + struct.pack("<H", crc) + bytes([end])


def test_crc_known_vector():
    # DuckACE/ACEResearch CRC-16 variant; vectors computed with multiACE's calc_crc on 2026-09-15.
    assert calc_crc(b"") == 0xFFFF
    assert calc_crc(b'{"id": 1, "method": "get_status"}') == 0x7284


def test_encode_produces_valid_frame_round_trip():
    f = V1Framing()
    data = f.encode(Request("get_status", {}, 7))
    assert data[:2] == FRAME_START and data[-1] == FRAME_END
    payload_len = struct.unpack("<H", data[2:4])[0]
    payload = data[4:4 + payload_len]
    assert json.loads(payload) == {"id": 7, "method": "get_status", "params": {}}
    responses = f.decode(bytearray(frame(b'{"id": 7, "code": 0, "msg": "success", "result": {"status": "ready"}}')))
    assert len(responses) == 1 and responses[0].id == 7 and responses[0].result["status"] == "ready"


def test_decode_rejects_bad_crc_and_bad_end_marker():
    f = V1Framing()
    good = b'{"id": 1, "code": 0, "msg": "ok", "result": {}}'
    assert f.decode(bytearray(frame(good, crc=0x1234))) == []
    assert f.decode(bytearray(frame(good, end=0x00))) == []


def test_decode_handles_partial_and_garbage_prefix():
    f = V1Framing()
    good = frame(b'{"id": 2, "code": 0, "msg": "ok", "result": {}}')
    buf = bytearray(b"\x00\x01" + good[:10])
    assert f.decode(buf) == []           # partial: nothing consumed past the start marker
    buf.extend(good[10:])
    out = f.decode(buf)
    assert len(out) == 1 and out[0].id == 2 and len(buf) == 0


def test_decode_drops_invalid_json_but_keeps_following_frame():
    f = V1Framing()
    bad = frame(b"{not json")
    good = frame(b'{"id": 3, "code": 0, "msg": "ok", "result": {}}')
    out = f.decode(bytearray(bad + good))
    assert [r.id for r in out] == [3]


def test_encode_rejects_oversize_request():
    f = V1Framing()
    with pytest.raises(ProtocolError, match="too large"):
        f.encode(Request("x", {"blob": "a" * 2000}, 1))


def test_handshake_and_ids():
    f = V1Framing()
    assert [r.method for r in f.handshake()] == ["get_info"]
    assert ("28e9", "018a") in f.USB_IDS and f.DEFAULT_BAUD == 115200
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python -m pytest tests/protocol/test_v1.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'openace.protocol.common'`

- [ ] **Step 3: Write minimal implementation**

```python
# openace/protocol/common.py
"""Protocol-neutral request/response types and the Framing base class."""
from dataclasses import dataclass, field
from typing import Any, Dict, List, Tuple


class ProtocolError(Exception):
    pass


@dataclass
class Request:
    method: str
    params: Dict[str, Any] = field(default_factory=dict)
    id: int = 0


@dataclass
class Response:
    id: int
    code: int
    msg: str
    result: Dict[str, Any]

    @property
    def ok(self) -> bool:
        return self.code == 0


class Framing:
    USB_IDS = ()        # type: Tuple[Tuple[str, str], ...]
    DEFAULT_BAUD = 0
    NAME = ""

    def encode(self, req: Request) -> bytes:
        raise NotImplementedError

    def decode(self, buffer: bytearray) -> List[Response]:
        raise NotImplementedError

    def handshake(self) -> List[Request]:
        return [Request("get_info")]
```

```python
# openace/protocol/v1.py
"""AnyCubic ACE (original) serial framing.

Ported from multiACE `multiace/klipper/extras/ace_protocol_v1.py` (GPL-3.0),
itself derived from DuckACE (utkabobr) and ACEResearch (printers-for-people).
openACE change: received frames are CRC- and end-marker-checked before parsing.
"""
import json
import struct
from typing import List

from .common import Framing, ProtocolError, Request, Response

FRAME_START = b"\xFF\xAA"
FRAME_END = 0xFE
MAX_PAYLOAD_LEN = 2048
MAX_REQUEST_LEN = 1024
HEADER_LEN = 4
TRAILER_LEN = 3
MIN_FRAME_LEN = HEADER_LEN + TRAILER_LEN
CRC_COLLISION = 0xAAFF


def calc_crc(buffer: bytes) -> int:
    crc = 0xFFFF
    for byte in buffer:
        data = byte
        data ^= crc & 0xFF
        data ^= (data & 0x0F) << 4
        crc = ((data << 8) | (crc >> 8)) ^ (data >> 4) ^ (data << 3)
    return crc & 0xFFFF


class V1Framing(Framing):
    NAME = "ace"
    USB_IDS = (("28e9", "018a"),)
    DEFAULT_BAUD = 115200

    def encode(self, req: Request) -> bytes:
        body = {"id": req.id, "method": req.method, "params": req.params}
        payload = json.dumps(body).encode("utf-8")
        if len(payload) > MAX_REQUEST_LEN:
            raise ProtocolError("request payload too large: %d bytes" % len(payload))
        crc = calc_crc(payload)
        if crc == CRC_COLLISION:
            # Upstream re-rolls the id to avoid a CRC that looks like a frame start.
            body["id"] = req.id + 1
            payload = json.dumps(body).encode("utf-8")
            crc = calc_crc(payload)
        return (FRAME_START + struct.pack("<H", len(payload)) + payload
                + struct.pack("<H", crc) + bytes([FRAME_END]))

    def decode(self, buffer: bytearray) -> List[Response]:
        results = []  # type: List[Response]
        while len(buffer) >= MIN_FRAME_LEN:
            start = buffer.find(FRAME_START)
            if start < 0:
                if buffer.endswith(b"\xFF"):
                    del buffer[:-1]
                else:
                    del buffer[:]
                break
            if start > 0:
                del buffer[:start]
            if len(buffer) < HEADER_LEN:
                break
            payload_len = struct.unpack("<H", bytes(buffer[2:4]))[0]
            if payload_len > MAX_PAYLOAD_LEN:
                del buffer[:2]
                continue
            total_len = HEADER_LEN + payload_len + TRAILER_LEN
            if len(buffer) < total_len:
                break
            payload = bytes(buffer[HEADER_LEN:HEADER_LEN + payload_len])
            crc_in = struct.unpack("<H", bytes(buffer[HEADER_LEN + payload_len:HEADER_LEN + payload_len + 2]))[0]
            end = buffer[total_len - 1]
            del buffer[:total_len]
            if end != FRAME_END or crc_in != calc_crc(payload):
                continue  # openACE: integrity failure drops the frame
            try:
                obj = json.loads(payload.decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                continue
            results.append(Response(int(obj.get("id", 0)), int(obj.get("code", 0)),
                                    str(obj.get("msg", "")), obj.get("result", {}) or {}))
        return results
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `python -m pytest tests/protocol/test_v1.py -v`
Expected: 7 passed. The CRC vectors pin the algorithm against future edits; do not adjust them to make the test pass.

- [ ] **Step 5: Commit**

```bash
git add openace/protocol/common.py openace/protocol/v1.py tests/protocol/test_v1.py
git commit -m "feat(protocol): ACE V1 framing ported with receive-side CRC validation"
```

---

### Task 9: ACE 2 (V2) framing, protobuf payloads, and method mapping

**Files:**
- Create: `openace/protocol/v2.py`
- Test: `tests/protocol/test_v2.py`

**Interfaces:**
- Produces: `V2Framing(Framing)` with `NAME = "ace2"`, `USB_IDS = (("1a86", "55d3"),)`, `DEFAULT_BAUD = 230400`; module functions `crc16_kermit(bytes) -> int`, `pb_varint`, `pb_uint32(field, value)`, `pb_bool(field, value)`, `pb_decode(bytes) -> Dict[int, List[Tuple[int, Any]]]`; `class Cmd` constants; `V2Framing.method_to_cmd(method, params) -> Tuple[int, bytes]` raising `ProtocolError` for an unknown method (**upstream silently sent GET_STATUS; openACE refuses**); `V2Framing.response_to_common(cmd, seq, payload) -> Response`; `V2Framing.decode` additionally returns `Response` objects whose `result` for `GET_STATUS` follows the same slot dict shape as V1 (`index, status, slot_status, rfid, sku, type, brand, color`).
- Source: port of `~/source/multiACE/multiace/klipper/extras/ace_protocol_v2.py` (GPL-3.0, ACE 2 work credited to hakimio). Keep the attribution header. Port `Cmd`, the state tables, the protobuf helpers, `encode_request` → `encode`, `decode_frames` → `decode`, `_method_to_v2` → `method_to_cmd`, `_v2_response_to_v1` → `response_to_common`, `_decode_status` unchanged. Do not port the `raw` / `*_raw` diagnostic methods; they are phase-3 debug tooling.

- [ ] **Step 1: Write the failing tests**

```python
# tests/protocol/test_v2.py
import pytest
from openace.protocol.common import Request, ProtocolError
from openace.protocol.v2 import (V2Framing, Cmd, crc16_kermit, pb_uint32, pb_bool, pb_decode,
                                 PREAMBLE, END_MARKER, FLAG_RESPONSE)


def response_frame(seq: int, cmd: int, payload: bytes) -> bytes:
    inner = bytes([FLAG_RESPONSE, seq & 0xFF, seq >> 8, cmd, len(payload)]) + payload
    crc = crc16_kermit(inner)
    return PREAMBLE + inner + bytes([crc & 0xFF, crc >> 8, END_MARKER])


def test_crc16_kermit_reference():
    assert crc16_kermit(b"123456789") == 0x2189   # standard CRC-16/KERMIT check value


def test_encode_feed_filament_payload():
    f = V2Framing()
    data = f.encode(Request("feed_filament", {"index": 2, "length": 120, "speed": 50}, 5))
    assert data[:2] == PREAMBLE and data[-1] == END_MARKER
    assert data[2] == 0x00                       # request flag
    assert data[3] | (data[4] << 8) == 5         # seq
    assert data[5] == Cmd.FEED_OR_ROLLBACK
    payload = data[7:7 + data[6]]
    fields = pb_decode(payload)
    assert fields[1][0][1] == 2 and fields[2][0][1] == 50 and fields[3][0][1] == 120 and fields[4][0][1] == 0


def test_unknown_method_is_refused_not_downgraded():
    f = V2Framing()
    with pytest.raises(ProtocolError, match="unsupported method"):
        f.method_to_cmd("bogus", {})


def test_decode_status_normalizes_slots():
    f = V2Framing()
    # status payload: field 9 repeated slot messages {1: slot_state, 2: filament_state}
    slot0 = pb_uint32(1, 1) + pb_uint32(2, 2)   # feeding, identified
    slot1 = pb_uint32(1, 0) + pb_uint32(2, 0)   # ready, empty
    payload = (bytes([0x4A, len(slot0)]) + slot0 + bytes([0x4A, len(slot1)]) + slot1
               + pb_uint32(3, 25))               # temp
    out = f.decode(bytearray(response_frame(9, Cmd.GET_STATUS, payload)))
    assert len(out) == 1
    r = out[0]
    assert r.id == 9 and r.ok
    assert r.result["status"] == "busy"
    assert r.result["slots"][0]["slot_status"] == "feeding" and r.result["slots"][0]["status"] == "ready"
    assert r.result["slots"][1]["status"] == "empty"
    assert len(r.result["slots"]) == 4 and r.result["temp"] == 25


def test_decode_rejects_bad_crc_and_ignores_request_frames():
    f = V2Framing()
    good = response_frame(1, Cmd.GET_STATUS, b"")
    bad = bytearray(good); bad[-2] ^= 0xFF
    assert f.decode(bytearray(bad)) == []
    req = bytearray(good); req[2] = 0x00
    inner = bytes(req[2:-3]); crc = crc16_kermit(inner); req[-3] = crc & 0xFF; req[-2] = crc >> 8
    assert f.decode(req) == []


def test_error_code_surfaces_in_response():
    f = V2Framing()
    out = f.decode(bytearray(response_frame(4, Cmd.FEED_OR_ROLLBACK, pb_uint32(1, 3))))
    assert out[0].code == 3 and not out[0].ok and out[0].msg == "error_3"


def test_handshake_and_ids():
    f = V2Framing()
    assert [r.method for r in f.handshake()] == ["discover_device", "get_info"]
    assert ("1a86", "55d3") in f.USB_IDS and f.DEFAULT_BAUD == 230400
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python -m pytest tests/protocol/test_v2.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'openace.protocol.v2'`

- [ ] **Step 3: Write minimal implementation**

Port `ace_protocol_v2.py` into `openace/protocol/v2.py` with this header and these deltas; everything else is copied verbatim (constants, `Cmd`, `WORK_STATES`, `SLOT_STATES`, `FILAMENT_STATES`, `DRY_STATES`, `crc16_kermit`, `pb_*`, `_fval`, `_fstr`, `_decode_status`, and the per-method branches of `_method_to_v2` except `raw`, `feed_or_rollback_raw`, `set_fan_raw`, `drying_raw`):

```python
# openace/protocol/v2.py  (header + the parts that differ from upstream)
"""AnyCubic ACE 2 serial framing and protobuf-style payloads.

Ported from multiACE `multiace/klipper/extras/ace_protocol_v2.py` (GPL-3.0);
ACE 2 protocol work credited to hakimio. openACE changes: unknown methods raise
ProtocolError instead of being downgraded to GET_STATUS; API renamed to the
Framing base class; raw diagnostic methods omitted.
"""
import struct
from typing import Any, Dict, List, Tuple

from .common import Framing, ProtocolError, Request, Response

PREAMBLE = b"\xFF\xAA"
END_MARKER = 0xFE
FLAG_REQUEST = 0x00
FLAG_RESPONSE = 0x80
HEADER_LEN = 7
TRAILER_LEN = 3
MIN_FRAME_LEN = HEADER_LEN + TRAILER_LEN
MAX_PAYLOAD_LEN = 100

# ... Cmd, state tables, crc16_kermit, pb_varint, pb_uint32, pb_bool,
# ... pb_decode_varint, pb_decode, _fval, _fstr, FEED_MODE_* copied verbatim ...


class V2Framing(Framing):
    NAME = "ace2"
    USB_IDS = (("1a86", "55d3"),)
    DEFAULT_BAUD = 230400

    def encode(self, req: Request) -> bytes:
        seq = int(req.id) & 0xFFFF
        cmd, payload = self.method_to_cmd(req.method, req.params or {})
        if len(payload) > MAX_PAYLOAD_LEN:
            raise ProtocolError("V2 payload exceeds %d bytes for %s" % (MAX_PAYLOAD_LEN, req.method))
        inner = bytearray([FLAG_REQUEST, seq & 0xFF, (seq >> 8) & 0xFF, cmd & 0xFF, len(payload) & 0xFF])
        inner.extend(payload)
        crc = crc16_kermit(bytes(inner))
        return PREAMBLE + bytes(inner) + bytes([crc & 0xFF, (crc >> 8) & 0xFF, END_MARKER])

    def decode(self, buffer: bytearray) -> List[Response]:
        # identical loop to upstream decode_frames, but appends
        # self.response_to_common(cmd, seq, payload) and skips request frames
        ...

    def handshake(self) -> List[Request]:
        return [Request("discover_device"), Request("get_info")]

    def method_to_cmd(self, method: str, params: Dict[str, Any]) -> Tuple[int, bytes]:
        # upstream _method_to_v2 branches, verbatim, then:
        raise ProtocolError("unsupported method %r for ACE 2" % method)

    def response_to_common(self, cmd: int, seq: int, payload: bytes) -> Response:
        # upstream _v2_response_to_v1 returning Response(seq, code, msg, result)
        ...
```

The `...` bodies are the upstream code copied without changes except the renames listed; the implementer copies them from the multiACE file, not from memory.

- [ ] **Step 4: Run tests to verify they pass**

Run: `python -m pytest tests/protocol/test_v2.py -v`
Expected: 7 passed

- [ ] **Step 5: Commit**

```bash
git add openace/protocol/v2.py tests/protocol/test_v2.py
git commit -m "feat(protocol): ACE 2 framing and method mapping ported; unknown methods refused"
```

---

### Task 10: Hardware interface contracts (FilamentUnit, Printer, snapshots, events, capabilities)

**Files:**
- Create: `openace/interfaces/types.py`, `openace/interfaces/filament_unit.py`, `openace/interfaces/printer.py`
- Test: `tests/interfaces/test_types.py`

**Interfaces:**
- Produces (`types.py`):
  - `UnitCapabilities(feed_assist: bool, rfid: bool, dryer: bool, max_feed_mm: int, max_feed_s: float, concurrent_slots: bool, stop_survives_disconnect: bool, assist_device_bounded: bool, slots: int = 4)`. `assist_device_bounded` means the device itself ends feed assist after a bounded time; the coordinator enables assist only when that or `stop_survives_disconnect` is true.
  - `PrinterCapabilities(heads: Dict[str, HeadCapabilities])`, `HeadCapabilities(toolhead_sensor: bool, tip_shaping: bool, heat_while_docked: bool, nozzle: float)`.
  - `SlotSnapshot(index: int, present: bool, identified: bool, motion: str, identity: Optional[FilamentIdentity])` (`motion` in `"idle" | "feeding" | "retracting" | "assisting" | "error"`) with property `moving -> bool` (true for feeding/retracting/assisting). `error` means the motor reported a fault and stopped.
  - `UnitSnapshot(unit: str, session: int, seq: int, connected: bool, slots: List[SlotSnapshot], fault: Optional[str])`.
  - `PrinterSnapshot(session: int, seq: int, active_head: Optional[str], mounted: Dict[str, bool], temps: Dict[str, Tuple[float, float]], sensors: Dict[str, Optional[bool]])`.
  - `Event(kind: str, source: str, session: int, seq: int, op_id: Optional[str], data: Dict[str, Any])`; `kind` values as string constants on `EventKind`: `SLOT_INSERTED, SLOT_REMOVED, MOTION_DONE, MOTION_FAULT, MOTION_STOPPED, CONNECTION_LOST, CONNECTION_RESTORED, SENSOR_CHANGED, HEAD_SELECTED, HEATER_READY, ACTION_DONE, ACTION_FAILED`. `MOTION_STOPPED` is emitted by a driver when a `stop` or `assist(off)` has demonstrably taken effect (carries `op_id` of the stop command).
  - `OpResult(ok: bool, op_id: str, reason: str = "")`.
- Produces (`filament_unit.py`): `class FilamentUnit(Protocol)` with `unit_id: str`, `capabilities() -> UnitCapabilities`, `snapshot() -> UnitSnapshot`, `feed(slot, length_mm, timeout_s, op_id) -> OpResult`, `retract(slot, length_mm, timeout_s, op_id) -> OpResult`, `stop(slot, op_id) -> OpResult`, `assist(slot, on: bool, op_id) -> OpResult`, `subscribe(callback: Callable[[Event], None]) -> None`.
- Produces (`printer.py`): `class Printer(Protocol)` with `capabilities() -> PrinterCapabilities`, `snapshot() -> PrinterSnapshot`, `select_head(head, op_id) -> OpResult`, `set_temp(head, target, op_id) -> OpResult` (nonblocking; `HEATER_READY` event when reached), `park(head, op_id)`, `unload_prep(head, material, op_id)`, `finish_load(head, purge_mm3, op_id)`, `subscribe(callback)`.

- [ ] **Step 1: Write the failing test**

```python
# tests/interfaces/test_types.py
from openace.interfaces.types import (Event, EventKind, OpResult, SlotSnapshot, UnitSnapshot,
                                      UnitCapabilities, PrinterSnapshot, HeadCapabilities, PrinterCapabilities)


def test_snapshots_and_events_are_plain_data():
    snap = UnitSnapshot("ace0", session=1, seq=10, connected=True,
                        slots=[SlotSnapshot(i, False, False, "idle", None) for i in range(4)], fault=None)
    assert snap.slots[3].index == 3 and snap.connected
    ev = Event(EventKind.SLOT_INSERTED, "ace0", 1, 11, None, {"slot": 2})
    assert ev.kind == "slot_inserted" and ev.data["slot"] == 2
    caps = UnitCapabilities(feed_assist=True, rfid=True, dryer=True, max_feed_mm=3000, max_feed_s=120.0,
                            concurrent_slots=False, stop_survives_disconnect=False, assist_device_bounded=True)
    assert caps.slots == 4
    assert SlotSnapshot(0, True, True, "feeding", None).moving and not SlotSnapshot(0, True, True, "idle", None).moving
    pc = PrinterCapabilities({"h0": HeadCapabilities(True, True, True, 0.4)})
    assert pc.heads["h0"].nozzle == 0.4
    assert OpResult(True, "op1").ok
    ps = PrinterSnapshot(1, 2, "h0", {"h0": True}, {"h0": (25.0, 0.0)}, {"h0": None})
    assert ps.sensors["h0"] is None   # unknown sensor is explicit


def test_protocols_are_importable():
    from openace.interfaces.filament_unit import FilamentUnit
    from openace.interfaces.printer import Printer
    assert FilamentUnit is not None and Printer is not None
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/interfaces/test_types.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'openace.interfaces.types'`

- [ ] **Step 3: Write minimal implementation**

```python
# openace/interfaces/types.py
"""Plain-data types shared by the coordinator and the hardware contracts."""
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from ..model.loaded import FilamentIdentity


class EventKind:
    SLOT_INSERTED = "slot_inserted"
    SLOT_REMOVED = "slot_removed"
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


@dataclass(frozen=True)
class SlotSnapshot:
    index: int
    present: bool
    identified: bool
    motion: str                     # idle | feeding | retracting | assisting | error
    identity: Optional[FilamentIdentity]

    @property
    def moving(self) -> bool:
        return self.motion in ("feeding", "retracting", "assisting")


@dataclass(frozen=True)
class UnitSnapshot:
    unit: str
    session: int
    seq: int
    connected: bool
    slots: List[SlotSnapshot]
    fault: Optional[str]


@dataclass(frozen=True)
class HeadCapabilities:
    toolhead_sensor: bool
    tip_shaping: bool
    heat_while_docked: bool
    nozzle: float


@dataclass(frozen=True)
class PrinterCapabilities:
    heads: Dict[str, HeadCapabilities]


@dataclass(frozen=True)
class PrinterSnapshot:
    session: int
    seq: int
    active_head: Optional[str]
    mounted: Dict[str, bool]
    temps: Dict[str, Tuple[float, float]]        # head -> (current, target)
    sensors: Dict[str, Optional[bool]]           # head -> filament present, None = no sensor / unknown
```

```python
# openace/interfaces/filament_unit.py
"""FilamentUnit contract implemented by the ACE and ACE 2 drivers (phase 3) and by the test simulator."""
from typing import Callable
from typing_extensions import Protocol   # fall back: `from typing import Protocol` on 3.8+

from .types import Event, OpResult, UnitCapabilities, UnitSnapshot


class FilamentUnit(Protocol):
    unit_id: str

    def capabilities(self) -> UnitCapabilities: ...
    def snapshot(self) -> UnitSnapshot: ...
    def feed(self, slot: int, length_mm: int, timeout_s: float, op_id: str) -> OpResult: ...
    def retract(self, slot: int, length_mm: int, timeout_s: float, op_id: str) -> OpResult: ...
    def stop(self, slot: int, op_id: str) -> OpResult: ...
    def assist(self, slot: int, on: bool, op_id: str) -> OpResult: ...
    def subscribe(self, callback: Callable[[Event], None]) -> None: ...
```

Use `from typing import Protocol` (available since Python 3.8) and drop the `typing_extensions` line; the comment exists only to explain the choice.

```python
# openace/interfaces/printer.py
"""Printer contract implemented by the u1 and zr_ultra adapters (phase 3/4) and by the test simulator."""
from typing import Callable, Protocol

from .types import Event, OpResult, PrinterCapabilities, PrinterSnapshot


class Printer(Protocol):
    def capabilities(self) -> PrinterCapabilities: ...
    def snapshot(self) -> PrinterSnapshot: ...
    def select_head(self, head: str, op_id: str) -> OpResult: ...
    def set_temp(self, head: str, target: float, op_id: str) -> OpResult: ...
    def park(self, head: str, op_id: str) -> OpResult: ...
    def unload_prep(self, head: str, material: str, op_id: str) -> OpResult: ...
    def finish_load(self, head: str, purge_mm3: float, op_id: str) -> OpResult: ...
    def subscribe(self, callback: Callable[[Event], None]) -> None: ...
```

- [ ] **Step 4: Run test to verify it passes**

Run: `python -m pytest tests/interfaces/test_types.py -v`
Expected: 2 passed

- [ ] **Step 5: Commit**

```bash
git add openace/interfaces tests/interfaces
git commit -m "feat(interfaces): FilamentUnit and Printer contracts with snapshots, events, capabilities"
```

---

### Task 11: In-process simulators for a unit and a printer

**Files:**
- Create: `tests/emulator/__init__.py`, `tests/emulator/clock.py`, `tests/emulator/unit_sim.py`, `tests/emulator/printer_sim.py`
- Test: `tests/emulator/test_sims.py`

**Interfaces:**
- Consumes: Task 10 types and protocols; `FilamentIdentity`.
- Produces:
  - `FakeClock()` with `now() -> float`, `advance(seconds)`, `schedule(at: float, fn)`; advancing fires scheduled callbacks in time order. This is the "controllable clock" the spec's contract tests require.
  - `UnitSim(unit_id, clock, caps: UnitCapabilities, feed_rate_mm_s: float = 50.0)` implementing `FilamentUnit`. Test controls: `insert(slot, identity)`, `remove(slot)`, `set_fault(slot, msg)`, `disconnect()`, `reconnect()` (bumps `session`), `filament_reaches_head_at_mm: Dict[int, int]` (per slot, how many mm of feed until a linked printer sensor would see it), `link_printer(printer_sim, slot_to_head: Dict[int, str])`. Behavior: `feed` schedules `MOTION_DONE` at `length/rate` seconds unless a linked printer sensor triggers first (then the sim keeps feeding until `stop` or the bound), `MOTION_FAULT` if `set_fault` was called, and returns `OpResult(False, ...)` when disconnected. Every event carries the current `session` and an increasing `seq`.
  - `PrinterSim(clock, caps: PrinterCapabilities, heads: List[str], heat_rate_c_s: float = 10.0, select_s: float = 5.0)` implementing `Printer`. Test controls: `set_sensor(head, present)`, `fail_next(op_name)`. Behavior: `select_head` schedules `HEAD_SELECTED` after `select_s`; `set_temp` schedules `HEATER_READY` when `abs(target-current)/rate` elapses and updates `temps` continuously via the clock; `park`, `unload_prep`, `finish_load` complete after 1 s with `MOTION_DONE`-style events using `kind=ACTION_DONE` (add `ACTION_DONE = "action_done"` to `EventKind` in this task).

- [ ] **Step 1: Write the failing tests**

```python
# tests/emulator/test_sims.py
from openace.interfaces.types import EventKind, UnitCapabilities, PrinterCapabilities, HeadCapabilities
from openace.model.loaded import FilamentIdentity
from tests.emulator.clock import FakeClock
from tests.emulator.unit_sim import UnitSim
from tests.emulator.printer_sim import PrinterSim

CAPS = UnitCapabilities(True, True, True, 3000, 120.0, False, False, True)
PCAPS = PrinterCapabilities({"h0": HeadCapabilities(True, True, True, 0.4)})


def test_feed_completes_on_clock_and_emits_motion_done():
    clock = FakeClock()
    u = UnitSim("ace0", clock, CAPS, feed_rate_mm_s=100)
    got = []
    u.subscribe(got.append)
    u.insert(1, FilamentIdentity("PLA"))
    r = u.feed(1, 200, 10.0, "op1")
    assert r.ok
    assert u.snapshot().slots[1].motion == "feeding"
    clock.advance(1.9)
    assert got == []
    clock.advance(0.2)
    assert got[-1].kind == EventKind.MOTION_DONE and got[-1].op_id == "op1"
    assert u.snapshot().slots[1].motion == "idle"


def test_linked_printer_sensor_triggers_before_bound():
    clock = FakeClock()
    p = PrinterSim(clock, PCAPS, ["h0"])
    u = UnitSim("ace0", clock, CAPS, feed_rate_mm_s=100)
    u.filament_reaches_head_at_mm[0] = 150
    u.link_printer(p, {0: "h0"})
    pev = []
    p.subscribe(pev.append)
    u.insert(0, FilamentIdentity("PLA"))
    u.feed(0, 1000, 30.0, "op2")
    clock.advance(1.5)
    assert p.snapshot().sensors["h0"] is True
    assert pev[-1].kind == EventKind.SENSOR_CHANGED and pev[-1].data == {"head": "h0", "present": True}
    assert u.snapshot().slots[0].motion == "feeding"   # still feeding until stopped
    got = []
    u.subscribe(got.append)
    assert u.stop(0, "op2").ok and u.snapshot().slots[0].motion == "idle"
    assert got[-1].kind == EventKind.MOTION_STOPPED and got[-1].op_id == "op2"
    assert ("feed", 0, "op2") in u.calls and ("stop", 0, "op2") in u.calls


def test_disconnect_rejects_commands_and_bumps_session():
    clock = FakeClock()
    u = UnitSim("ace0", clock, CAPS)
    got = []
    u.subscribe(got.append)
    s1 = u.snapshot().session
    u.disconnect()
    assert got[-1].kind == EventKind.CONNECTION_LOST
    assert not u.feed(0, 10, 1.0, "op3").ok
    u.reconnect()
    assert got[-1].kind == EventKind.CONNECTION_RESTORED and u.snapshot().session == s1 + 1


def test_fault_emits_motion_fault():
    clock = FakeClock()
    u = UnitSim("ace0", clock, CAPS)
    got = []
    u.subscribe(got.append)
    u.insert(2, FilamentIdentity("PLA"))
    u.set_fault(2, "stuck_error")
    u.feed(2, 100, 5.0, "op4")
    clock.advance(0.5)
    assert got[-1].kind == EventKind.MOTION_FAULT and got[-1].data["reason"] == "stuck_error"
    assert u.snapshot().slots[2].motion == "error"


def test_printer_heating_and_selection():
    clock = FakeClock()
    p = PrinterSim(clock, PCAPS, ["h0", "h1"], heat_rate_c_s=10.0, select_s=5.0)
    got = []
    p.subscribe(got.append)
    assert p.set_temp("h1", 125.0, "heat1").ok        # from 25 -> 125 at 10 C/s = 10 s
    assert p.select_head("h1", "sel1").ok
    clock.advance(5.0)
    assert got[-1].kind == EventKind.HEAD_SELECTED and p.snapshot().active_head == "h1"
    clock.advance(5.0)
    assert got[-1].kind == EventKind.HEATER_READY and got[-1].op_id == "heat1"
    assert p.snapshot().temps["h1"][0] == 125.0


def test_printer_fail_next():
    clock = FakeClock()
    p = PrinterSim(clock, PCAPS, ["h0"])
    got = []
    p.subscribe(got.append)
    p.fail_next("finish_load")
    p.finish_load("h0", 50.0, "fl1")
    clock.advance(1.0)
    assert got[-1].kind == EventKind.ACTION_FAILED and got[-1].op_id == "fl1"
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python -m pytest tests/emulator/test_sims.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'tests.emulator.clock'`

- [ ] **Step 3: Write minimal implementation**

```python
# tests/emulator/clock.py
import heapq
from typing import Callable, List, Tuple


class FakeClock:
    def __init__(self) -> None:
        self._t = 0.0
        self._q = []  # type: List[Tuple[float, int, Callable[[], None]]]
        self._n = 0

    def now(self) -> float:
        return self._t

    def schedule(self, at: float, fn: Callable[[], None]) -> None:
        self._n += 1
        heapq.heappush(self._q, (at, self._n, fn))

    def advance(self, seconds: float) -> None:
        target = self._t + seconds
        while self._q and self._q[0][0] <= target:
            at, _, fn = heapq.heappop(self._q)
            self._t = at
            fn()
        self._t = target
```

```python
# tests/emulator/unit_sim.py
from typing import Callable, Dict, List, Optional, Tuple

from openace.interfaces.types import (Event, EventKind, OpResult, SlotSnapshot, UnitCapabilities, UnitSnapshot)
from openace.model.loaded import FilamentIdentity
from .clock import FakeClock


class UnitSim:
    def __init__(self, unit_id: str, clock: FakeClock, caps: UnitCapabilities, feed_rate_mm_s: float = 50.0) -> None:
        self.unit_id = unit_id
        self._clock = clock
        self._caps = caps
        self._rate = feed_rate_mm_s
        self._session = 1
        self._seq = 0
        self._connected = True
        self._subs = []  # type: List[Callable[[Event], None]]
        self._present = {i: None for i in range(caps.slots)}  # type: Dict[int, Optional[FilamentIdentity]]
        self._motion = {i: "idle" for i in range(caps.slots)}
        self._faults = {}  # type: Dict[int, str]
        self._active_op = {}  # type: Dict[int, str]
        self._last_kind = {}  # type: Dict[int, str]
        self.filament_reaches_head_at_mm = {}  # type: Dict[int, int]
        self.calls = []  # type: List[Tuple[str, int, str]]   # (method, slot, op_id) for assertions
        self._printer = None
        self._slot_to_head = {}  # type: Dict[int, str]

    # --- test controls ---
    def insert(self, slot: int, identity: FilamentIdentity) -> None:
        self._present[slot] = identity
        self._emit(EventKind.SLOT_INSERTED, None, {"slot": slot})

    def remove(self, slot: int) -> None:
        self._present[slot] = None
        self._emit(EventKind.SLOT_REMOVED, None, {"slot": slot})

    def set_fault(self, slot: int, msg: str) -> None:
        self._faults[slot] = msg

    def disconnect(self) -> None:
        self._connected = False
        self._emit(EventKind.CONNECTION_LOST, None, {})

    def reconnect(self) -> None:
        self._session += 1
        self._connected = True
        self._emit(EventKind.CONNECTION_RESTORED, None, {})

    def link_printer(self, printer, slot_to_head: Dict[int, str]) -> None:
        self._printer = printer
        self._slot_to_head = dict(slot_to_head)

    # --- FilamentUnit ---
    def capabilities(self) -> UnitCapabilities:
        return self._caps

    def snapshot(self) -> UnitSnapshot:
        slots = [SlotSnapshot(i, self._present[i] is not None, self._present[i] is not None,
                              self._motion[i], self._present[i]) for i in range(self._caps.slots)]
        return UnitSnapshot(self.unit_id, self._session, self._seq, self._connected, slots, None)

    def feed(self, slot: int, length_mm: int, timeout_s: float, op_id: str) -> OpResult:
        return self._move(slot, length_mm, timeout_s, op_id, "feeding")

    def retract(self, slot: int, length_mm: int, timeout_s: float, op_id: str) -> OpResult:
        return self._move(slot, length_mm, timeout_s, op_id, "retracting")

    def stop(self, slot: int, op_id: str) -> OpResult:
        self.calls.append(("stop", slot, op_id))
        if not self._connected:
            return OpResult(False, op_id, "disconnected")
        self._motion[slot] = "idle"
        self._active_op.pop(slot, None)
        self._emit(EventKind.MOTION_STOPPED, op_id, {"slot": slot})
        return OpResult(True, op_id)

    def assist(self, slot: int, on: bool, op_id: str) -> OpResult:
        self.calls.append(("assist_on" if on else "assist_off", slot, op_id))
        if not self._connected:
            return OpResult(False, op_id, "disconnected")
        self._motion[slot] = "assisting" if on else "idle"
        if not on:
            self._emit(EventKind.MOTION_STOPPED, op_id, {"slot": slot})
        return OpResult(True, op_id)

    def subscribe(self, callback: Callable[[Event], None]) -> None:
        self._subs.append(callback)

    # --- internals ---
    def _move(self, slot: int, length_mm: int, timeout_s: float, op_id: str, kind: str) -> OpResult:
        self.calls.append(("feed" if kind == "feeding" else "retract", slot, op_id))
        if not self._connected:
            return OpResult(False, op_id, "disconnected")
        if self._present[slot] is None:
            return OpResult(False, op_id, "slot %d empty" % slot)
        self._motion[slot] = kind
        self._active_op[slot] = op_id
        self._last_kind[slot] = kind
        session = self._session
        if slot in self._faults:
            reason = self._faults[slot]
            self._clock.schedule(self._clock.now() + 0.1, lambda: self._fault(slot, op_id, session, reason))
            return OpResult(True, op_id)
        reach = self.filament_reaches_head_at_mm.get(slot)
        if kind == "feeding" and reach is not None and reach < length_mm and self._printer is not None:
            head = self._slot_to_head.get(slot)
            self._clock.schedule(self._clock.now() + reach / self._rate,
                                 lambda: self._printer.set_sensor(head, True) if self._motion[slot] == "feeding" else None)
        self._clock.schedule(self._clock.now() + min(length_mm / self._rate, timeout_s),
                             lambda: self._done(slot, op_id, session, length_mm / self._rate > timeout_s))
        return OpResult(True, op_id)

    def _done(self, slot: int, op_id: str, session: int, timed_out: bool) -> None:
        if session != self._session or self._active_op.get(slot) != op_id:
            return
        if self._motion[slot] not in ("feeding", "retracting"):
            return
        self._motion[slot] = "idle"
        self._active_op.pop(slot, None)
        if self._last_kind.get(slot) == "retracting" and self._printer is not None and slot in self._slot_to_head:
            self._printer.set_sensor(self._slot_to_head[slot], False)   # filament pulled back past the sensor
        self._emit(EventKind.MOTION_FAULT if timed_out else EventKind.MOTION_DONE, op_id,
                   {"slot": slot, "reason": "timeout"} if timed_out else {"slot": slot})

    def _fault(self, slot: int, op_id: str, session: int, reason: str) -> None:
        if session != self._session:
            return
        self._motion[slot] = "error"
        self._active_op.pop(slot, None)
        self._emit(EventKind.MOTION_FAULT, op_id, {"slot": slot, "reason": reason})

    def _emit(self, kind: str, op_id: Optional[str], data: Dict) -> None:
        self._seq += 1
        ev = Event(kind, self.unit_id, self._session, self._seq, op_id, data)
        for cb in list(self._subs):
            cb(ev)
```

```python
# tests/emulator/printer_sim.py
from typing import Callable, Dict, List, Optional, Tuple

from openace.interfaces.types import (Event, EventKind, OpResult, PrinterCapabilities, PrinterSnapshot)
from .clock import FakeClock


class PrinterSim:
    def __init__(self, clock: FakeClock, caps: PrinterCapabilities, heads: List[str],
                 heat_rate_c_s: float = 10.0, select_s: float = 5.0) -> None:
        self._clock = clock
        self._caps = caps
        self._heads = list(heads)
        self._rate = heat_rate_c_s
        self._select_s = select_s
        self._session = 1
        self._seq = 0
        self._subs = []  # type: List[Callable[[Event], None]]
        self._active = None  # type: Optional[str]
        self._temps = {h: [25.0, 0.0] for h in heads}
        self._heat_start = {}  # type: Dict[str, Tuple[float, float]]
        self._sensors = {h: (False if caps.heads.get(h) and caps.heads[h].toolhead_sensor else None) for h in heads}
        self._fail_next = set()

    # --- test controls ---
    def set_sensor(self, head: str, present: bool) -> None:
        self._sensors[head] = present
        self._emit(EventKind.SENSOR_CHANGED, None, {"head": head, "present": present})

    def fail_next(self, op_name: str) -> None:
        self._fail_next.add(op_name)

    # --- Printer ---
    def capabilities(self) -> PrinterCapabilities:
        return self._caps

    def snapshot(self) -> PrinterSnapshot:
        self._tick_temps()
        return PrinterSnapshot(self._session, self._seq, self._active,
                               {h: (h == self._active) for h in self._heads},
                               {h: (t[0], t[1]) for h, t in self._temps.items()}, dict(self._sensors))

    def select_head(self, head: str, op_id: str) -> OpResult:
        if self._pop_fail("select_head"):
            self._later(0.1, lambda: self._emit(EventKind.ACTION_FAILED, op_id, {"op": "select_head"}))
            return OpResult(True, op_id)
        def done():
            self._active = head
            self._emit(EventKind.HEAD_SELECTED, op_id, {"head": head})
        self._later(self._select_s, done)
        return OpResult(True, op_id)

    def set_temp(self, head: str, target: float, op_id: str) -> OpResult:
        self._tick_temps()
        cur = self._temps[head][0]
        self._temps[head][1] = target
        self._heat_start[head] = (self._clock.now(), cur)
        secs = abs(target - cur) / self._rate
        def ready():
            if self._temps[head][1] == target:
                self._temps[head][0] = target
                self._emit(EventKind.HEATER_READY, op_id, {"head": head, "target": target})
        self._later(secs, ready)
        return OpResult(True, op_id)

    def park(self, head: str, op_id: str) -> OpResult:
        return self._action("park", head, op_id)

    def unload_prep(self, head: str, material: str, op_id: str) -> OpResult:
        return self._action("unload_prep", head, op_id)

    def finish_load(self, head: str, purge_mm3: float, op_id: str) -> OpResult:
        return self._action("finish_load", head, op_id)

    def subscribe(self, callback: Callable[[Event], None]) -> None:
        self._subs.append(callback)

    # --- internals ---
    def _action(self, name: str, head: str, op_id: str) -> OpResult:
        failed = self._pop_fail(name)
        kind = EventKind.ACTION_FAILED if failed else EventKind.ACTION_DONE
        self._later(1.0, lambda: self._emit(kind, op_id, {"op": name, "head": head}))
        return OpResult(True, op_id)

    def _pop_fail(self, name: str) -> bool:
        if name in self._fail_next:
            self._fail_next.discard(name)
            return True
        return False

    def _tick_temps(self) -> None:
        for h, (t0, c0) in list(self._heat_start.items()):
            target = self._temps[h][1]
            elapsed = self._clock.now() - t0
            step = min(abs(target - c0), elapsed * self._rate)
            self._temps[h][0] = c0 + step if target >= c0 else c0 - step

    def _later(self, secs: float, fn: Callable[[], None]) -> None:
        self._clock.schedule(self._clock.now() + secs, fn)

    def _emit(self, kind: str, op_id: Optional[str], data: Dict) -> None:
        self._seq += 1
        ev = Event(kind, "printer", self._session, self._seq, op_id, data)
        for cb in list(self._subs):
            cb(ev)
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `python -m pytest tests/emulator/test_sims.py -v`
Expected: 6 passed

- [ ] **Step 5: Commit**

```bash
git add openace/interfaces/types.py tests/emulator
git commit -m "test: in-process ACE unit and printer simulators with a controllable clock"
```

---

### Task 12: Scheduler abstraction and reservations

**Files:**
- Create: `openace/coordinator/scheduler.py`, `openace/coordinator/reservations.py`
- Test: `tests/coordinator/test_scheduler.py`, `tests/coordinator/test_reservations.py`

**Interfaces:**
- Produces (`scheduler.py`):
  - `class Clock(Protocol)`: `now() -> float`, `schedule(at: float, fn: Callable[[], None]) -> None` (the test `FakeClock` satisfies it; phase 2 wraps Klipper's reactor).
  - `class Waiter`: created by `Scheduler.wait_for(predicate: Callable[[Event], bool], timeout_s: float, op_id: str) -> Waiter`; `Waiter.result: Optional[str]` is `None` while pending, then `"event"`, `"timeout"`, or `"cancelled"`; `Waiter.event: Optional[Event]`; `Waiter.cancel()`.
  - `class Scheduler(clock: Clock)`: `deliver(ev: Event)` (called by subscriptions; resolves the first matching pending waiter, ignores others), `wait_for(...)` as above, `cancel_all(reason)`. Deterministic: a waiter created after an event was delivered does not see that event (the coordinator must check a snapshot first, per spec).
- Produces (`reservations.py`):
  - `class Reservations`: `acquire(keys: Iterable[str], op_id: str) -> bool` (all-or-nothing; keys like `"head:h0"`, `"unit:ace0"`, `"unit:ace0:slot:2"`, `"printer:motion"`), `release(op_id: str)`, `holder(key) -> Optional[str]`, `held_by(op_id) -> List[str]`.
  - `unit_keys(unit_id, slot, caps: UnitCapabilities) -> List[str]`: returns `["unit:<u>"]` when `not caps.concurrent_slots` (serialize the whole unit) else `["unit:<u>:slot:<s>"]`.

- [ ] **Step 1: Write the failing tests**

```python
# tests/coordinator/test_scheduler.py
from openace.interfaces.types import Event, EventKind
from openace.coordinator.scheduler import Scheduler
from tests.emulator.clock import FakeClock


def ev(kind, op_id=None, seq=1, session=1, **data):
    return Event(kind, "ace0", session, seq, op_id, data)


def test_wait_resolves_on_matching_event():
    clock = FakeClock(); s = Scheduler(clock)
    w = s.wait_for(lambda e: e.kind == EventKind.MOTION_DONE and e.op_id == "op1", 5.0, "op1")
    s.deliver(ev(EventKind.SLOT_INSERTED))
    assert w.result is None
    s.deliver(ev(EventKind.MOTION_DONE, op_id="op1", seq=2))
    assert w.result == "event" and w.event.seq == 2


def test_wait_times_out_on_clock():
    clock = FakeClock(); s = Scheduler(clock)
    w = s.wait_for(lambda e: False, 3.0, "op1")
    clock.advance(2.9)
    assert w.result is None
    clock.advance(0.2)
    assert w.result == "timeout"


def test_event_before_wait_is_not_seen():
    clock = FakeClock(); s = Scheduler(clock)
    s.deliver(ev(EventKind.MOTION_DONE, op_id="op1"))
    w = s.wait_for(lambda e: e.op_id == "op1", 1.0, "op1")
    assert w.result is None


def test_cancel_all():
    clock = FakeClock(); s = Scheduler(clock)
    w = s.wait_for(lambda e: True, 10.0, "op1")
    s.cancel_all("print cancelled")
    assert w.result == "cancelled"
    s.deliver(ev(EventKind.MOTION_DONE, op_id="op1"))
    assert w.event is None
```

```python
# tests/coordinator/test_reservations.py
from openace.interfaces.types import UnitCapabilities
from openace.coordinator.reservations import Reservations, unit_keys


def test_all_or_nothing_acquire_and_release():
    r = Reservations()
    assert r.acquire(["head:h0", "unit:ace0"], "op1")
    assert not r.acquire(["head:h1", "unit:ace0"], "op2")   # unit busy -> nothing taken
    assert r.holder("head:h1") is None
    r.release("op1")
    assert r.acquire(["head:h1", "unit:ace0"], "op2")
    assert r.held_by("op2") == ["head:h1", "unit:ace0"]


def test_unit_keys_follow_capabilities():
    serial = UnitCapabilities(True, True, True, 3000, 120.0, concurrent_slots=False, stop_survives_disconnect=False, assist_device_bounded=True)
    conc = UnitCapabilities(True, True, True, 3000, 120.0, concurrent_slots=True, stop_survives_disconnect=False, assist_device_bounded=True)
    assert unit_keys("ace0", 2, serial) == ["unit:ace0"]
    assert unit_keys("ace0", 2, conc) == ["unit:ace0:slot:2"]
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python -m pytest tests/coordinator/test_scheduler.py tests/coordinator/test_reservations.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'openace.coordinator.scheduler'`

- [ ] **Step 3: Write minimal implementation**

```python
# openace/coordinator/scheduler.py
"""Event waiting with deadlines on top of an injectable clock (FakeClock in tests, reactor in Klipper)."""
from typing import Callable, List, Optional, Protocol

from ..interfaces.types import Event


class Clock(Protocol):
    def now(self) -> float: ...
    def schedule(self, at: float, fn: Callable[[], None]) -> None: ...


class Waiter:
    def __init__(self, predicate: Callable[[Event], bool], op_id: str) -> None:
        self.predicate = predicate
        self.op_id = op_id
        self.result = None  # type: Optional[str]
        self.event = None   # type: Optional[Event]

    def _settle(self, result: str, event: Optional[Event] = None) -> None:
        if self.result is None:
            self.result = result
            self.event = event

    def cancel(self) -> None:
        self._settle("cancelled")


class Scheduler:
    def __init__(self, clock: Clock) -> None:
        self.clock = clock
        self._waiters = []  # type: List[Waiter]

    def wait_for(self, predicate: Callable[[Event], bool], timeout_s: float, op_id: str) -> Waiter:
        w = Waiter(predicate, op_id)
        self._waiters.append(w)
        self.clock.schedule(self.clock.now() + timeout_s, lambda: self._timeout(w))
        return w

    def deliver(self, ev: Event) -> None:
        for w in list(self._waiters):
            if w.result is None and w.predicate(ev):
                w._settle("event", ev)
                self._waiters.remove(w)
                return

    def cancel_all(self, reason: str) -> None:
        for w in list(self._waiters):
            w.cancel()
        self._waiters.clear()

    def _timeout(self, w: Waiter) -> None:
        if w.result is None:
            w._settle("timeout")
            if w in self._waiters:
                self._waiters.remove(w)
```

```python
# openace/coordinator/reservations.py
"""All-or-nothing resource reservations keyed by head, unit, slot, and printer motion."""
from typing import Dict, Iterable, List, Optional

from ..interfaces.types import UnitCapabilities


class Reservations:
    def __init__(self) -> None:
        self._held = {}  # type: Dict[str, str]

    def acquire(self, keys: Iterable[str], op_id: str) -> bool:
        keys = list(keys)
        for k in keys:
            if self._held.get(k) not in (None, op_id):
                return False
        for k in keys:
            self._held[k] = op_id
        return True

    def release(self, op_id: str) -> None:
        for k in [k for k, o in self._held.items() if o == op_id]:
            del self._held[k]

    def holder(self, key: str) -> Optional[str]:
        return self._held.get(key)

    def held_by(self, op_id: str) -> List[str]:
        return sorted(k for k, o in self._held.items() if o == op_id)


def unit_keys(unit_id: str, slot: int, caps: UnitCapabilities) -> List[str]:
    if caps.concurrent_slots:
        return ["unit:%s:slot:%d" % (unit_id, slot)]
    return ["unit:%s" % unit_id]
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `python -m pytest tests/coordinator/test_scheduler.py tests/coordinator/test_reservations.py -v`
Expected: 6 passed

- [ ] **Step 5: Commit**

```bash
git add openace/coordinator/scheduler.py openace/coordinator/reservations.py tests/coordinator
git commit -m "feat(coordinator): event waiter with deadlines and all-or-nothing reservations"
```

---

### Task 13: Coordinator select flow (happy paths)

**Files:**
- Create: `openace/coordinator/select.py`, `tests/conftest.py` (replace)
- Test: `tests/coordinator/test_select.py`

**Interfaces:**
- Consumes: everything above.
- Produces:
  - `CoordinatorConfig(temp_tolerance: int = 10, max_temp: float = 300.0, feed_to_sensor_mm: int = 1200, feed_timeout_s: float = 60.0, retract_mm: int = 900, retract_timeout_s: float = 60.0, sensorless_load_mm: Dict[str, int] = {}, select_timeout_s: float = 60.0, heat_timeout_s: float = 300.0, action_timeout_s: float = 120.0, assist_max_s: float = 180.0, pump: Callable[[], None])`.
  - `Coordinator(topology, default_map, loaded: LoadedRegistry, identities, units: Dict[str, FilamentUnit], printer: Printer, clock, config)` with `set_job(job, expectations)`, `clear_job()`, `select_tool(tool) -> Outcome`, `preheat(tool, target) -> Outcome`, `current_tool`, `active_head`.
  - `Outcome(ok: bool, stage: str, reason: str, op_id: str)`; `stage` in `resolve, validate, reserve, heat, select_head, park, unload, feed, finish_load, ready, done`.
  - **Operation ids:** one base id per `select_tool` call (`select-<n>`), and one sub-id per phase (`select-<n>:heat`, `:select`, `:park`, `:unload_prep`, `:retract`, `:feed`, `:finish`). Every hardware call receives the sub-id; every waiter predicate matches `op_id`, `source`, and the session captured from a snapshot **before** the call. **Waiters are registered before the command is issued** so a synchronous callback cannot be lost.
  - **Reservations are acquired first**, before heating or selection: `head:<d.head>`, `printer:motion`, `unit_keys(new)` and, if the head currently holds a different ACE slot, `unit_keys(old)` — all-or-nothing; failure → `Outcome(False, "reserve", ...)`. Released only on success or on a confirmed-stopped abort (Task 14).
  - **Temperatures:** three distinct targets: `unload_temp` = the currently loaded identity's `nozzle_temp` (fallback: expectation of the current tool, else the new target); `load_temp` = the new tool's expectation temp, else the destination identity's `nozzle_temp`; the **final readiness wait at `load_temp` happens on every selection** (already-loaded, direct, and after a change), and is a `ready` stage failure if it times out.
  - **Direct heads:** with a toolhead sensor: sensor `False` → fail `feed` ("no filament on direct head h2"); sensor `True` → `loaded(Destination(h), identity, TOOLHEAD_SENSOR)`; without a sensor: state must already be `loaded` (from `OPENACE_SET_FILAMENT`/recovery), else fail.
  - **Unknown state on an ACE head** before a change → fail `unload` requiring `OPENACE_RECOVER`; never guess.
  - The flow blocks by pumping: `_wait` loops `config.pump()` until the waiter settles (tests: `clock.advance(0.05)`; phase 2: reactor pause).
  - Snapshot reconciliation before each wait: if the printer snapshot already shows the head active / heater within 1 °C, skip that wait.
  - `preheat`: refuses when `active_head is None` ("no active head known"), when `target > max_temp`, when expectations for `tool` fail validation (declared jobs), when the destination head is reserved by another operation, or when `printer.set_temp` returns `ok=False`; same-head → no change; docked-heating capability required. Preheat targets are recorded in `self.preheated[head]` and cleared by `clear_job()`.

- [ ] **Step 1: Write the shared fixtures and failing tests**

```python
# tests/conftest.py
import pytest
from openace.interfaces.types import HeadCapabilities, PrinterCapabilities, UnitCapabilities
from openace.model.topology import Head, Unit, Destination, Topology
from openace.model.maps import DefaultToolMap
from openace.model.loaded import Evidence, FilamentIdentity, HeadLoad, LoadedRegistry
from openace.model.expectations import ExpectationSet
from openace.coordinator.select import Coordinator, CoordinatorConfig
from tests.emulator.clock import FakeClock
from tests.emulator.unit_sim import UnitSim
from tests.emulator.printer_sim import PrinterSim

UCAPS = UnitCapabilities(feed_assist=True, rfid=True, dryer=True, max_feed_mm=3000, max_feed_s=120.0,
                         concurrent_slots=False, stop_survives_disconnect=False, assist_device_bounded=True)


def build_rig(second_unit=False):
    """h0<-ace0:0,1; h1<-ace0:2,3 (plus ace1:0 when second_unit); h2 direct. Heads start VERIFIED EMPTY."""
    clock = FakeClock()
    units = {"ace0": Unit("ace0", "ace2", "usb_serial:X")}
    if second_unit:
        units["ace1"] = Unit("ace1", "ace", "usb_path:1-1.4")
    topo = Topology({"h0": Head("h0", "extruder", "ace", "s0"), "h1": Head("h1", "extruder1", "ace", "s1"),
                     "h2": Head("h2", "extruder2", "direct", "s2")}, units)
    topo.wire("h0", "ace0", [0, 1]); topo.wire("h1", "ace0", [2, 3])
    if second_unit:
        topo.wire("h1", "ace1", [0])
    default = DefaultToolMap(); default.regenerate(topo, "head_major")  # T0,T1=h0; T2,T3=h1(ace0); [T4=h1(ace1)]; last=h2
    identities = {"ace0:%d" % i: FilamentIdentity("PLA", "#%02X0000" % (40 * i), 210, 60) for i in range(4)}
    if second_unit:
        identities["ace1:0"] = FilamentIdentity("PETG", "#00FF00", 240, 80)
    identities["h2"] = FilamentIdentity("ABS", "#101010", 250, 100)
    loaded = LoadedRegistry(["h0", "h1", "h2"])
    loaded.set("h0", HeadLoad.empty(Evidence.TOOLHEAD_SENSOR))
    loaded.set("h1", HeadLoad.empty(Evidence.TOOLHEAD_SENSOR))
    pcaps = PrinterCapabilities({h: HeadCapabilities(True, True, True, 0.4) for h in ("h0", "h1", "h2")})
    printer = PrinterSim(clock, pcaps, ["h0", "h1", "h2"], heat_rate_c_s=100.0, select_s=2.0)
    printer.set_sensor("h2", True)                      # direct head has filament
    sims = {}
    for uid, u in units.items():
        sim = UnitSim(uid, clock, UCAPS, feed_rate_mm_s=100.0)
        for slot in range(u.slots):
            key = "%s:%d" % (uid, slot)
            if key in identities:
                sim.insert(slot, identities[key])
                sim.filament_reaches_head_at_mm[slot] = 300
        sims[uid] = sim
    sims["ace0"].link_printer(printer, {0: "h0", 1: "h0", 2: "h1", 3: "h1"})
    if second_unit:
        sims["ace1"].link_printer(printer, {0: "h1"})
    cfg = CoordinatorConfig(pump=lambda: clock.advance(0.05))
    coord = Coordinator(topo, default, loaded, identities, sims, printer, clock, cfg)
    coord.set_job(None, ExpectationSet())
    return dict(clock=clock, topo=topo, default=default, identities=identities, loaded=loaded,
                printer=printer, unit=sims["ace0"], units=sims, coord=coord)


@pytest.fixture
def rig():
    return build_rig()


@pytest.fixture
def rig2():
    return build_rig(second_unit=True)
```

```python
# tests/coordinator/test_select.py
from openace.model.topology import Destination
from openace.model.loaded import Evidence, HeadLoad
from openace.model.maps import JobMap
from openace.model.expectations import ExpectationSet, ToolExpectation


def test_first_selection_loads_slot_via_sensor(rig):
    out = rig["coord"].select_tool(0)
    assert out.ok, out.reason
    load = rig["loaded"].get("h0")
    assert load.state == "loaded" and load.destination == Destination("h0", "ace0", 0)
    assert load.evidence is Evidence.BOTH and load.verified
    assert rig["printer"].snapshot().active_head == "h0"
    assert rig["unit"].snapshot().slots[0].motion == "idle"
    assert rig["coord"].reservations.held_by(out.op_id) == []


def test_reselecting_same_tool_waits_for_readiness_but_moves_nothing(rig):
    rig["coord"].select_tool(0)
    rig["printer"].set_temp("h0", 230.0, "external")       # someone changed the temperature
    rig["clock"].advance(1.0)
    seq_before = rig["unit"].snapshot().seq
    out = rig["coord"].select_tool(0)
    assert out.ok and out.stage == "done"
    assert rig["unit"].snapshot().seq == seq_before          # no unit motion
    cur, tgt = rig["printer"].snapshot().temps["h0"]
    assert tgt == 210 and abs(cur - 210) < 1.0               # back at the tool's temperature before "done"


def test_same_head_swap_unloads_at_old_temp_then_loads(rig):
    rig["identities"]["ace0:1"] = rig["identities"]["ace0:1"].__class__("PETG", "#00FF00", 240, 80)
    rig["coord"].select_tool(0)
    seen = []
    rig["printer"].subscribe(lambda e: seen.append((e.kind, e.op_id, e.data.get("op"), dict(rig["printer"].snapshot().temps))))
    out = rig["coord"].select_tool(1)     # T1 -> h0<-ace0:1 (PETG 240)
    assert out.ok, out.reason
    unload = [x for x in seen if x[2] == "unload_prep"][0]
    assert abs(unload[3]["h0"][0] - 210) < 1.0                # unload happened at PLA temperature
    assert rig["loaded"].get("h0").destination == Destination("h0", "ace0", 1)
    assert abs(rig["printer"].snapshot().temps["h0"][0] - 240) < 1.0


def test_cross_head_change_selects_head_and_loads(rig):
    rig["coord"].select_tool(0)
    out = rig["coord"].select_tool(2)
    assert out.ok, out.reason
    assert rig["printer"].snapshot().active_head == "h1"
    assert rig["loaded"].get("h0").state == "loaded"
    assert rig["loaded"].get("h1").destination == Destination("h1", "ace0", 2)


def test_swap_between_units_on_one_head_retracts_from_old_unit(rig2):
    coord, loaded = rig2["coord"], rig2["loaded"]
    assert coord.select_tool(2).ok                      # h1 <- ace0:2
    out = coord.select_tool(4)                           # h1 <- ace1:0 (PETG)
    assert out.ok, out.reason
    assert loaded.get("h1").destination == Destination("h1", "ace1", 0)
    assert rig2["units"]["ace0"].snapshot().slots[2].motion == "idle"
    assert any(c[0] == "retract" and c[1] == 2 for c in rig2["units"]["ace0"].calls)   # old unit retracted
    assert any(c[0] == "feed" and c[1] == 0 for c in rig2["units"]["ace1"].calls)      # new unit fed
    assert coord.reservations.held_by(out.op_id) == []


def test_direct_head_requires_sensor_evidence(rig):
    out = rig["coord"].select_tool(4)                      # single-unit rig: T4 = h2 (direct)
    assert out.ok and rig["printer"].snapshot().active_head == "h2"
    assert rig["loaded"].get("h2").evidence is Evidence.TOOLHEAD_SENSOR
    rig["printer"].set_sensor("h2", False)
    out = rig["coord"].select_tool(4)
    assert not out.ok and out.stage == "feed" and "no filament on direct head" in out.reason


def test_job_map_collapses_two_tools_onto_one_destination(rig):
    job = JobMap.from_pairs([[0, 3], [1, 3]], rig["default"])
    rig["coord"].set_job(job, ExpectationSet())
    assert rig["coord"].select_tool(0).ok
    assert rig["coord"].select_tool(1).ok
    assert rig["loaded"].get("h1").destination == Destination("h1", "ace0", 3)


def test_unassigned_tool_fails_at_resolve(rig):
    out = rig["coord"].select_tool(9)
    assert not out.ok and out.stage == "resolve" and "T9" in out.reason


def test_validation_rejects_material_mismatch(rig):
    exps = ExpectationSet(); exps.reset(declared=True)
    exps.set(ToolExpectation(0, material="PETG", temp=230, nozzle=0.4))
    rig["coord"].set_job(None, exps)
    out = rig["coord"].select_tool(0)
    assert not out.ok and out.stage == "validate" and "material" in out.reason


def test_unknown_head_state_requires_recovery(rig):
    rig["loaded"].mark_unknown("h0")
    out = rig["coord"].select_tool(0)
    assert not out.ok and out.stage == "unload" and "OPENACE_RECOVER" in out.reason


def test_reservation_conflict_fails_before_any_action(rig):
    coord = rig["coord"]
    assert coord.reservations.acquire(["unit:ace0"], "other-op")
    seq_before = rig["unit"].snapshot().seq
    out = coord.select_tool(0)
    assert not out.ok and out.stage == "reserve"
    assert rig["unit"].snapshot().seq == seq_before and rig["printer"].snapshot().temps["h0"][1] == 0.0


def test_heating_overlaps_with_load(rig):
    exps = ExpectationSet(); exps.reset(declared=True)
    exps.set(ToolExpectation(0, material="PLA", temp=210, nozzle=0.4))
    rig["coord"].set_job(None, exps)
    t0 = rig["clock"].now()
    assert rig["coord"].select_tool(0).ok
    # heat 25->210 @100 C/s = 1.85 s overlaps select 2 s; park 1 s; feed 300 mm @100 = 3 s; finish 1 s => ~7 s.
    assert rig["clock"].now() - t0 < 8.5


def test_preheat_rules(rig):
    coord, printer = rig["coord"], rig["printer"]
    out = coord.preheat(2, 215)
    assert out.ok and "skipped" in out.reason and printer.snapshot().temps["h1"][1] == 0.0   # no active head: skip
    coord.select_tool(0)
    assert coord.preheat(2, 215).ok and printer.snapshot().temps["h1"][1] == 215
    out = coord.preheat(1, 215)
    assert out.ok and "skipped" in out.reason and printer.snapshot().temps["h0"][1] == 210      # same head: unchanged
    assert not coord.preheat(2, 9999).ok                   # above max_temp -> error
    assert not coord.preheat(2, float("nan")).ok           # non-finite -> error
    assert not coord.preheat(2, 260).ok                    # 50 C from the slot's PLA identity -> error
    assert coord.reservations.acquire(["head:h1"], "busy")
    out = coord.preheat(3, 215)
    assert out.ok and "skipped" in out.reason              # reserved head: skip, not error
    coord.clear_job()
    assert coord.preheated == {}
```

Default-map layout reminder: single-unit rig T0,T1 → h0; T2,T3 → h1; T4 → h2 (direct). Two-unit rig (`rig2`): T4 = h1<-ace1:0 and T5 = h2.

- [ ] **Step 2: Run tests to verify they fail**

Run: `python -m pytest tests/coordinator/test_select.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'openace.coordinator.select'`

- [ ] **Step 3: Write minimal implementation**

```python
# openace/coordinator/select.py
"""The OPENACE_SELECT flow (spec section 2). Reserve first, arm waiters before commands, correlate
events by source/session/freshness, distinct unload/load temperatures, final readiness on every
selection, confirmed stops, no guessing."""
import itertools
import math
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional

from ..interfaces.filament_unit import FilamentUnit
from ..interfaces.printer import Printer
from ..interfaces.types import Event, EventKind
from ..model.expectations import ExpectationSet, validate
from ..model.lane_data import identity_key
from ..model.loaded import Evidence, FilamentIdentity, HeadLoad, LoadedRegistry
from ..model.maps import DefaultToolMap, JobMap, resolve
from ..model.topology import Destination, Topology
from .recovery import RecoveryMixin
from .reservations import Reservations, unit_keys
from .scheduler import Clock, Scheduler, Waiter


@dataclass
class CoordinatorConfig:
    temp_tolerance: int = 10
    max_temp: float = 300.0
    feed_to_sensor_mm: int = 1200
    feed_timeout_s: float = 60.0
    retract_mm: int = 900
    retract_timeout_s: float = 60.0
    sensorless_load_mm: Dict[str, int] = field(default_factory=dict)
    select_timeout_s: float = 60.0
    heat_timeout_s: float = 300.0
    action_timeout_s: float = 120.0
    stop_confirm_s: float = 3.0
    assist_max_s: float = 180.0
    pump: Callable[[], None] = lambda: None


@dataclass(frozen=True)
class Outcome:
    ok: bool
    stage: str
    reason: str
    op_id: str


class Coordinator(RecoveryMixin):
    def __init__(self, topology: Topology, default_map: DefaultToolMap, loaded: LoadedRegistry,
                 identities: Dict[str, FilamentIdentity], units: Dict[str, FilamentUnit],
                 printer: Printer, clock: Clock, config: CoordinatorConfig) -> None:
        self.topology = topology
        self.default_map = default_map
        self.loaded = loaded
        self.identities = identities
        self.units = units
        self.printer = printer
        self.clock = clock
        self.config = config
        self.scheduler = Scheduler(clock)
        self.reservations = Reservations()
        self.job = None  # type: Optional[JobMap]
        self.expectations = ExpectationSet()
        self.current_tool = None  # type: Optional[int]
        self.preheated = {}  # type: Dict[str, float]
        self._ids = itertools.count(1)
        self._init_recovery()
        printer.subscribe(self.scheduler.deliver)
        for u in units.values():
            u.subscribe(self.scheduler.deliver)
            u.subscribe(self.on_unit_event)

    # ----- job -----
    def set_job(self, job: Optional[JobMap], expectations: ExpectationSet) -> None:
        self.job = job
        self.expectations = expectations

    def clear_job(self) -> None:
        self.job = None
        self.expectations = ExpectationSet()
        self.preheated = {}

    @property
    def active_head(self) -> Optional[str]:
        return self.printer.snapshot().active_head

    # ----- preheat (spec: speculative; skips are ok=True with a reason, errors are ok=False) -----
    def preheat(self, tool: int, target: float) -> Outcome:
        op = self._op("preheat")
        d = resolve(tool, self.job, self.default_map)
        if d is None:
            return Outcome(False, "resolve", "T%d is unassigned" % tool, op)
        if not isinstance(target, (int, float)) or not math.isfinite(target) or target < 0 or target > self.config.max_temp:
            return Outcome(False, "heat", "target %r outside 0..%.0f" % (target, self.config.max_temp), op)
        ident = self.identities.get(identity_key(d))
        v = validate(tool, self.expectations, ident, self.printer.capabilities().heads[d.head].nozzle, self.config.temp_tolerance)
        if not v.ok:
            return Outcome(False, "validate", v.reason, op)
        if ident is not None and ident.nozzle_temp and abs(target - ident.nozzle_temp) > self.config.temp_tolerance:
            return Outcome(False, "validate", "preheat target %.0f is outside %d of %s's %d" % (target, self.config.temp_tolerance, d, ident.nozzle_temp), op)
        active = self.active_head
        if active is None:
            return Outcome(True, "done", "skipped: no active head known", op)
        if d.head == active:
            return Outcome(True, "done", "skipped: same head; active temperature unchanged", op)
        if not self.printer.capabilities().heads[d.head].heat_while_docked:
            return Outcome(True, "done", "skipped: head %s cannot heat while docked" % d.head, op)
        holder = self.reservations.holder("head:%s" % d.head)
        if holder is not None:
            return Outcome(True, "done", "skipped: head %s busy with %s" % (d.head, holder), op)
        r = self.printer.set_temp(d.head, float(target), op)
        if not r.ok:
            return Outcome(False, "heat", "set_temp rejected: %s" % r.reason, op)
        self.preheated[d.head] = float(target)
        return Outcome(True, "done", "", op)

    # ----- select -----
    def select_tool(self, tool: int) -> Outcome:
        op = self._op("select")
        d = resolve(tool, self.job, self.default_map)
        if d is None:
            return Outcome(False, "resolve", "T%d is unassigned; run OPENACE_MAP_TOOL" % tool, op)
        ident = self.identities.get(identity_key(d))
        caps = self.printer.capabilities().heads[d.head]
        v = validate(tool, self.expectations, ident, caps.nozzle, self.config.temp_tolerance)
        if not v.ok:
            return Outcome(False, "validate", v.reason, op)
        load = self.loaded.get(d.head)
        needs_change = (not d.is_direct) and not (load.state == "loaded" and load.destination == d and load.verified)
        old = load.destination if (needs_change and load.state == "loaded" and load.destination and not load.destination.is_direct) else None
        keys = ["head:%s" % d.head, "printer:motion"]
        if not d.is_direct:
            keys += unit_keys(d.unit, d.slot, self.units[d.unit].capabilities())
        if old is not None:
            keys += unit_keys(old.unit, old.slot, self.units[old.unit].capabilities())
        if not self.reservations.acquire(keys, op):
            busy = [k for k in keys if self.reservations.holder(k) not in (None, op)]
            return Outcome(False, "reserve", "resources busy: %s" % busy, op)
        self._begin_op(op, d.head)
        try:
            exp = self.expectations.get(tool)
            load_temp = float(exp.temp) if exp and exp.temp else float(ident.nozzle_temp if ident else 0.0)
            if load_temp and (not needs_change or old is None):
                r = self.printer.set_temp(d.head, load_temp, op + ":heat")
                if not r.ok:
                    return self._fail("heat", "set_temp rejected: %s" % r.reason, op, d.head)
            if self.active_head != d.head:
                if not self._printer_event(EventKind.HEAD_SELECTED, op + ":select", self.config.select_timeout_s,
                                           lambda sub: self.printer.select_head(d.head, sub),
                                           verify=lambda: self.printer.snapshot().active_head == d.head):
                    return self._fail("select_head", "head %s selection failed" % d.head, op, d.head)
            if needs_change:
                out = self._change_filament(tool, d, ident, load, old, load_temp, op)
                if not out.ok:
                    return out
            elif d.is_direct:
                out = self._confirm_direct(d, ident, op)
                if not out.ok:
                    return out
            if load_temp and not self._heater_ready(d.head, load_temp, op + ":ready"):
                return self._fail("ready", "head %s did not reach %.0f" % (d.head, load_temp), op, d.head)
            self.current_tool = tool
            self._end_op(op)
            self.reservations.release(op)
            return Outcome(True, "done", "", op)
        except Exception:
            self.abort(op, "internal error during select", d.head)
            raise

    # ----- phases -----
    def _confirm_direct(self, d: Destination, ident: Optional[FilamentIdentity], op: str) -> Outcome:
        caps = self.printer.capabilities().heads[d.head]
        load = self.loaded.get(d.head)
        if caps.toolhead_sensor:
            present = self.printer.snapshot().sensors.get(d.head)
            if present is not True:
                return self._fail("feed", "no filament on direct head %s (sensor %s)" % (d.head, present), op, d.head)
            self.loaded.set(d.head, HeadLoad.loaded(d, ident or FilamentIdentity(), Evidence.TOOLHEAD_SENSOR))
            return Outcome(True, "done", "", op)
        # sensorless direct head: only evidence established in THIS session is accepted (never PERSISTED)
        if load.state == "loaded" and load.destination == d and load.verified:
            return Outcome(True, "done", "", op)
        return self._fail("feed", "direct head %s has no sensor and no verified load this session; run OPENACE_RECOVER HEAD=%s CONFIRM=1" % (d.head, d.head), op, d.head)

    def _change_filament(self, tool: int, d: Destination, ident: Optional[FilamentIdentity], load: HeadLoad,
                         old: Optional[Destination], load_temp: float, op: str) -> Outcome:
        unit = self.units[d.unit]
        if load.state == "unknown":
            return self._fail("unload", "head %s loaded state unknown; run OPENACE_RECOVER" % d.head, op, d.head)
        if not self._action("park", d.head, op, lambda sub: self.printer.park(d.head, sub)):
            return self._fail("park", "park did not complete", op, d.head)
        if old is not None:
            unload_temp = float(load.identity.nozzle_temp) if load.identity and load.identity.nozzle_temp else load_temp
            if not self._heater_ready(d.head, unload_temp, op + ":unload_heat"):
                return self._fail("unload", "head %s did not reach unload temperature %.0f" % (d.head, unload_temp), op, d.head)
            mat = load.identity.material if load.identity else ""
            if not self._action("unload_prep", d.head, op, lambda sub: self.printer.unload_prep(d.head, mat, sub)):
                return self._fail("unload", "unload prep failed", op, d.head)
            old_unit = self.units[old.unit]
            self._track_slot(op, old.unit, old.slot)
            if not self._motion(old_unit, old.slot, op + ":retract",
                                lambda sub: old_unit.retract(old.slot, self.config.retract_mm, self.config.retract_timeout_s, sub),
                                self.config.retract_timeout_s + 1):
                return self._fail("unload", "retract of %s failed: %s" % (old, self.last_motion_reason), op, d.head)
            self.loaded.set(d.head, HeadLoad.empty(Evidence.ACE_ONLY))
        if load_temp:
            r = self.printer.set_temp(d.head, load_temp, op + ":heat")
            if not r.ok:
                return self._fail("heat", "set_temp rejected: %s" % r.reason, op, d.head)
        caps = self.printer.capabilities().heads[d.head]
        self._track_slot(op, d.unit, d.slot)
        if caps.toolhead_sensor:
            psnap = self.printer.snapshot()
            if psnap.sensors.get(d.head):
                return self._fail("feed", "head %s sensor already triggered with no known filament" % d.head, op, d.head)
            psess, pseq = psnap.session, psnap.seq
            usess = unit.snapshot().session
            sub = op + ":feed"
            w = self._arm(lambda e: (e.source == "printer" and e.session == psess and e.seq > pseq
                                     and e.kind == EventKind.SENSOR_CHANGED and e.data.get("head") == d.head and e.data.get("present"))
                          or (e.source == d.unit and e.session == usess and e.kind in (EventKind.MOTION_DONE, EventKind.MOTION_FAULT) and e.op_id == sub),
                          self.config.feed_timeout_s + 1, op)
            r = unit.feed(d.slot, self.config.feed_to_sensor_mm, self.config.feed_timeout_s, sub)
            if not r.ok:
                w.cancel()
                return self._fail("feed", "feed rejected: %s" % r.reason, op, d.head)
            self._settle(w)
            sensor_now = self.printer.snapshot().sensors.get(d.head)
            if w.result != "event" or w.event.kind != EventKind.SENSOR_CHANGED or sensor_now is not True:
                why = (w.event.kind + ("(%s)" % w.event.data.get("reason") if w.event.data.get("reason") else "")) if w.event else w.result
                return self._fail("feed", "feed of %s ended (%s) before the toolhead sensor saw filament" % (d, why), op, d.head)
            if not self._confirmed_stop(unit, d.slot, sub + ":stop"):
                return self._fail("feed", "could not confirm %s stopped" % d, op, d.head)
            evidence = Evidence.BOTH
        else:
            mm = self.config.sensorless_load_mm.get(d.head)
            if not mm:
                return self._fail("feed", "head %s has no sensor and no sensorless_load_mm" % d.head, op, d.head)
            if not self._motion(unit, d.slot, op + ":feed", lambda sub: unit.feed(d.slot, mm, self.config.feed_timeout_s, sub),
                                self.config.feed_timeout_s + 1):
                return self._fail("feed", "length-based feed of %s failed: %s" % (d, self.last_motion_reason), op, d.head)
            evidence = Evidence.LENGTH_ONLY
        if load_temp and not self._heater_ready(d.head, load_temp, op + ":load_heat"):
            return self._fail("heat", "head %s did not reach %.0f before purge" % (d.head, load_temp), op, d.head)
        ucaps = unit.capabilities()
        assist_on = False
        if ucaps.feed_assist and (ucaps.assist_device_bounded or ucaps.stop_survives_disconnect):
            assist_on = unit.assist(d.slot, True, op + ":assist").ok
            if assist_on:
                token = (d.unit, d.slot, op)
                self._assist_tokens[(d.unit, d.slot)] = op
                self.clock.schedule(self.clock.now() + self.config.assist_max_s, lambda: self._assist_expire(token))
        purge = self.expectations.purge_volume(self.current_tool, tool) if self.current_tool is not None else None
        ok = self._action("finish_load", d.head, op, lambda sub: self.printer.finish_load(d.head, purge or 0.0, sub))
        if assist_on:
            expired = self._assist_tokens.pop((d.unit, d.slot), None) is None   # token gone = expiry already fired
            if not expired and not self._confirmed_stop(unit, d.slot, op + ":assist_off", assist=True):
                return self._fail("finish_load", "could not confirm feed assist stopped on %s" % d, op, d.head)
            if op in self._assist_failed:
                return self._fail("finish_load", self._assist_failed[op], op, d.head)
        if not ok:
            return self._fail("finish_load", "finish_load failed", op, d.head)
        self.loaded.set(d.head, HeadLoad.loaded(d, ident or FilamentIdentity(), evidence))
        return Outcome(True, "done", "", op)

    # ----- primitives -----
    def _arm(self, predicate: Callable[[Event], bool], timeout_s: float, op: str) -> Waiter:
        return self.scheduler.wait_for(predicate, timeout_s, op)

    def _settle(self, w: Waiter) -> Waiter:
        while w.result is None:
            self.config.pump()
        return w

    def _printer_event(self, kind: str, sub: str, timeout_s: float, issue: Callable[[str], object],
                       verify: Callable[[], bool]) -> bool:
        p0 = self.printer.snapshot()
        w = self._arm(lambda e: e.source == "printer" and e.session == p0.session and e.seq > p0.seq
                      and e.kind == kind and e.op_id == sub, timeout_s, sub)
        r = issue(sub)
        if not getattr(r, "ok", False):
            w.cancel()
            return False
        self._settle(w)
        return w.result == "event" and verify()

    def _action(self, name: str, head: str, op: str, issue: Callable[[str], object]) -> bool:
        sub = op + ":" + name
        p0 = self.printer.snapshot()
        w = self._arm(lambda e: e.source == "printer" and e.session == p0.session and e.seq > p0.seq
                      and e.kind in (EventKind.ACTION_DONE, EventKind.ACTION_FAILED) and e.op_id == sub and e.data.get("op") == name,
                      self.config.action_timeout_s, op)
        r = issue(sub)
        if not getattr(r, "ok", False):
            w.cancel()
            return False
        self._settle(w)
        return w.result == "event" and w.event.kind == EventKind.ACTION_DONE

    def _motion(self, unit: FilamentUnit, slot: int, sub: str, issue: Callable[[str], object], timeout_s: float) -> bool:
        sess = unit.snapshot().session
        w = self._arm(lambda e: e.source == unit.unit_id and e.session == sess and e.op_id == sub
                      and e.kind in (EventKind.MOTION_DONE, EventKind.MOTION_FAULT), timeout_s, sub)
        r = issue(sub)
        if not getattr(r, "ok", False):
            w.cancel()
            self.last_motion_reason = r.reason if hasattr(r, "reason") else "rejected"
            return False
        self._settle(w)
        self.last_motion_reason = (w.event.data.get("reason", w.event.kind) if w.event else w.result)
        return w.result == "event" and w.event.kind == EventKind.MOTION_DONE

    def _heater_ready(self, head: str, target: float, sub: str) -> bool:
        p0 = self.printer.snapshot()
        cur, tgt = p0.temps[head]
        if abs(cur - target) < 1.0 and abs(tgt - target) < 1.0:
            return True
        w = self._arm(lambda e: e.source == "printer" and e.session == p0.session and e.seq > p0.seq
                      and e.kind == EventKind.HEATER_READY and e.data.get("head") == head
                      and abs(e.data.get("target", -1) - target) < 1.0, self.config.heat_timeout_s, sub)
        if abs(tgt - target) >= 1.0:
            if not self.printer.set_temp(head, target, sub).ok:
                w.cancel()
                return False
        self._settle(w)
        if w.result != "event":
            return False
        cur, tgt = self.printer.snapshot().temps[head]
        return abs(cur - target) < 1.0 and abs(tgt - target) < 1.0

    def _confirmed_stop(self, unit: FilamentUnit, slot: int, sub: str, assist: bool = False) -> bool:
        """Issue stop (or assist-off) and require correlated evidence it took effect: a MOTION_STOPPED event
        for this command or a demonstrably newer snapshot (seq advanced) showing the slot not moving,
        within stop_confirm_s. Otherwise record stop_pending for the unit and return False."""
        s0 = unit.snapshot()
        w = self._arm(lambda e: e.source == unit.unit_id and e.session == s0.session and e.seq > s0.seq
                      and e.kind == EventKind.MOTION_STOPPED and e.op_id == sub, self.config.stop_confirm_s, sub)
        r = unit.assist(slot, False, sub) if assist else unit.stop(slot, sub)
        if not r.ok:
            w.cancel()
            self.stop_pending[unit.unit_id] = True
            return False
        self._settle(w)
        snap = unit.snapshot()
        fresh = snap.connected and snap.session == s0.session and snap.seq > s0.seq
        if w.result == "event" or fresh:
            if not snap.slots[slot].moving:
                return True
        self.stop_pending[unit.unit_id] = True
        return False

    def _assist_expire(self, token) -> None:
        unit_id, slot, op = token
        if self._assist_tokens.get((unit_id, slot)) != op:
            return                                   # a later operation owns this slot now, or it already finished
        self._assist_tokens.pop((unit_id, slot), None)
        unit = self.units[unit_id]
        if unit.snapshot().slots[slot].motion != "assisting":
            return
        # The host bound fired: stop assist with confirmation. Unconfirmed -> the owning operation must fail.
        if not self._confirmed_stop(unit, slot, op + ":assist_expire", assist=True):
            self._assist_failed[op] = "feed assist on %s:%d did not stop within %.0fs" % (unit_id, slot, self.config.assist_max_s)
        else:
            self._assist_failed[op] = "feed assist on %s:%d exceeded its %.0fs bound and was stopped" % (unit_id, slot, self.config.assist_max_s)

    def _fail(self, stage: str, reason: str, op: str, head: str) -> Outcome:
        self.abort(op, reason, head)
        return Outcome(False, stage, reason, op)

    def _op(self, kind: str) -> str:
        return "%s-%d" % (kind, next(self._ids))
```

The `RecoveryMixin` (`abort`, `on_unit_event`, `stop_pending`, `_track_slot`, `_head_for_op`, `_init_recovery`) is defined in Task 14; for this task's tests, create `openace/coordinator/recovery.py` containing only the `RecoveryMixin` skeleton below and fill it in during Task 14:

```python
# openace/coordinator/recovery.py  (skeleton for Task 13; completed in Task 14)
from typing import Dict, List, Optional, Tuple


class RecoveryMixin:
    def _init_recovery(self) -> None:
        self.last_error = None  # type: Optional[str]
        self.last_motion_reason = ""
        self.stop_pending = {}  # type: Dict[str, bool]
        self._op_slots = {}     # type: Dict[str, List[Tuple[str, int]]]
        self._head_for_op = {}  # type: Dict[str, str]
        self._assist_tokens = {}  # type: Dict[Tuple[str, int], str]
        self._assist_failed = {}  # type: Dict[str, str]

    def _begin_op(self, op_id: str, head: str) -> None:
        self._head_for_op[op_id] = head

    def _end_op(self, op_id: str) -> None:
        self._op_slots.pop(op_id, None)
        self._head_for_op.pop(op_id, None)
        self._assist_failed.pop(op_id, None)
        for key in [k for k, o in self._assist_tokens.items() if o == op_id]:
            self._assist_tokens.pop(key, None)

    def _track_slot(self, op_id: str, unit_id: str, slot: int) -> None:
        self._op_slots.setdefault(op_id, []).append((unit_id, slot))

    def abort(self, op_id: str, reason: str, head: Optional[str] = None) -> None:
        self.last_error = reason
        if head is not None:
            self.loaded.mark_unknown(head)
        self.scheduler.cancel_all(reason)
        self._end_op(op_id)
        self.reservations.release(op_id)      # Task 14 replaces this with confirmed-stop logic

    def on_unit_event(self, ev) -> None:
        pass                                   # Task 14
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `python -m pytest tests/coordinator/test_select.py -v`
Expected: 13 passed

- [ ] **Step 5: Commit**

```bash
git add openace/coordinator/select.py openace/coordinator/recovery.py tests/conftest.py tests/coordinator/test_select.py
git commit -m "feat(coordinator): OPENACE_SELECT flow with reservations-first, distinct unload/load temperatures, final readiness"
```

---

### Task 14: Failure handling, abort, and recovery

**Files:**
- Modify: `openace/coordinator/recovery.py` (replace the Task 13 skeleton)
- Test: `tests/coordinator/test_failures.py`

**Interfaces:**
- Produces:
  - `Coordinator.abort(op_id, reason, head=None)`: marks the head `unknown`, cancels waiters, then for every `(unit, slot)` tracked for `op_id` issues `stop` and `assist(off)` **and requires confirmation**: the call returned `ok` and a fresh snapshot shows the slot `idle` (or `error`). Any slot not confirmed, or any unit disconnected, sets `stop_pending[unit] = True` and the reservation is **kept**. Reservations are released only when every involved unit is confirmed stopped.
  - `Coordinator.on_unit_event(ev)`: `CONNECTION_LOST` → `loaded.mark_unit_unknown(unit)`, cancel waiters whose predicate concerns that unit (implemented as `scheduler.cancel_all`, since an in-flight operation cannot proceed without its unit), and if that unit had an active tracked op, `stop_pending[unit] = True`; `SLOT_REMOVED` on a tracked slot → `abort(op)`; `SLOT_INSERTED` → copy RFID identity into `identities`, never load.
  - `Coordinator.recover(head=None, confirm: Optional[Destination] = None) -> RecoveryReport(ok, questions, applied)`: for each head, using **fresh** evidence only:
    - unit disconnected for the head's recorded destination → not ok, question.
    - `stop_pending[unit]` and unit connected → issue `stop` on every slot, confirm each idle via snapshot; on success clear `stop_pending` and release reservations held for that unit; otherwise not ok.
    - toolhead sensor `False` → `empty(TOOLHEAD_SENSOR)`.
    - toolhead sensor `True` and `confirm` names a destination on this head that is wired and whose slot has a spool present → `loaded(confirm, identity, TOOLHEAD_SENSOR)`; `confirm` naming a slot with no spool present → not ok, reason.
    - toolhead sensor `True` without `confirm` → keep state (persisted stays `PERSISTED`, unknown stays unknown), not ok, question naming the candidates and the exact command `OPENACE_RECOVER HEAD=<h> UNIT=<u> SLOT=<s> CONFIRM=1`.
    - no sensor → not ok, question, unless `confirm` is given (then `loaded(confirm, identity, USER_CONFIRMED)`: verified for this session only, re-demoted to `PERSISTED` on restart, and the report says no hardware evidence exists).
    - `confirm` naming a head other than the one being recovered, a destination that is not wired, a slot with no spool, or a unit that is disconnected or has an unresolved stop → not ok with an explicit reason.
  - Slot presence is never treated as evidence that the slot feeds the head.
  - **Operation registry:** `_begin_op` / `_end_op` centralize cleanup; a completed or fully resolved operation is removed from `_op_slots`, `_head_for_op`, `_unresolved`, and the assist-token table, so later slot removals or timers cannot affect it. `abort` records the set of units whose stop could not be confirmed in `_unresolved[op]`; `recover` releases an operation's reservations only when **every** unit in that set is confirmed stopped.
  - **Stop confirmation** (`_confirmed_stop`, used by both abort and the flow): arm a waiter for `MOTION_STOPPED` correlated to the stop command's op id (source + session + newer seq), issue `stop`/`assist(off)`, then accept only if the event arrived or a demonstrably newer snapshot (same session, higher seq) shows the slot not moving, within `stop_confirm_s`; anything else sets `stop_pending`. `assisting` never counts as stopped.
  - **Assist lifetime:** enabled only when the unit reports `assist_device_bounded` or `stop_survives_disconnect`; the host timer is a second line of defense keyed by an assist token `(unit, slot) -> op` so a stale timer from an earlier operation is ignored. When the timer fires it runs `_confirmed_stop(assist=True)`; an unconfirmed stop sets `stop_pending` and records `_assist_failed[op]`, and the owning selection then fails at `finish_load` with reservations kept. Abort invalidates the operation's tokens first.
  - **`stop_pending` semantics:** reflects outstanding obligations only. `_reconcile_stop_pending(unit)` recomputes it from `_unresolved` after every abort and recovery step, so a first rejected stop that abort subsequently confirms leaves no pending flag, while another operation's unresolved obligation on the same unit is preserved.

- [ ] **Step 1: Write the failing tests**

```python
# tests/coordinator/test_failures.py
from openace.interfaces.types import Event, EventKind
from openace.model.topology import Destination
from openace.model.loaded import Evidence, FilamentIdentity


def test_feed_bound_reached_before_sensor_is_failure(rig):
    rig["unit"].filament_reaches_head_at_mm[0] = 5000
    out = rig["coord"].select_tool(0)
    assert not out.ok and out.stage == "feed" and "before the toolhead sensor" in out.reason
    assert rig["loaded"].get("h0").state == "unknown"
    assert rig["unit"].snapshot().slots[0].motion == "idle"
    assert rig["coord"].reservations.held_by(out.op_id) == []      # stop confirmed -> released


def test_unit_fault_during_feed_aborts(rig):
    rig["unit"].set_fault(0, "stuck_error")
    out = rig["coord"].select_tool(0)
    assert not out.ok and out.stage == "feed"
    assert "stuck_error" in out.reason and "stuck_error" in rig["coord"].last_error


def test_rejected_stop_keeps_reservation(rig, monkeypatch):
    unit, coord = rig["unit"], rig["coord"]
    rig["unit"].filament_reaches_head_at_mm[0] = 5000
    from openace.interfaces.types import OpResult
    monkeypatch.setattr(unit, "stop", lambda slot, op: OpResult(False, op, "nak"))
    out = coord.select_tool(0)
    assert not out.ok
    assert coord.stop_pending.get("ace0") is True
    assert "unit:ace0" in coord.reservations.held_by(out.op_id)


def test_disconnect_mid_feed_keeps_reservation_until_confirmed_stop(rig):
    clock, unit, coord = rig["clock"], rig["unit"], rig["coord"]
    clock.schedule(clock.now() + 4.0, unit.disconnect)
    out = coord.select_tool(0)
    assert not out.ok
    assert rig["loaded"].get("h0").state == "unknown"
    assert coord.stop_pending.get("ace0") is True
    assert "unit:ace0" in coord.reservations.held_by(out.op_id)
    report = coord.recover("h0")
    assert not report.ok and "disconnected" in report.questions[0]
    unit.reconnect()
    report = coord.recover("h0")
    assert coord.stop_pending.get("ace0") is False
    assert coord.reservations.held_by(out.op_id) == []


def test_stale_completion_from_previous_session_is_ignored_by_the_flow(rig):
    clock, unit, coord = rig["clock"], rig["unit"], rig["coord"]
    rig["unit"].filament_reaches_head_at_mm[0] = 5000            # sensor never fires -> flow waits on motion
    def inject_stale():
        # first select_tool call in this coordinator is op "select-1"; its feed sub-op is "select-1:feed"
        coord.scheduler.deliver(Event(EventKind.MOTION_DONE, "ace0", session=0, seq=9999,
                                      op_id="select-1:feed", data={"slot": 0}))
    clock.schedule(clock.now() + 5.0, inject_stale)
    out = coord.select_tool(0)
    assert not out.ok and out.stage == "feed"
    assert "timeout" in out.reason or "motion_done" in out.reason   # the stale event did not complete the feed early


def test_sync_callback_during_command_is_not_lost(rig, monkeypatch):
    """A unit that emits MOTION_DONE synchronously inside feed() must still complete the flow."""
    unit, coord = rig["unit"], rig["coord"]
    rig["printer"].set_sensor("h0", False)
    real_feed = unit.feed
    def instant_feed(slot, length, timeout, op):
        r = real_feed(slot, length, timeout, op)
        rig["printer"].set_sensor("h0", True)          # sensor fires before feed() returns
        return r
    monkeypatch.setattr(unit, "feed", instant_feed)
    assert coord.select_tool(0).ok


def test_slot_removed_mid_operation_aborts(rig):
    clock, unit, coord = rig["clock"], rig["unit"], rig["coord"]
    clock.schedule(clock.now() + 4.0, lambda: unit.remove(0))
    out = coord.select_tool(0)
    assert not out.ok and rig["loaded"].get("h0").state == "unknown"


def test_insertion_updates_identity_but_never_loads(rig):
    unit, coord = rig["unit"], rig["coord"]
    unit.remove(1)
    unit.insert(1, FilamentIdentity("PETG", "#00FF00", 240, 80, source="rfid"))
    assert coord.identities["ace0:1"].material == "PETG"
    assert rig["loaded"].get("h0").state == "empty"
    assert unit.snapshot().slots[1].motion == "idle"


def test_recover_uses_sensor_and_explicit_confirmation_only(rig):
    coord, printer, loaded = rig["coord"], rig["printer"], rig["loaded"]
    coord.select_tool(0)
    loaded.demote_to_persisted()
    report = coord.recover("h0")
    assert not report.ok and "OPENACE_RECOVER HEAD=h0 UNIT=ace0 SLOT=" in report.questions[0]
    assert loaded.get("h0").evidence is Evidence.PERSISTED           # nothing guessed
    report = coord.recover("h0", confirm=Destination("h0", "ace0", 0))
    assert report.ok and loaded.get("h0").verified and loaded.get("h0").evidence is Evidence.TOOLHEAD_SENSOR
    printer.set_sensor("h0", False)
    report = coord.recover("h0")
    assert report.ok and loaded.get("h0").state == "empty"


def test_recover_rejects_confirmation_of_empty_slot_or_wrong_head(rig):
    coord, printer, loaded, unit = rig["coord"], rig["printer"], rig["loaded"], rig["unit"]
    loaded.mark_unknown("h0"); printer.set_sensor("h0", True)
    unit.remove(1)
    report = coord.recover("h0", confirm=Destination("h0", "ace0", 1))
    assert not report.ok and "no spool" in report.questions[0]
    report = coord.recover("h0", confirm=Destination("h1", "ace0", 2))
    assert not report.ok and "not a destination of h0" in report.questions[0]
    assert loaded.get("h0").state == "unknown"


def test_multi_unit_abort_releases_only_when_every_unit_confirms(rig2, monkeypatch):
    coord, units, clock = rig2["coord"], rig2["units"], rig2["clock"]
    assert coord.select_tool(2).ok                                   # h1 <- ace0:2
    ace1 = units["ace1"]
    real_feed = ace1.feed
    def feed_then_drop(slot, length, timeout, op):
        r = real_feed(slot, length, timeout, op)
        clock.schedule(clock.now() + 0.5, ace1.disconnect)           # ace1 drops 0.5 s into ITS feed (after ace0's retract)
        return r
    monkeypatch.setattr(ace1, "feed", feed_then_drop)
    out = coord.select_tool(4)                                       # swap to ace1:0 -> retract on ace0, then feed on ace1
    assert not out.ok
    assert coord.stop_pending.get("ace1") is True
    held = coord.reservations.held_by(out.op_id)
    assert "unit:ace0" in held and "unit:ace1" in held               # ace0 confirmed, but the op stays reserved
    units["ace1"].reconnect()
    report = coord.recover("h1")
    assert coord.reservations.held_by(out.op_id) == []
    assert coord.stop_pending.get("ace1") is False


def test_completed_operation_is_not_tracked_anymore(rig):
    coord, unit, loaded = rig["coord"], rig["unit"], rig["loaded"]
    assert coord.select_tool(0).ok
    assert coord.select_tool(1).ok                                   # now loaded from slot 1; slot 0 unused
    unit.remove(0)                                                   # removing an unused slot must not abort anything
    assert loaded.get("h0").state == "loaded" and loaded.get("h0").destination == Destination("h0", "ace0", 1)
    assert coord.last_error is None or "removed mid-operation" not in coord.last_error


def test_stale_printer_session_sensor_event_does_not_complete_feed(rig):
    coord, clock, printer = rig["coord"], rig["clock"], rig["printer"]
    rig["unit"].filament_reaches_head_at_mm[0] = 5000                # real sensor never fires
    def inject():
        coord.scheduler.deliver(Event(EventKind.SENSOR_CHANGED, "printer", session=0, seq=99999, op_id=None,
                                      data={"head": "h0", "present": True}))
    clock.schedule(clock.now() + 5.0, inject)
    out = coord.select_tool(0)
    assert not out.ok and out.stage == "feed"
    assert rig["loaded"].get("h0").state == "unknown"


def test_old_assist_timer_cannot_stop_a_later_operation(rig):
    coord, clock, unit = rig["coord"], rig["clock"], rig["unit"]
    coord.config.assist_max_s = 20.0
    assert coord.select_tool(0).ok                                   # schedules an assist-expire at ~+20 s
    assert coord.select_tool(1).ok
    assert coord.select_tool(0).ok                                   # slot 0 assisted again by a NEW operation
    calls_before = len(unit.calls)
    unit.assist(0, True, "manual")                                   # simulate assistance owned by someone else
    clock.advance(30.0)                                              # the first operation's timer fires now
    assert unit.snapshot().slots[0].motion == "assisting"            # not stopped by the stale timer
    assert not any(c[0] == "assist_off" and c[2].startswith("select-1:") for c in unit.calls[calls_before:])


def test_rejected_first_stop_then_confirmed_abort_clears_stop_pending(rig, monkeypatch):
    from openace.interfaces.types import OpResult
    unit, coord = rig["unit"], rig["coord"]
    real_stop = unit.stop
    state = {"n": 0}
    def flaky_stop(slot, op):
        state["n"] += 1
        if state["n"] == 1:
            return OpResult(False, op, "nak")                        # the flow's own post-sensor stop is rejected
        return real_stop(slot, op)                                   # abort's stop succeeds and is confirmed
    monkeypatch.setattr(unit, "stop", flaky_stop)
    out = coord.select_tool(0)
    assert not out.ok
    assert coord.reservations.held_by(out.op_id) == []
    assert coord.stop_pending.get("ace0") is False                   # no outstanding obligation remains
    assert coord._unresolved == {}


def test_assist_expiry_unconfirmed_keeps_reservations(rig, monkeypatch):
    """assist-off AND stop both accept without stopping while assisting: expiry cannot confirm, abort cannot either."""
    from openace.interfaces.types import OpResult
    unit, coord = rig["unit"], rig["coord"]
    coord.config.assist_max_s = 0.2                                  # expires during finish_load (1 s)
    def assist(slot, on, op):
        if on:
            unit._motion[slot] = "assisting"
        return OpResult(True, op)                                    # off: accepted, but motion stays "assisting"
    real_stop = unit.stop
    def stop(slot, op):
        if unit._motion[slot] == "assisting":
            return OpResult(True, op)                                # accepted, no effect while assisting
        return real_stop(slot, op)
    monkeypatch.setattr(unit, "assist", assist)
    monkeypatch.setattr(unit, "stop", stop)
    out = coord.select_tool(0)
    assert not out.ok and out.stage == "finish_load" and "did not stop" in out.reason
    assert coord.stop_pending.get("ace0") is True
    assert "unit:ace0" in coord.reservations.held_by(out.op_id)
    assert rig["loaded"].get("h0").state == "unknown"


def test_assist_expiry_confirmed_by_abort_releases_reservations(rig, monkeypatch):
    """assist-off accepts without stopping, but a plain stop works: expiry fails the selection, abort confirms the stop."""
    from openace.interfaces.types import OpResult
    unit, coord = rig["unit"], rig["coord"]
    coord.config.assist_max_s = 0.2
    def assist(slot, on, op):
        if on:
            unit._motion[slot] = "assisting"
        return OpResult(True, op)
    monkeypatch.setattr(unit, "assist", assist)
    out = coord.select_tool(0)
    assert not out.ok and out.stage == "finish_load"
    assert coord.stop_pending.get("ace0") is False
    assert coord.reservations.held_by(out.op_id) == []
    assert rig["loaded"].get("h0").state == "unknown"


def test_recover_rejects_confirm_of_disconnected_unit(rig2):
    coord, printer, loaded, units = rig2["coord"], rig2["printer"], rig2["loaded"], rig2["units"]
    loaded.mark_unknown("h1"); printer.set_sensor("h1", True)
    units["ace1"].disconnect()
    report = coord.recover("h1", confirm=Destination("h1", "ace1", 0))
    assert not report.ok and "disconnected" in report.questions[0]
    assert loaded.get("h1").state == "unknown"


def test_recover_without_sensor_is_explicitly_unverified(rig2):
    from openace.interfaces.types import HeadCapabilities, PrinterCapabilities
    coord, loaded = rig2["coord"], rig2["loaded"]
    caps = coord.printer.capabilities().heads
    caps["h1"] = HeadCapabilities(False, True, True, 0.4)          # h1 has no sensor in this scenario
    loaded.mark_unknown("h1")
    report = coord.recover("h1")
    assert not report.ok
    report = coord.recover("h1", confirm=Destination("h1", "ace0", 2))
    assert report.ok and loaded.get("h1").evidence is Evidence.USER_CONFIRMED and loaded.get("h1").verified
    assert any("no sensor" in a for a in report.applied)
    loaded.demote_to_persisted()
    assert not loaded.get("h1").verified                             # a restart always re-demotes it
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python -m pytest tests/coordinator/test_failures.py -v`
Expected: FAIL (the Task 13 skeleton has no `recover`, releases reservations unconditionally, and ignores unit events)

- [ ] **Step 3: Write the implementation**

```python
# openace/coordinator/recovery.py
"""Abort and recovery: stop what can be stopped, confirm it stopped, never guess identity."""
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Set, Tuple

from ..interfaces.types import Event, EventKind
from ..model.lane_data import identity_key
from ..model.loaded import Evidence, FilamentIdentity, HeadLoad
from ..model.topology import Destination


@dataclass
class RecoveryReport:
    ok: bool
    questions: List[str] = field(default_factory=list)
    applied: List[str] = field(default_factory=list)


class RecoveryMixin:
    def _init_recovery(self) -> None:
        self.last_error = None  # type: Optional[str]
        self.last_motion_reason = ""
        self.stop_pending = {}  # type: Dict[str, bool]
        self._op_slots = {}     # type: Dict[str, List[Tuple[str, int]]]
        self._head_for_op = {}  # type: Dict[str, str]
        self._assist_tokens = {}  # type: Dict[Tuple[str, int], str]
        self._assist_failed = {}  # type: Dict[str, str]   # op_id -> reason when assist expiry stopped/failed
        self._unresolved = {}   # type: Dict[str, Set[str]]   # op_id -> units whose stop is unconfirmed

    # ----- operation registry -----
    def _begin_op(self, op_id: str, head: str) -> None:
        self._head_for_op[op_id] = head

    def _end_op(self, op_id: str) -> None:
        """Centralized cleanup after successful completion or a fully resolved abort."""
        self._op_slots.pop(op_id, None)
        self._head_for_op.pop(op_id, None)
        self._unresolved.pop(op_id, None)
        self._assist_failed.pop(op_id, None)
        for key in [k for k, o in self._assist_tokens.items() if o == op_id]:
            self._assist_tokens.pop(key, None)

    def _reconcile_stop_pending(self, unit_id: str) -> None:
        """stop_pending reflects OUTSTANDING obligations only: true iff some operation still lists the unit as unresolved."""
        self.stop_pending[unit_id] = any(unit_id in units for units in self._unresolved.values())

    def _track_slot(self, op_id: str, unit_id: str, slot: int) -> None:
        self._op_slots.setdefault(op_id, []).append((unit_id, slot))

    # ----- abort -----
    def abort(self, op_id: str, reason: str, head: Optional[str] = None) -> None:
        self.last_error = reason
        if head is not None:
            self.loaded.mark_unknown(head)
        self.scheduler.cancel_all(reason)
        for key in [k for k, o in self._assist_tokens.items() if o == op_id]:   # invalidate this op's assist timers
            self._assist_tokens.pop(key, None)
        unresolved = set()  # type: Set[str]
        touched = set()     # type: Set[str]
        for unit_id, slot in self._op_slots.get(op_id, []):
            touched.add(unit_id)
            unit = self.units[unit_id]
            if not unit.snapshot().connected:
                unresolved.add(unit_id)
                continue
            if not self._confirmed_stop(unit, slot, op_id + ":abort_stop"):
                unresolved.add(unit_id)
                continue
            if unit.snapshot().slots[slot].motion == "assisting" and \
                    not self._confirmed_stop(unit, slot, op_id + ":abort_assist_off", assist=True):
                unresolved.add(unit_id)
        if unresolved:
            self._unresolved[op_id] = unresolved      # reservations kept until recover() confirms every unit
        else:
            self.reservations.release(op_id)
            self._end_op(op_id)
        for u in touched:
            self._reconcile_stop_pending(u)           # a rejected first stop that abort later confirmed is no longer pending

    # ----- unit events -----
    def on_unit_event(self, ev: Event) -> None:
        if ev.kind == EventKind.CONNECTION_LOST:
            self.loaded.mark_unit_unknown(ev.source)
            for op_id, slots in self._op_slots.items():
                if any(u == ev.source for u, _ in slots):
                    self.stop_pending[ev.source] = True
            self.scheduler.cancel_all("unit %s disconnected" % ev.source)
        elif ev.kind == EventKind.SLOT_INSERTED:
            snap = self.units[ev.source].snapshot()
            ident = snap.slots[ev.data["slot"]].identity
            if ident is not None and ident.source == "rfid":
                self.identities["%s:%d" % (ev.source, ev.data["slot"])] = ident
        elif ev.kind == EventKind.SLOT_REMOVED:
            for op_id, slots in list(self._op_slots.items()):      # only ACTIVE operations are registered
                if (ev.source, ev.data["slot"]) in slots:
                    self.abort(op_id, "slot %s:%d removed mid-operation" % (ev.source, ev.data["slot"]),
                               self._head_for_op.get(op_id))

    # ----- recover -----
    def recover(self, head: Optional[str] = None, confirm: Optional[Destination] = None) -> RecoveryReport:
        report = RecoveryReport(True)
        # 1. resolve pending stops with correlated/fresh evidence, per unit
        for unit_id, pending in list(self.stop_pending.items()):
            if not pending:
                continue
            unit = self.units[unit_id]
            if not unit.snapshot().connected:
                report.ok = False
                report.questions.append("unit %s disconnected; stop unconfirmed — reconnect and rerun OPENACE_RECOVER" % unit_id)
                continue
            confirmed = all(self._confirmed_stop(unit, slot, "recover:stop:%s:%d" % (unit_id, slot))
                            for slot in range(unit.capabilities().slots))
            if confirmed:
                for units in self._unresolved.values():
                    units.discard(unit_id)
                report.applied.append("confirmed all slots stopped on %s" % unit_id)
            else:
                report.ok = False
                report.questions.append("unit %s: could not confirm stop" % unit_id)
            self._reconcile_stop_pending(unit_id)
        # 2. release operations only when EVERY involved unit is resolved
        for op_id, units in list(self._unresolved.items()):
            if not units:
                self.reservations.release(op_id)
                self._end_op(op_id)
                report.applied.append("released reservations of %s" % op_id)
        # 3. reconcile heads with fresh evidence only
        heads = [head] if head else list(self.topology.heads)
        if confirm is not None and head is not None and confirm.head != head:
            report.ok = False
            report.questions.append("%s is not a destination of %s" % (confirm, head))
            confirm = None
        psnap = self.printer.snapshot()
        for h in heads:
            load = self.loaded.get(h)
            has_sensor = self.printer.capabilities().heads[h].toolhead_sensor
            present = psnap.sensors.get(h) if has_sensor else None
            if confirm is not None and confirm.head == h:
                if not self.topology.has_destination(confirm):
                    report.ok = False
                    report.questions.append("%s is not a destination of %s" % (confirm, h))
                    continue
                if not confirm.is_direct:
                    usnap = self.units[confirm.unit].snapshot()
                    if not usnap.connected or self.stop_pending.get(confirm.unit):
                        report.ok = False
                        report.questions.append("%s: unit %s is disconnected or has an unresolved stop; cannot confirm" % (confirm, confirm.unit))
                        continue
                    if not usnap.slots[confirm.slot].present:
                        report.ok = False
                        report.questions.append("%s: no spool present in that slot" % confirm)
                        continue
                ident = self.identities.get(identity_key(confirm), FilamentIdentity())
                if has_sensor and present is True:
                    self.loaded.set(h, HeadLoad.loaded(confirm, ident, Evidence.TOOLHEAD_SENSOR))
                    report.applied.append("%s: confirmed %s (sensor present)" % (h, confirm))
                elif has_sensor and present is False:
                    report.ok = False
                    report.questions.append("head %s: sensor shows no filament; confirmation of %s rejected" % (h, confirm))
                else:
                    self.loaded.set(h, HeadLoad.loaded(confirm, ident, Evidence.USER_CONFIRMED))
                    report.applied.append("%s: recorded %s as loaded on user confirmation, no sensor (unverified by hardware)" % (h, confirm))
                continue
            if load.destination is not None and not load.destination.is_direct \
                    and not self.units[load.destination.unit].snapshot().connected:
                report.ok = False
                report.questions.append("head %s: unit %s disconnected; cannot verify" % (h, load.destination.unit))
                continue
            if has_sensor and present is False:
                self.loaded.set(h, HeadLoad.empty(Evidence.TOOLHEAD_SENSOR))
                report.applied.append("%s: sensor clear -> empty" % h)
            elif load.state == "loaded" and load.verified:
                continue
            elif load.state == "empty" and load.verified_empty:
                continue
            else:
                report.ok = False
                cands = [d for d in self.topology.destinations() if d.head == h]
                hint = "; ".join("OPENACE_RECOVER HEAD=%s%s CONFIRM=1" % (h, "" if d.is_direct else " UNIT=%s SLOT=%d" % (d.unit, d.slot)) for d in cands)
                why = "filament present but source unverified" if present else "no toolhead sensor"
                report.questions.append("head %s: %s; candidates %s. Confirm with one of: %s" % (h, why, [str(d) for d in cands], hint))
        return report
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `python -m pytest tests/coordinator -v`
Expected: all coordinator tests pass (13 from Task 13 + 19 here + 6 from Task 12)

- [ ] **Step 5: Commit**

```bash
git add openace/coordinator/recovery.py tests/coordinator/test_failures.py
git commit -m "feat(coordinator): confirmed-stop abort, disconnect handling, and evidence-only recovery"
```

---

### Task 15: Temperature command policy (pure decision function)

**Files:**
- Create: `openace/coordinator/temp_policy.py`
- Test: `tests/coordinator/test_temp_policy.py`

**Interfaces:**
- Consumes: `resolve`, `JobMap`, `DefaultToolMap`.
- Produces: `TempAction(kind: str, head: Optional[str], target: float, wait: bool)` with `kind in ("apply", "defer", "passthrough")`, and `route_temp_command(tool: Optional[int], target: float, wait: bool, current_tool: Optional[int], active_head: Optional[str], job, default, policy: str) -> TempAction` where `policy in ("standard", "defer_same_head")`. Phase 2's `M104`/`M109` wrapper calls this and acts on the result; the wrapper itself is not in this phase.

- [ ] **Step 1: Write the failing tests**

```python
# tests/coordinator/test_temp_policy.py
import pytest
from openace.coordinator.temp_policy import route_temp_command


def test_no_tool_argument_passes_through(rig):
    a = route_temp_command(None, 200, False, 0, "h0", None, rig["default"], "standard")
    assert a.kind == "passthrough"


def test_standard_policy_applies_immediately_to_resolved_head(rig):
    a = route_temp_command(1, 230, True, 0, "h0", None, rig["default"], "standard")   # T1 -> h0 (same head as T0)
    assert a.kind == "apply" and a.head == "h0" and a.target == 230 and a.wait is True


def test_defer_policy_defers_only_same_head_other_tool(rig):
    a = route_temp_command(1, 230, True, 0, "h0", None, rig["default"], "defer_same_head")
    assert a.kind == "defer" and a.head == "h0" and a.wait is False
    b = route_temp_command(0, 230, True, 0, "h0", None, rig["default"], "defer_same_head")   # current tool
    assert b.kind == "apply" and b.wait is True
    c = route_temp_command(2, 230, True, 0, "h0", None, rig["default"], "defer_same_head")   # other head
    assert c.kind == "apply" and c.head == "h1" and c.wait is True


def test_unassigned_tool_is_an_error(rig):
    with pytest.raises(ValueError, match="T9"):
        route_temp_command(9, 200, False, 0, "h0", None, rig["default"], "standard")
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python -m pytest tests/coordinator/test_temp_policy.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'openace.coordinator.temp_policy'`

- [ ] **Step 3: Write minimal implementation**

```python
# openace/coordinator/temp_policy.py
"""Decision function behind the M104/M109 wrapper (spec section 2 consensus 2026-09-13)."""
from dataclasses import dataclass
from typing import Optional

from ..model.maps import DefaultToolMap, JobMap, resolve


@dataclass(frozen=True)
class TempAction:
    kind: str            # "apply" | "defer" | "passthrough"
    head: Optional[str]
    target: float
    wait: bool


def route_temp_command(tool: Optional[int], target: float, wait: bool, current_tool: Optional[int],
                       active_head: Optional[str], job: Optional[JobMap], default: DefaultToolMap,
                       policy: str) -> TempAction:
    if tool is None:
        return TempAction("passthrough", None, target, wait)
    d = resolve(tool, job, default)
    if d is None:
        raise ValueError("T%d is unassigned" % tool)
    if policy == "defer_same_head" and d.head == active_head and tool != current_tool:
        return TempAction("defer", d.head, target, False)
    return TempAction("apply", d.head, target, wait)
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `python -m pytest tests/coordinator/test_temp_policy.py -v`
Expected: 4 passed

- [ ] **Step 5: Commit**

```bash
git add openace/coordinator/temp_policy.py tests/coordinator/test_temp_policy.py
git commit -m "feat(coordinator): temperature command routing policy"
```

---

### Task 16: Full-suite gate and phase 1 acceptance

**Files:**
- Create: `Makefile`, `docs/testing/phase1-acceptance.md`
- Test: whole suite

**Interfaces:**
- Produces: `make test` runs the suite under **a real Python 3.8 interpreter** (`uv run --python 3.8 -m pytest -q`, or `python3.8 -m pytest -q` from a pyenv install; the Makefile fails if neither exists) and under the developer's default Python; `make lint` runs `python3.8 -m compileall -q openace tests` and the no-Klipper grep. This task runs after Task 15 so the temperature policy is inside the gate.

- [ ] **Step 1: Write the gate**

```makefile
# Makefile
.PHONY: test lint py38
PY38 := $(shell command -v python3.8 2>/dev/null)
py38:
	@if [ -z "$(PY38)" ]; then echo "python3.8 not found; install via pyenv or 'uv python install 3.8'"; exit 1; fi
test: py38
	$(PY38) -m pytest -q
	python -m pytest -q
lint: py38
	$(PY38) -m compileall -q openace tests
	@if grep -rn "import serial\|klippy" openace; then echo "phase 1 core must not import serial or klippy"; exit 1; fi
```

```markdown
# docs/testing/phase1-acceptance.md
Phase 1 is complete when, on a clean checkout:
- `make lint` passes under Python 3.8 (no serial/Klipper imports under `openace/`).
- `make test` passes under both Python 3.8 and the default interpreter with 0 failures, and every test file listed in the plan is present.
- The spec's section 1 contract list is covered: sensor stops feeding; already-triggered, stale, duplicate, cross-session events cannot complete a later operation; timeout/disconnect/cancel leave `unknown`; insertion never loads; capability-driven strategy; reservations on shared units; parallel heating overlap.
- Both framings round-trip and reject corrupted frames; V2 refuses unknown methods.
```

- [ ] **Step 2: Run the gate**

Run: `make lint && make test`
Expected: lint clean; all tests pass.

- [ ] **Step 3: Commit**

```bash
git add Makefile docs/testing/phase1-acceptance.md
git commit -m "chore: phase 1 test gate and acceptance checklist"
```
