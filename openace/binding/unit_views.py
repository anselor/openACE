"""REL-04 F1: the host's views of its units, derived once per set of unit snapshots.

`identity_view()` (configured identities, with each slot's own identity where none is configured) and
the slot presence map were rebuilt from fresh unit snapshots on every call: about nine times per unit
per status round. Each unit's overlay snapshot is now the same object until the unit's state or its
identities change, so both views are keyed on those snapshot objects (compared with `is`) and on the
identities mapping's items (compared with `==`, which is cheap when the entries are the same objects).

The items, not the mapping object, are the key: the coordinator writes an RFID identity into the
shared mapping in place (`coordinator/recovery.py`, SLOT_INSERTED), so the object alone would miss it.

**Shared views are read-only.** Every caller receives the same dict until an input changes; a caller
that needs a changed copy makes one. They stay plain dicts (a `MappingProxyType` would be dropped from
printer status by `_json_safe`).
"""
from typing import Any, Dict, List, Mapping, Optional, Tuple


def unit_snapshots(units: Mapping[str, Any]) -> List[Tuple[str, Optional[Any]]]:
    """[(unit id, its overlay snapshot or None when it raised)] for every runtime with a view."""
    rows = []
    for unit_id, runtime in units.items():
        view = getattr(runtime, "view", None)
        if view is None:
            continue
        try:
            rows.append((unit_id, view.snapshot()))
        except Exception:
            rows.append((unit_id, None))
    return rows


def _same_snapshots(a, b) -> bool:
    return len(a) == len(b) and all(x[0] == y[0] and x[1] is y[1] for x, y in zip(a, b))


class UnitViews:
    def __init__(self) -> None:
        self._identity = None      # (snapshots, identity items, view)
        self._presence = None      # (snapshots, view)

    def views(self, units: Mapping[str, Any], identities: Mapping[str, Any]):
        """(snapshots, identity view, presence) from ONE pass over the units' snapshots, for a caller
        that needs more than one of them (the editor key)."""
        snaps = unit_snapshots(units)
        return snaps, self._identity_for(snaps, identities), self._presence_for(snaps)

    def identity_view(self, units: Mapping[str, Any], identities: Mapping[str, Any]) -> Dict[str, Any]:
        return self._identity_for(unit_snapshots(units), identities)

    def presence(self, units: Mapping[str, Any]) -> Dict[str, Optional[bool]]:
        return self._presence_for(unit_snapshots(units))

    def _identity_for(self, snaps, identities):
        items = tuple(identities.items())
        cached = self._identity
        if cached is not None and _same_snapshots(cached[0], snaps) and cached[1] == items:
            return cached[2]
        view = dict(identities)
        for unit_id, snap in snaps:
            if snap is None:
                continue
            for slot in snap.slots:
                if slot.identity is not None:
                    view.setdefault("%s:%d" % (unit_id, slot.index), slot.identity)
        self._identity = (snaps, items, view)
        return view

    def _presence_for(self, snaps):
        cached = self._presence
        if cached is not None and _same_snapshots(cached[0], snaps):
            return cached[1]
        view = {}
        for unit_id, snap in snaps:
            if snap is None:
                continue
            for slot in snap.slots:
                view["%s:%d" % (unit_id, slot.index)] = slot.present if snap.connected else None
        self._presence = (snaps, view)
        return view
