"""Filament identity as an immutable domain value."""
from dataclasses import dataclass
from typing import Optional


@dataclass(frozen=True)
class FilamentIdentity:
    material: str = ""
    color: str = ""
    nozzle_temp: int = 0
    bed_temp: int = 0
    name: str = ""
    spool_id: Optional[int] = None
    weight: Optional[int] = None
    source: str = "user"
    vendor: str = ""
    line: str = ""
    color_name: str = ""

    def __post_init__(self) -> None:
        if self.source not in ("user", "rfid"):
            raise ValueError("FilamentIdentity.source must be 'user' or 'rfid'")

    @property
    def has_name_parts(self) -> bool:
        return bool(self.vendor or self.line or self.color_name)

    def display_name(self) -> str:
        if not self.has_name_parts:
            return self.name
        return " ".join(p for p in (self.vendor, self.line, self.material, self.color_name) if p)
