"""Parsers for SDCARD_PRINT_FILE OPENACE_MAP and the slicer's flush-matrix header (spec section 3)."""
import copy
import json
import math
from dataclasses import dataclass
from typing import Dict, List, Optional

from ..model.expectations import ExpectationSet, FlushTable, ToolExpectation

MAX_MAP_TEXT = 4096
MAX_SLICER_TOOLS = 256


class ParseError(Exception):
    pass


def parse_openace_map(text: str, max_pairs: int = 256) -> List[List[int]]:
    if len(text) > MAX_MAP_TEXT:
        raise ParseError("OPENACE_MAP payload too long (%d > %d)" % (len(text), MAX_MAP_TEXT))
    try:
        obj = json.loads(text)
    except ValueError as e:
        raise ParseError("OPENACE_MAP is not valid JSON: %s" % e)
    if not isinstance(obj, list):
        raise ParseError("OPENACE_MAP must be a JSON array of [sliced, virtual] pairs")
    if len(obj) > max_pairs:
        raise ParseError("OPENACE_MAP has %d pairs; limit %d" % (len(obj), max_pairs))
    out = []  # type: List[List[int]]
    for i, pair in enumerate(obj):
        if not isinstance(pair, list) or len(pair) != 2:
            raise ParseError("OPENACE_MAP entry %d is not a [sliced, virtual] pair" % i)
        for v in pair:
            if not isinstance(v, int) or isinstance(v, bool):
                raise ParseError("OPENACE_MAP entry %d: %r is not an integer" % (i, v))
            if v < 0:
                raise ParseError("OPENACE_MAP entry %d: negative id" % i)
        out.append([pair[0], pair[1]])
    return out


def _int(params, key):
    if key not in params:
        return None
    try:
        return int(params[key])
    except ValueError:
        raise ParseError("%s=%r is not an integer" % (key, params[key]))


def _float(params, key):
    if key not in params:
        return None
    try:
        value = float(params[key])
    except ValueError:
        raise ParseError("%s=%r is not a number" % (key, params[key]))
    if not math.isfinite(value):
        raise ParseError("%s=%r is not a finite number" % (key, params[key]))
    return value


def expand_purge_volumes(values: List[float], n: int) -> List[List[float]]:
    """The flush-matrix shapes a slicer emits (1, n, 2n or n*n values), in openACE's [from][to] orientation with a zero diagonal.
    Shapes: 1, N, N*N (HH [to][from], transposed here), 2N (from-row values then to-column values, summed).
    For N=2 the 2N and N*N shapes are the same length; the full matrix wins because that is what Orca emits.
    `n` is bounded before any matrix is allocated and every value must be finite and non-negative."""
    if not 1 <= n <= MAX_SLICER_TOOLS:
        raise ParseError("NUM_SLICER_TOOLS %d is outside 1..%d" % (n, MAX_SLICER_TOOLS))
    for v in values:
        if not math.isfinite(v):
            raise ParseError("PURGE_VOLUMES contains a non-finite value")
        if v < 0:
            raise ParseError("PURGE_VOLUMES contains a negative value (%g)" % v)
    if len(values) not in (1, n, n * n, 2 * n):
        raise ParseError("PURGE_VOLUMES has %d values; expected 1, %d, %d or %d" % (len(values), n, 2 * n, n * n))
    m = [[0.0] * n for _ in range(n)]
    if len(values) == 1:
        for f in range(n):
            for t in range(n):
                m[f][t] = 0.0 if f == t else values[0]
    elif len(values) == n:
        for f in range(n):
            for t in range(n):
                m[f][t] = 0.0 if f == t else values[t]
    elif len(values) == n * n:                   # checked before 2N: for N=2 both have 4 values and the matrix wins
        for t in range(n):                       # HH is [to][from]
            for f in range(n):
                m[f][t] = 0.0 if f == t else values[t * n + f]
    else:                                        # 2N
        for f in range(n):
            for t in range(n):
                m[f][t] = 0.0 if f == t else values[f] + values[n + t]
    return m


class SlicerExpectations:
    """The job's expectations (identities and the purge matrix read from the file header) plus the
    slicer tool count the matrix declared."""

    def __init__(self, alias_max: int) -> None:
        self.alias_max = alias_max
        self.exps = ExpectationSet()
        self.num_slicer_tools = None  # type: Optional[int]

    def clear(self) -> None:
        self.exps = ExpectationSet()
        self.num_slicer_tools = None


def _header_line(text: str, key: str) -> Optional[str]:
    import re
    found = re.search(r"^;\s*%s\s*=[ \t]*(.*?)\s*$" % re.escape(key), text, re.M)
    return found.group(1) if found else None


def _header_list(text: str, key: str, sep: str = ","):
    """The line's items (None when the line is absent)."""
    line = _header_line(text, key)
    if line is None:
        return None
    return [item.strip() for item in line.split(sep) if item.strip() != ""]


def parse_orca_flush_header(text: str):
    """PURGE-03: Orca's `flush_volumes_matrix` -> (FlushTable, None), or (None, why) when the header
    has a matrix openACE cannot use, or (None, None) when it has none.

    Orca writes one F x F block per extruder, [from*F + to] by filament id, each block already scaled
    by that extruder's flush multiplier (GCode::append_full_config). F is `len(filament_map)`, else
    `len(filament_colour)`; the block count n / F^2 must be `len(flush_multiplier)`,
    `len(nozzle_diameter)` (Fast purge mode splits by a multiplier list the header leaves out) or 1
    (one block shared by every extruder); more than one block needs `filament_map`. Filament f is on
    extruder `filament_map[f] - 1` (0 past the list) and is selected by `T<f>`, or with filament
    mapping on by the physical tool
    `physical_extruder_map[extruder]` (the extruder itself past that list)."""
    raw = _header_list(text, "flush_volumes_matrix")
    if raw is None:
        return None, None
    try:
        values = [float(v) for v in raw]
    except ValueError:
        return None, "the purge table has a value that is not a number"
    if not values:
        return None, "the purge table is empty"
    if any(not math.isfinite(v) or v < 0 for v in values):
        return None, "the purge table has a negative or non-finite value"
    try:
        fmap = _header_list(text, "filament_map")
        fmap = None if fmap is None else [int(v) for v in fmap]
        physical = [int(v) for v in (_header_list(text, "physical_extruder_map") or [])]
        multipliers = _header_list(text, "flush_multiplier") or []
        nozzles = _header_list(text, "nozzle_diameter") or []
        mapping = (_header_line(text, "enable_filament_mapping") or "0").strip() == "1"
        semm = (_header_line(text, "single_extruder_multi_material") or "0").strip() == "1"
    except ValueError:
        return None, "the filament map is not a list of numbers"
    colours = _header_list(text, "filament_colour", ";")
    if fmap:
        f = len(fmap)
    elif colours:
        f = len(colours)
    else:
        return None, "the header has no filament list"
    if f > MAX_SLICER_TOOLS:
        return None, "%d filaments is more than %d" % (f, MAX_SLICER_TOOLS)
    n = len(values)
    blocks = n // (f * f)
    if n % (f * f):
        return None, "%d values do not split into whole %dx%d tables for %d filaments" % (n, f, f, f)
    if blocks not in {len(multipliers), len(nozzles), 1}:
        return None, ("%d values make %d tables of %dx%d, matching neither flush_multiplier (%d) nor "
                      "nozzle_diameter (%d)" % (n, blocks, f, f, len(multipliers), len(nozzles)))
    if blocks > 1 and not fmap:
        # Without filament_map every filament would read block 0, which may be all zero.
        return None, "%d tables but no filament_map to say which extruder each filament uses" % blocks
    if fmap and any(v < 1 for v in fmap):
        return None, "the filament map has an extruder below 1"
    size = f * f
    table = tuple(tuple(tuple(0.0 if r == c else values[b * size + r * f + c] for c in range(f))
                        for r in range(f)) for b in range(blocks))
    extruder_of = tuple((fmap[i] - 1) if fmap else 0 for i in range(f))
    if mapping and len(nozzles) >= 2 and not semm:
        tool_of = tuple(physical[e] if e < len(physical) else e for e in extruder_of)
    else:
        tool_of = tuple(range(f))
    return FlushTable(table, extruder_of, tool_of), None


def parse_orca_filaments(text: str):
    """PURGE-02: the print's filaments in tool order from Orca's settings block (`; filament_type =
    PLA;PETG` and `; filament_colour = #RRGGBB;...`), each {"material", "color"} with the colour
    normalised (None when unreadable). None when either line is missing or they disagree in length."""
    import re
    from ..domain.purge_rule import normalise_colour
    types = re.search(r"^;\s*filament_type\s*=\s*(.*)$", text, re.M)
    colours = re.search(r"^;\s*filament_colour\s*=\s*(.*)$", text, re.M)
    if not types or not colours:
        return None
    materials = [t.strip() for t in types.group(1).split(";")]
    values = [c.strip() for c in colours.group(1).split(";")]
    if len(materials) != len(values):
        return None
    return [{"material": m or None, "color": normalise_colour(c)} for m, c in zip(materials, values)]
