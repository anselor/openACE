"""printer.openace status document (spec section 3 'Discovery and authoritative status')."""
from typing import Dict, Optional

from .. import __version__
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
    return {"material": i.material, "color": i.color, "nozzle_temp": i.nozzle_temp, "bed_temp": i.bed_temp,
            "name": i.name, "spool_id": i.spool_id, "weight": i.weight, "source": i.source}


def _load(l: HeadLoad):
    return {"state": l.state, "destination": _dest(l.destination), "identity": _ident(l.identity),
            "evidence": l.evidence.value, "verified": l.verified}


def build_status(store: StateStore, config: OpenACEConfig, ownership: Ownership, session_id: int,
                 state_revision: int, job: Optional[dict], operation: Optional[str], last_error: Optional[str],
                 inventory_publication: str, drivers_loaded: bool, persistence: str, heater_routing: str,
                 heater_routing_reason: str, pending_temps: Dict[str, float], expectations_declared: bool,
                 declined_commands: Optional[Dict[str, str]] = None, job_map=None) -> dict:
    topo = store.topology
    # Tool -> the PHYSICAL extruder index that tool prints with, resolved through the ACTIVE map (the
    # frozen job map while a print is running, else the default map). A vendor macro that must address
    # the head a sliced tool will use reads this directly, e.g. the ZR-Ultra's probe-with-initial-tool:
    #   {% set idx = printer.openace.tool_extruder_index[INITIAL_TOOL|string] %}
    #   {% set heater = 'extruder' if idx == 0 else 'extruder%d' % idx %}
    # Without it a macro has to walk default_tool_map and heads itself, which is what led the vendor's
    # START_PRINT to read box_modify_t<n> and mesh with the wrong head (live 2026-09-22/23).
    assignments = job_map.assigned() if job_map is not None else store.default_map.assigned()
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
        "heads": [{"id": h.id, "extruder": h.extruder, "extruder_index": h.extruder_index, "feed": h.feed,
                   "toolhead_sensor": h.toolhead_sensor} for h in topo.heads.values()],
        "units": [{"id": u.id, "generation": u.generation, "binding": u.binding, "slots": u.slots,
                   "name": store.unit_names.get(u.id, u.id)} for u in topo.units.values()],
        "destinations": [_dest(d) for d in topo.destinations()],
        "default_tool_map": {str(t): _dest(d) for t, d in sorted(store.default_map.assigned().items())},
        "tool_extruder_index": {str(t): topo.heads[d.head].extruder_index
                                for t, d in sorted(assignments.items()) if d.head in topo.heads},
        "tool_head": {str(t): d.head for t, d in sorted(assignments.items())},
        "inventory": {k: _ident(v) for k, v in store.identities.items()},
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
