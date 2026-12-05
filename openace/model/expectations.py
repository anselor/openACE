"""Per-job slicer expectations (identities per sliced tool and the purge matrix) and validation."""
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


def selection_temperature(identity, expectation):
    """The selection's declared working heat: slicer expectation, then configured identity."""
    return float(expectation.temp) if expectation and expectation.temp else float(
        identity.nozzle_temp if identity else 0.0)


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
        # PURGE-02: the slicer's per-extruder flush multipliers and the print's filaments by tool
        # ({"material", "color" normalised}); both belong to this job only.
        self.flush_multipliers = []  # type: List[float]
        self.print_filaments = []  # type: List[dict]

    def reset(self, declared: bool) -> None:
        self.declared = declared
        self._tools = {}
        self._purge = None
        self.flush_multipliers = []
        self.print_filaments = []

    def set(self, exp: ToolExpectation) -> None:
        self._tools[exp.tool] = exp

    def get(self, tool: int) -> Optional[ToolExpectation]:
        return self._tools.get(tool)

    def set_purge_volumes(self, matrix: Optional[List[List[float]]], multipliers=None) -> None:
        if matrix is not None:
            self._purge = [list(row) for row in matrix]
        if multipliers is not None:
            self.flush_multipliers = [float(m) for m in multipliers]

    def set_print_filaments(self, filaments) -> None:
        """The print's filaments in tool order, each {"material", "color"}; colours normalised once."""
        from ..domain.purge_rule import normalise_colour
        self.print_filaments = [{"material": (f or {}).get("material") or None,
                                 "color": normalise_colour((f or {}).get("color"))} for f in filaments]

    def flush_multiplier(self, index: int) -> float:
        """The multiplier of physical extruder `index`; its own entry, else the first, else 1."""
        values = self.flush_multipliers
        if not values:
            return 1.0
        return float(values[index] if 0 <= index < len(values) else values[0])

    def purge_volume(self, from_tool: int, to_tool: int) -> Optional[float]:
        if self._purge is None:
            return None
        try:
            return float(self._purge[from_tool][to_tool])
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
    if exp.temp and not identity.nozzle_temp:
        return ValidationResult(True, "warning", "tool %d: destination filament temperature unknown; temperature unchecked" % tool)
    if exp.temp and identity.nozzle_temp and abs(exp.temp - identity.nozzle_temp) > temp_tolerance:
        return ValidationResult(False, "error", "tool %d: temperature %d sliced, destination filament is %d (tolerance %d)" % (tool, exp.temp, identity.nozzle_temp, temp_tolerance))
    return ValidationResult(True, "ok", "")
