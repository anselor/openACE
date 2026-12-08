"""Projection of the default map into AFC's Moonraker `lane_data` schema (spec section 3), plus the
few keys openACE adds (Orca interop 2026-09-22, trimmed 2026-09-24).

Every AFC key keeps its exact type and value (lane as a string, extruder_index as an int, colour as
"#RRGGBB", temps as ints, spool_id / weight or None). A row is a tool, so `lane` IS the tool number
(no separate `map`: it was always "T" + lane). The added keys:
  unit       unit id ("ace0"), or None for a hand-fed tool -- the key to GROUP lanes by
  unit_name  display label for the unit (OPENACE_RENAME_UNIT), else the id. Never a key.
  slot       ACE slot index, or None for a hand-fed tool
  name       the filament's display name, "<maker> <line> <material> <colour>" when those are set
  loaded     True only when the head's record names this source AND has been verified
Anything else about the machine -- head ids, sensors, evidence, blocking -- is in `printer.openace`,
where one source of truth serves every client; the head's id is found there by `extruder_index`.
"""
from typing import Dict, Optional

from .loaded import FilamentIdentity, HeadLoad
from .maps import DefaultToolMap
from .topology import Destination, Topology

KEY_PREFIX = "openace_tool_"


def identity_key(d: Destination) -> str:
    return d.head if d.is_direct else "%s:%d" % (d.unit, d.slot)


def project_lane_data(default: DefaultToolMap, topology: Topology, identities: Dict[str, FilamentIdentity],
                      unit_names: Optional[Dict[str, str]] = None,
                      loads: Optional[Dict[str, HeadLoad]] = None) -> Dict[str, dict]:
    unit_names = unit_names or {}
    loads = loads or {}
    out = {}  # type: Dict[str, dict]
    for tool, d in sorted(default.assigned().items()):
        ident = identities.get(identity_key(d), FilamentIdentity())
        head = topology.heads[d.head]
        record = loads.get(d.head)
        out[KEY_PREFIX + str(tool)] = {
            "lane": str(tool),                                   # AFC: string index
            "extruder_index": head.extruder_index,               # AFC: int
            "material": ident.material,
            "color": ident.color,                                # "#RRGGBB" as AFC writes it, or
                                                                 # "#RRGGBB00" for clear (COLOR-01; Orca reads it)
            "bed_temp": ident.bed_temp,
            "nozzle_temp": ident.nozzle_temp,
            "spool_id": ident.spool_id,
            "weight": ident.weight,
            "unit": d.unit,
            "unit_name": (unit_names.get(d.unit) or d.unit) if d.unit is not None else None,
            "slot": d.slot,
            "name": ident.display_name(),
            "loaded": bool(record is not None and record.destination == d and record.verified),
        }
    return out
