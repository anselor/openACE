"""Per-job slicer expectations (identities per sliced tool and the purge matrix) and validation."""
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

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


def selection_temperature(identity, expectation):
    """The selection's declared working heat: slicer expectation, then configured identity."""
    return float(expectation.temp) if expectation and expectation.temp else float(
        identity.nozzle_temp if identity else 0.0)


@dataclass(frozen=True)
class ValidationResult:
    ok: bool
    severity: str      # "ok" | "warning" | "error"
    reason: str


@dataclass(frozen=True)
class FlushTable:
    """PURGE-03: the slicer's purge table in filament space, as written (Orca has already applied its
    flush multiplier). `blocks[b][from][to]` mm^3 with a zero diagonal, one block per extruder (or one
    shared by every extruder); `extruder_of[f]` is filament f's extruder; `tool_of[f]` is the sliced
    tool (the `T<n>` in the file) that selects filament f."""
    blocks: tuple
    extruder_of: tuple
    tool_of: tuple

    @classmethod
    def single(cls, matrix) -> "FlushTable":
        """One [from][to] block by sliced tool: a declared PURGE_VOLUMES matrix (filament = tool)."""
        n = len(matrix)
        return cls((tuple(tuple(float(v) for v in row) for row in matrix),), (0,) * n, tuple(range(n)))

    @property
    def filaments(self) -> int:
        return len(self.extruder_of)

    def block_for(self, extruder: int) -> Optional[int]:
        if len(self.blocks) == 1:
            return 0
        return extruder if 0 <= extruder < len(self.blocks) else None

    def destination(self, tool: int) -> Tuple[Optional[Tuple[int, int]], Optional[str]]:
        """((filament, block), None) for a change to sliced `tool`, else (None, why)."""
        found = [f for f, t in enumerate(self.tool_of) if t == tool]
        if not found:
            return None, "T%d is not in the print's purge table" % tool
        if len(found) > 1:
            return None, "T%d shares a tool with other filaments" % tool
        block = self.block_for(self.extruder_of[found[0]])
        if block is None:
            return None, "T%d's extruder has no purge table" % tool
        return (found[0], block), None

    def entry(self, block: int, from_filament: int, to_filament: int) -> Optional[float]:
        try:
            return float(self.blocks[block][from_filament][to_filament])
        except IndexError:
            return None


class ExpectationSet:
    def __init__(self, declared: bool = False) -> None:
        self.declared = declared
        self._tools = {}  # type: Dict[int, ToolExpectation]
        self._purge = None  # type: Optional[FlushTable]
        # PURGE-02: the print's filaments in filament order ({"material", "color" normalised}); this
        # job's only.
        self.print_filaments = []  # type: List[dict]

    def reset(self, declared: bool) -> None:
        self.declared = declared
        self._tools = {}
        self._purge = None
        self.print_filaments = []

    def set(self, exp: ToolExpectation) -> None:
        self._tools[exp.tool] = exp

    def get(self, tool: int) -> Optional[ToolExpectation]:
        return self._tools.get(tool)

    def set_purge_volumes(self, matrix: Optional[List[List[float]]]) -> None:
        """A declared [from][to] matrix by sliced tool (PURGE_VOLUMES): one block, filament = tool."""
        if matrix is not None:
            self._purge = FlushTable.single(matrix)

    def set_flush_table(self, table: Optional[FlushTable]) -> None:
        """PURGE-03: the table read from the file's header (None: the print has no usable table)."""
        self._purge = table

    @property
    def flush_table(self) -> Optional[FlushTable]:
        return self._purge

    def set_print_filaments(self, filaments) -> None:
        """The print's filaments in tool order, each {"material", "color"}; colours normalised once."""
        from ..domain.purge_rule import normalise_colour
        self.print_filaments = [{"material": (f or {}).get("material") or None,
                                 "color": normalise_colour((f or {}).get("color"))} for f in filaments]

    def purge_volume(self, from_filament: int, to_tool: int) -> Optional[float]:
        """The table's entry from filament `from_filament` to the filament sliced tool `to_tool`
        selects, in that filament's extruder block; None when there is no such entry."""
        if self._purge is None:
            return None
        found, _why = self._purge.destination(to_tool)
        if found is None:
            return None
        return self._purge.entry(found[1], from_filament, found[0])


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
    if exp.temp and not identity.nozzle_temp:
        return ValidationResult(True, "warning", "tool %d: destination filament temperature unknown; temperature unchecked" % tool)
    if exp.temp and identity.nozzle_temp and abs(exp.temp - identity.nozzle_temp) > temp_tolerance:
        return ValidationResult(False, "error", "tool %d: temperature %d sliced, destination filament is %d (tolerance %d)" % (tool, exp.temp, identity.nozzle_temp, temp_tolerance))
    return ValidationResult(True, "ok", "")
