"""Projection of the default map into AFC's Moonraker `lane_data` schema (spec section 3), plus
openACE's own grouping keys (2026-09-22, Orca interop).

Every AFC key keeps its exact type and value (lane as a string, extruder_index as an int, colour as
"#RRGGBB", temps as ints, spool_id / weight or None). The added keys let a front end group lanes by
unit and tell a verified load from a remembered one:
  map          "T<n>" (AFC's lane.map form)
  unit         unit id ("ace0") or None for a direct head
  unit_name    the display name (OPENACE_RENAME_UNIT), else the unit id
  slot         ACE slot index or None
  head         head id
  extruder     the head's Klipper extruder section name (AFC's lane.extruder form)
  name         filament name
  present      the ACE reports filament in the slot: True / False, None when unknown or direct
  loaded       True only when the head's load record names this destination AND is verified
  load_evidence  the record's evidence when it names this destination (e.g. "persisted" for a
               remembered, uncorroborated load), else None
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
                      presence: Optional[Dict[str, Optional[bool]]] = None,
                      loads: Optional[Dict[str, HeadLoad]] = None) -> Dict[str, dict]:
    unit_names = unit_names or {}
    presence = presence or {}
    loads = loads or {}
    out = {}  # type: Dict[str, dict]
    for tool, d in sorted(default.assigned().items()):
        ident = identities.get(identity_key(d), FilamentIdentity())
        head = topology.heads[d.head]
        record = loads.get(d.head)
        names_this = record is not None and record.destination == d
        out[KEY_PREFIX + str(tool)] = {
            "lane": str(tool),                                   # AFC: string index
            "extruder_index": head.extruder_index,               # AFC: int
            "material": ident.material,
            "color": ident.color,                                # "#RRGGBB" as AFC writes it
            "bed_temp": ident.bed_temp,
            "nozzle_temp": ident.nozzle_temp,
            "spool_id": ident.spool_id,
            "weight": ident.weight,
            # openACE grouping and state keys
            "map": "T%d" % tool,
            "unit": d.unit,
            "unit_name": (unit_names.get(d.unit) or d.unit) if d.unit is not None else None,
            "slot": d.slot,
            "head": d.head,
            "extruder": head.extruder,
            "name": ident.name,
            "present": None if d.is_direct else presence.get(identity_key(d)),
            "loaded": bool(names_this and record.verified),
            "load_evidence": record.evidence.value if names_this else None,
        }
    return out
