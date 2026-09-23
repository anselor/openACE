"""Editing command semantics (spec section 4).

Commit protocol (transactional): build a candidate state and a candidate revision, hand the SERIALISED
candidate to `persist`, and only swap the candidate into the live store if `persist` returned without
raising. A write failure therefore leaves the live, in-memory state and the revision exactly as they were,
and the caller is told why.

Three distinct failures, kept distinct because they need different answers:

1. **A malformed `openace_state` value.** The variable parsed as a Python literal but is not a document
   openACE understands. Status reports `persistence = "corrupt"`, defaults are loaded, and every editing
   command is refused until `OPENACE_RESET_STATE FORCE=1` deliberately discards it. openACE never
   overwrites the evidence on its own.
2. **An unparseable `save_variables` file.** `SaveVariables.loadVariables` raises at config time, so
   **Klipper refuses to start and openACE never loads**: there is nothing openACE can do about this case
   and it must not pretend otherwise. The user restores the file from the copy `install/install.sh` took
   before its first write (recorded in the install manifest with its sha256).
3. **A failed write.** `save_variables` rewrites the whole file in place (`open(filename, "w")` then
   `configparser.write`, klippy/extras/save_variables.py) — not an atomic replacement — so after a failure
   openACE makes **no claim about the file's contents**; it may be intact, truncated or partially written.
   openACE reports the failure, leaves the in-memory state unchanged, and does not retry automatically.

On the ZR-Ultra the file is shared with vendor state (`box_modify_t0..3`, `current_extruder`, ...), so
every openACE save rewrites the vendor's variables too; that is why case 3 is stated this plainly and why
`OPENACE_RESET_STATE` goes through `SAVE_VARIABLE`, which preserves every other variable.
"""
import re
from dataclasses import dataclass
from typing import Callable, List, Optional

from ..model.guards import check_wiring_change
from ..model.loaded import FilamentIdentity
from ..model.maps import DefaultToolMap, MapError
from ..model.topology import Destination, TopologyError
from .state_store import StateStore

_COLOR = re.compile(r"^#?([0-9A-Fa-f]{6})([0-9A-Fa-f]{2})?$")

NO_PERSISTENCE = ("persistence is not configured: add [save_variables] to printer.cfg "
                  "(install/install.sh reuses one if the config tree already has it, and appends one "
                  "otherwise) and restart Klipper; configuration is read-only until then")
CORRUPT_STATE = ("the stored openace_state could not be read, so openACE started from defaults and left the "
                 "stored value alone; configuration is read-only until OPENACE_RESET_STATE FORCE=1 discards "
                 "it (that rewrites only the openace_state variable and leaves every other saved variable "
                 "untouched)")


class EditError(Exception):
    """Raised at the pure Editor boundary when HEAD/UNIT/SLOT do not form a valid destination: exactly one
    of (HEAD alone = a direct head) or (HEAD + UNIT + SLOT) is valid. The gcode command layer
    (klipper/extras/openace.py) performs the same validation up front and turns it into a named
    `gcmd.error` before an inconsistent combination would ever reach here; this exists so the Editor
    itself never accepts (or silently misconstructs, e.g. via `Destination.__str__`'s `%d`) a destination
    a caller could not have built through the command layer."""


def check_destination_args(unit: Optional[str], slot: Optional[int]) -> None:
    """Validate a (UNIT, SLOT) pair the way every destination-taking Editor command must: UNIT requires an
    integer SLOT >= 0, and SLOT without UNIT is meaningless (there is nothing for it to index into)."""
    if unit is None:
        if slot is not None:
            raise EditError("SLOT=%r given without UNIT; SLOT only makes sense together with UNIT" % (slot,))
        return
    if slot is None:
        raise EditError("UNIT=%s given without SLOT; a unit destination needs an integer SLOT >= 0" % unit)
    if isinstance(slot, bool) or not isinstance(slot, int) or slot < 0:
        raise EditError("SLOT must be a non-negative integer, got %r" % (slot,))


@dataclass(frozen=True)
class EditResult:
    ok: bool
    message: str


def normalize_color(text: str) -> Optional[str]:
    if not text:
        return ""
    m = _COLOR.match(text.strip())
    return "#" + m.group(1).upper() if m else None


class Editor:
    def __init__(self, store: StateStore, busy_heads: Callable[[], List[str]], job_active: Callable[[], bool],
                 persist: Optional[Callable[[str, int], None]] = None,
                 read_only_reason: Optional[str] = None) -> None:
        self.store = store
        self._busy = busy_heads
        self._job = job_active
        self._persist = persist
        self.read_only_reason = read_only_reason

    # ----- helpers -----
    def _copies(self):
        return self.store.copies()

    def _commit(self, topo, default_map, identities, unit_names, layout, msg: str) -> EditResult:
        if self.read_only_reason:
            return EditResult(False, self.read_only_reason)
        violations = check_wiring_change(topo, default_map, self.store.loaded, self._job(), self._busy())
        if violations:
            return EditResult(False, "; ".join(violations))
        revision = self.store.config_revision + 1
        if self._persist is not None:
            literal = self.store.candidate_literal(topo, default_map, identities, unit_names, layout)
            try:
                self._persist(literal, revision)
            except Exception as e:
                # No claim about the file: save_variables rewrites it in place, so it may be intact,
                # truncated or partly written. Only the in-memory state is known to be unchanged.
                return EditResult(False, "persist failed, so nothing was applied: %s. The in-memory "
                                         "configuration is unchanged; the state file's contents are "
                                         "unknown and openACE will not retry on its own" % e)
        self.store.apply(topo, default_map, identities, unit_names, layout, revision)
        return EditResult(True, msg)

    # ----- commands -----
    def wire(self, head: str, unit: str, slots: List[int]) -> EditResult:
        topo, dm, ids, names, layout = self._copies()
        try:
            topo.wire(head, unit, slots)
        except TopologyError as e:
            return EditResult(False, str(e))
        return self._commit(topo, dm, ids, names, layout, "wired %s <- %s slots %s" % (head, unit, slots))

    def unwire(self, head: str, unit: Optional[str] = None) -> EditResult:
        topo, dm, ids, names, layout = self._copies()
        try:
            topo.unwire(head, unit)
        except TopologyError as e:
            return EditResult(False, str(e))
        for tool, d in sorted(dm.assigned().items()):
            if not topo.has_destination(d):
                return EditResult(False, "T%d still maps to %s; unmap it first (OPENACE_UNMAP_TOOL)" % (tool, d))
        return self._commit(topo, dm, ids, names, layout,
                            "unwired %s%s" % (head, " from %s" % unit if unit else ""))

    def map_tool(self, tool: int, head: str, unit: Optional[str], slot: Optional[int]) -> EditResult:
        check_destination_args(unit, slot)
        topo, dm, ids, names, layout = self._copies()
        d = Destination(head, unit, slot)
        try:
            dm.assign(tool, d, topo)
        except MapError as e:
            return EditResult(False, str(e))
        return self._commit(topo, dm, ids, names, layout, "T%d -> %s" % (tool, d))

    def unmap_tool(self, tool: int) -> EditResult:
        topo, dm, ids, names, layout = self._copies()
        dm.unassign(tool)
        return self._commit(topo, dm, ids, names, layout, "T%d unassigned" % tool)

    def map_default(self, layout: str = "head_major") -> EditResult:
        topo, dm, ids, names, _ = self._copies()
        try:
            dm.regenerate(topo, layout)
        except MapError as e:
            return EditResult(False, str(e))
        return self._commit(topo, dm, ids, names, layout,
                            "default map regenerated (%s): %d tools" % (layout, len(dm.assigned())))

    def set_filament(self, head: str, unit: Optional[str], slot: Optional[int], material: str, color: str,
                     temp: int, bed: int, name: str, spool_id: Optional[int], override: bool,
                     rfid_present: bool) -> EditResult:
        check_destination_args(unit, slot)
        d = Destination(head, unit, slot)
        if not self.store.topology.has_destination(d):
            return EditResult(False, "%s is not a wired destination" % d)
        if rfid_present and not override:
            return EditResult(False, "%s has RFID data; add OVERRIDE=1 to replace it" % d)
        norm = normalize_color(color)
        if norm is None:
            return EditResult(False, "COLOR must be RRGGBB or #RRGGBB, got %r" % color)
        key = d.head if d.is_direct else "%s:%d" % (d.unit, d.slot)
        topo, dm, ids, names, layout = self._copies()
        ids[key] = FilamentIdentity(material, norm, int(temp), int(bed), name or "", spool_id, None, "user")
        return self._commit(topo, dm, ids, names, layout, "%s = %s %s %dC" % (d, material, norm, int(temp)))

    def patch_filament(self, head: str, unit: Optional[str], slot: Optional[int], material: Optional[str] = None,
                       color: Optional[str] = None, override: bool = False, rfid_present: bool = False) -> EditResult:
        """Change ONE field of a destination's identity and keep every other one (Orca interop,
        2026-09-22: AFC's lane-keyed SET_COLOR / SET_MATERIAL). Same RFID/override rule, same
        transactional commit as `set_filament`. A fresh destination gets the field with temperature 0
        (= unknown): nothing invents a heating policy, and selection still refuses without a temperature
        from OPENACE_SET_FILAMENT TEMP= or the slicer's expectations."""
        check_destination_args(unit, slot)
        d = Destination(head, unit, slot)
        if not self.store.topology.has_destination(d):
            return EditResult(False, "%s is not a wired destination" % d)
        if rfid_present and not override:
            return EditResult(False, "%s has RFID data; add OVERRIDE=1 to replace it" % d)
        key = d.head if d.is_direct else "%s:%d" % (d.unit, d.slot)
        topo, dm, ids, names, layout = self._copies()
        current = ids.get(key, FilamentIdentity())
        norm = current.color
        if color is not None:
            norm = normalize_color(color)
            if norm is None:
                return EditResult(False, "COLOR must be RRGGBB or #RRGGBB, got %r" % color)
        ids[key] = FilamentIdentity(current.material if material is None else material, norm,
                                    current.nozzle_temp, current.bed_temp, current.name, current.spool_id,
                                    current.weight, "user")
        note = "" if ids[key].nozzle_temp else (" (no temperature yet: set OPENACE_SET_FILAMENT TEMP= or let the "
                                                 "slicer expectations supply it)")
        return self._commit(topo, dm, ids, names, layout, "%s = %s %s%s" % (d, ids[key].material, norm, note))

    def rename_unit(self, unit: str, name: str) -> EditResult:
        if unit not in self.store.topology.units:
            return EditResult(False, "unknown unit %s" % unit)
        topo, dm, ids, names, layout = self._copies()
        names[unit] = name
        return self._commit(topo, dm, ids, names, layout, "%s named %r" % (unit, name))


def resolve_lane_key(text: str, default: DefaultToolMap):
    """AFC-style LANE= value -> (tool, destination) through the DEFAULT map (lane_data is the inventory).
    Accepted forms: the published key `openace_tool_<n>`, `T<n>`, or a bare `<n>`. `(None, None, why)`
    when the text is not one of those or the tool is unassigned."""
    raw = (text or "").strip()
    body = raw
    for prefix in ("openace_tool_", "T", "t"):
        if body.startswith(prefix) and body[len(prefix):].isdigit():
            body = body[len(prefix):]
            break
    if not body.isdigit():
        return None, None, ("LANE %r is not an openACE lane: use the published key openace_tool_<n>, T<n> or <n>" % raw)
    tool = int(body)
    d = default.get(tool)
    if d is None:
        return tool, None, "T%d is unassigned; assign it with OPENACE_MAP_TOOL first" % tool
    return tool, d, ""
