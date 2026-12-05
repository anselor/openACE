"""Parsers for SDCARD_PRINT_FILE OPENACE_MAP and the slicer's flush-matrix header (spec section 3)."""
import copy
import json
import math
from dataclasses import dataclass
from typing import Dict, List, Optional

from ..model.expectations import ExpectationSet, ToolExpectation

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


def parse_orca_flush_header(text: str):
    """Orca/Bambu Studio write the purge matrix into the gcode's settings block:
    `; flush_volumes_matrix = v0,v1,...` (N*N values, [from][to], mm^3) and
    `; flush_multiplier = m0,m1,...` (one per physical extruder). Returns (matrix, multipliers) with
    matrix as [from][to] lists and a zero diagonal (None when the header carries no readable matrix) and
    the multipliers (None when absent or unreadable).
    """
    import re
    multipliers = None
    mm = re.search(r"^;\s*flush_multiplier\s*=\s*([0-9eE+.,\s-]+)$", text, re.M)
    if mm:
        try:
            multipliers = [float(x) for x in mm.group(1).replace(" ", "").split(",") if x != ""]
            if any(not math.isfinite(v) or v < 0 for v in multipliers):
                multipliers = None
        except ValueError:
            multipliers = None
    m = re.search(r"^;\s*flush_volumes_matrix\s*=\s*([0-9eE+.,\s-]+)$", text, re.M)
    if not m:
        return None, multipliers
    try:
        values = [float(x) for x in m.group(1).replace(" ", "").split(",") if x != ""]
    except ValueError:
        return None, multipliers
    n = int(round(math.sqrt(len(values))))
    if n < 1 or n * n != len(values) or any(not math.isfinite(v) or v < 0 for v in values):
        return None, multipliers
    matrix = [[values[r * n + c] if r != c else 0.0 for c in range(n)] for r in range(n)]
    return matrix, multipliers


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
