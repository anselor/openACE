"""printer.openace status document (spec section 3 'Discovery and authoritative status')."""
from typing import Dict, Optional

from .. import __version__
from ..domain.purge_rule import is_clear, opaque_part
from ..model.loaded import FilamentIdentity, HeadLoad
from ..model.topology import Destination
from .config_model import OpenACEConfig
from .ownership import Ownership
from .state_store import StateStore

API_VERSION = 1


def _dest(d: Optional[Destination]):
    return None if d is None else {"head": d.head, "unit": d.unit, "slot": d.slot}


def _ident(i: Optional[FilamentIdentity]):
    if i is None:
        return None
    # COLOR-01: `color` is "" or "#RRGGBB" (never the clear byte); `transparent` says clear filament.
    return {"material": i.material, "color": opaque_part(i.color), "transparent": is_clear(i.color),
            "nozzle_temp": i.nozzle_temp, "bed_temp": i.bed_temp,
            "name": i.display_name(), "vendor": i.vendor, "line": i.line, "color_name": i.color_name,
            "spool_id": i.spool_id, "weight": i.weight, "source": i.source}


def _load(l: HeadLoad):
    return {"state": l.state, "destination": _dest(l.destination), "identity": _ident(l.identity),
            "evidence": l.evidence.value, "verified": l.verified}


def _unrouted(store, topo, presence, identities):
    routed = set(topo.wiring)
    out = []
    for unit in topo.units.values():
        for slot in range(unit.slots):
            if (unit.id, slot) in routed:
                continue
            key = "%s:%d" % (unit.id, slot)
            ident = identities.get(key)
            out.append({"unit": unit.id, "slot": slot, "present": presence.get(key),
                        "name": ident.display_name() if ident is not None else None,
                        "vendor": ident.vendor if ident is not None else None,
                        "line": ident.line if ident is not None else None,
                        "color_name": ident.color_name if ident is not None else None,
                        "material": getattr(ident, "material", None) if ident is not None else None})
    return out


def hand_loaded_heads(store) -> set:
    """Heads holding filament that was loaded by hand. openACE cannot take that filament out, so until
    someone empties the head, every ACE tool on it is unavailable (operator, 2026-09-24: a hand-loaded
    head is "temporarily unavailable for swaps", and that effectively disables its slots)."""
    return {h for h, l in store.loaded.all().items()
            if l.state == "loaded" and l.destination is not None and l.destination.is_direct}


def blocked_tools(assignments, hand_loaded) -> Dict[str, str]:
    """Tool -> why it cannot be selected right now: an ACE tool whose head holds hand-loaded filament."""
    return {str(t): "head %s holds hand-loaded filament" % d.head
            for t, d in sorted(assignments.items()) if not d.is_direct and d.head in hand_loaded}


def head_contents(load: HeadLoad, sensor: Optional[bool]) -> str:
    """One word for what is in a head, for a screen. The record decides; the live sensor only fills
    in where there is no record (operator, 2026-09-24: "we should be able to read from the sensor
    whether it is loaded and unknown vs empty")."""
    if load.state == "loaded":
        return "hand_loaded" if load.destination is not None and load.destination.is_direct else "unit"
    if load.state == "empty":
        return "empty"
    if sensor is True:
        return "present_unknown_source"      # filament is there; nothing says whose it is
    if sensor is False:
        return "empty_unrecorded"            # the sensor sees nothing, but no check has recorded it yet
    return "unknown"


def build_status(store: StateStore, config: OpenACEConfig, ownership: Ownership, session_id: int,
                 state_revision: int, job: Optional[dict], operation: Optional[str], last_error: Optional[str],
                 inventory_publication: str, drivers_loaded: bool, persistence: str, heater_routing: str,
                 heater_routing_reason: str, pending_temps: Dict[str, float], expectations_declared: bool,
                 declined_commands: Optional[Dict[str, str]] = None, job_map=None,
                 presence: Optional[Dict[str, Optional[bool]]] = None,
                 sensors: Optional[Dict[str, Optional[bool]]] = None,
                 identities: Optional[Dict[str, FilamentIdentity]] = None) -> dict:
    topo = store.topology
    identities = store.identities if identities is None else identities
    # Tool -> the PHYSICAL extruder index that tool prints with, resolved through the ACTIVE map (the
    # frozen job map while a print is running, else the default map). A vendor macro that must address
    # the head a sliced tool will use reads this directly, e.g. the ZR-Ultra's probe-with-initial-tool:
    #   {% set idx = printer.openace.tool_extruder_index[INITIAL_TOOL|string] %}
    #   {% set heater = 'extruder' if idx == 0 else 'extruder%d' % idx %}
    # Without it a macro has to walk default_tool_map and heads itself, which is what led the vendor's
    # START_PRINT to read box_modify_t<n> and mesh with the wrong head (live 2026-09-22/23).
    assignments = job_map.assigned() if job_map is not None else store.default_map.assigned()
    hand = hand_loaded_heads(store)
    return {
        "api_version": API_VERSION,
        "software_version": __version__,
        "session_id": session_id,
        "config_revision": store.config_revision,
        "state_revision": state_revision,
        "capabilities": {
            "job_map": 1, "preheat": 1,
            "owns_tool_commands": bool(ownership.own),
            "native_select": True,
            "max_virtual_tools": store.default_map.max_tools,
            "max_map_pairs": 256,
            "inventory_publication": config.inventory_publication != "off",
            "drivers_loaded": bool(drivers_loaded),
        },
        "heads": [{"id": h.id, "extruder": h.extruder, "extruder_index": h.extruder_index,
                   "feed": topo.feed(h.id),
                   "toolhead_sensor": h.toolhead_sensor,
                   "hand_loaded": h.id in hand,
                   # the head sensor read now: True filament, False none, None no presence sensor or unreadable
                   "sensor": (sensors or {}).get(h.id),
                   "contents": head_contents(store.loaded.get(h.id), (sensors or {}).get(h.id)),
                   # TIP-01: the tip profile chosen for this hand-fed head, or null (override only)
                   "tip_profile": (getattr(store, "tip_profiles", None) or {}).get("heads", {}).get(h.id)}
                  for h in topo.heads.values()],
        "units": [{"id": u.id, "generation": u.generation, "binding": u.binding, "slots": u.slots,
                   "name": store.unit_names.get(u.id, u.id),
                   # The unit's display letter ("A"); its slots read "A1", "A2", ...
                   "label": (getattr(store, "unit_letters", None) or {}).get(u.id)}
                  for u in topo.units.values()],
        "destinations": [_dest(d) for d in topo.destinations()],
        # 2026-09-24: a tool IS the route, so a slot no tool uses has no known head -- openACE cannot say
        # where its tube goes, and must not pretend. It is still real inventory, so it is listed here,
        # OUTSIDE routing, with whatever is known about it, rather than silently disappearing.
        "unrouted_slots": _unrouted(store, topo, presence or {}, identities),
        # A hand-loaded head blocks its ACE tools and the slots routed to it until it is emptied. The
        # refusal itself lives in selection; these say so up front, so a screen can grey them out.
        "blocked_tools": blocked_tools(assignments, hand),
        "blocked_slots": [{"unit": u, "slot": sl, "head": h} for (u, sl), h in sorted(topo.wiring.items())
                          if h in hand],
        "default_tool_map": {str(t): _dest(d) for t, d in sorted(store.default_map.assigned().items())},
        "tool_extruder_index": {str(t): topo.heads[d.head].extruder_index
                                for t, d in sorted(assignments.items()) if d.head in topo.heads},
        "tool_head": {str(t): d.head for t, d in sorted(assignments.items())},
        "inventory": {k: _ident(v) for k, v in identities.items()},
        "loaded": {h: _load(l) for h, l in store.loaded.all().items()},
        "job": job,
        "operation": operation,
        "last_error": last_error,
        "inventory_publication": inventory_publication,
        "persistence": persistence,
        "heater_routing": heater_routing,
        "heater_routing_reason": heater_routing_reason,
        "pending_temps": dict(pending_temps),
        "expectations_declared": bool(expectations_declared),
        "layout": store.layout,
        "ownership_reason": ownership.reason,
        "ownership_conflicts": list(ownership.conflicts),
        # Head index -> the private name the vendor's T<h> handler was preserved under. Empty when openACE
        # does not own T<n>, which is how the non-moving acceptance check confirms the stock handlers are
        # still in place without executing one.
        "vendor_handlers": {str(h): name for h, name in sorted(ownership.vendor_handlers.items())},
        # Command names openACE decided NOT to register, with the reason, so a decline is visible.
        "declined_commands": dict(declined_commands or {}),
    }
