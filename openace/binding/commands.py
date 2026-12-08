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

from ..domain.purge_rule import colour_text
from ..model.guards import check_route_change
from ..model.labels import slot_label, unit_title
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
    code: str = ""      # a stable reason for a refusal a caller may act on; "" otherwise


COLOR_FORMS = "RRGGBB, or RRGGBB00 for clear filament"


def normalize_color(text: str) -> Optional[str]:
    """`#RRGGBB`, `#RRGGBB00` for clear filament (COLOR-01: Orca's alpha 0; any other alpha byte is
    dropped), "" for none, or None when unreadable."""
    if not text:
        return ""
    m = _COLOR.match(text.strip())
    if not m:
        return None
    alpha = (m.group(2) or "").upper()
    return "#" + m.group(1).upper() + ("00" if alpha == "00" else "")


class SlotRowsRefused(Exception):
    """`assign_slot_rows` could not place a row; the text is the refusal a person reads."""


def assign_slot_rows(dm, topo, rows, letters):
    """Apply (unit, slot, head) rows to the candidate tool map `dm` and topology `topo`; head None
    unassigns. A slot tools already use keeps those tools, moved to the new head; a slot nothing
    uses gets the lowest free tool number. Returns one line per row, labelled with `letters`.
    Shared by `Editor.assign_slots` and unit adoption, so both allocate tool numbers one way."""
    users = lambda unit, slot: sorted(t for t, d in dm.assigned().items()
                                      if not d.is_direct and d.unit == unit and d.slot == slot)
    moves, said = [], []
    for unit, slot, head in rows:               # free everything first: a move must not collide
        tools = users(unit, slot)
        for tool in tools:
            dm.unassign(tool, topo)
        moves.append((unit, slot, head, tools))
    for unit, slot, head, tools in moves:
        if head is None:
            said.append("%s unassigned" % slot_label(letters, unit, slot))
            continue
        if not tools:
            taken = set(dm.assigned())
            free = next((n for n in range(int(dm.max_tools)) if n not in taken), None)
            if free is None:
                raise SlotRowsRefused("no free tool is left for %s" % slot_label(letters, unit, slot))
            tools = [free]
        for tool in tools:
            dm.assign(tool, Destination(head, unit, slot), topo)
        said.append("%s -> %s" % (slot_label(letters, unit, slot), head))
    return said


class Editor:
    def __init__(self, store: StateStore, busy_heads: Callable[[], List[str]], job_active: Callable[[], bool],
                 persist: Optional[Callable[[str, int], None]] = None,
                 read_only_reason: Optional[str] = None,
                 identity_edits_allowed: Optional[Callable[[], bool]] = None) -> None:
        self.store = store
        self._busy = busy_heads
        self._job = job_active
        self._persist = persist
        self.read_only_reason = read_only_reason
        self._identity_edits_allowed = identity_edits_allowed or (lambda: False)

    # ----- helpers -----
    def _copies(self):
        return self.store.copies()

    def route_violations(self, topo, identity_only=False) -> List[str]:
        """Why the candidate topology `topo` may not replace the live one right now, or []."""
        return check_route_change(self.store.topology, topo, self.store.loaded,
                                  self._job() and not (identity_only and self._identity_edits_allowed()),
                                  self._busy())

    def _commit(self, topo, default_map, identities, unit_names, layout, msg: str,
                identity_only=False) -> EditResult:
        if self.read_only_reason:
            return EditResult(False, self.read_only_reason)
        # Compare the routes BEFORE and AFTER, so the guard knows exactly which heads an edit changed: a
        # remap on h2 must not be blocked by work on h0 (Codex, 2026-09-24).
        violations = self.route_violations(topo, identity_only)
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
    def map_tool(self, tool: int, head: str, unit: Optional[str], slot: Optional[int]) -> EditResult:
        check_destination_args(unit, slot)
        topo, dm, ids, names, layout = self._copies()
        d = Destination(head, unit, slot)
        try:
            dm.assign(tool, d, topo)
        except MapError as e:
            return EditResult(False, str(e))
        return self._commit(topo, dm, ids, names, layout, "T%d -> %s" % (tool, d))

    def map_tools(self, expected_revision, changes) -> EditResult:
        """Several tool rows as ONE edit: all applied and saved together or none, so a reviewed change
        (a slot moved to another head, with every tool that uses it) never exists half-applied.
        `changes` rows: {"tool", "head", "unit", "slot"} to assign, {"tool", "remove": True} to
        unassign. Refused unless `expected_revision` is the configuration the review was made against."""
        if type(expected_revision) is not int or expected_revision != self.store.config_revision:
            return EditResult(False, "the configuration changed since this edit was reviewed "
                                     "(revision %s, now %d); read it again" % (expected_revision,
                                                                             self.store.config_revision),
                              "stale_revision")
        if not isinstance(changes, (list, tuple)) or not changes:
            return EditResult(False, "no tool changes were given")
        topo, dm, ids, names, layout = self._copies()
        said = []
        try:
            removals = [row for row in changes if isinstance(row, dict) and row.get("remove")]
            assigns = [row for row in changes if isinstance(row, dict) and not row.get("remove")]
            if len(removals) + len(assigns) != len(changes):
                return EditResult(False, "each tool change must be a mapping")
            for row in removals:                      # removals first: they free slots and heads
                dm.unassign(int(row["tool"]), topo)
                said.append("T%d unassigned" % int(row["tool"]))
            for row in assigns:
                unit, slot = row.get("unit"), row.get("slot")
                check_destination_args(unit, slot)
                d = Destination(row["head"], unit, slot)
                dm.assign(int(row["tool"]), d, topo)
                said.append("T%d -> %s" % (int(row["tool"]), d))
        except (MapError, TopologyError, EditError, KeyError, TypeError, ValueError) as e:
            return EditResult(False, str(e) or type(e).__name__)
        return self._commit(topo, dm, ids, names, layout, "; ".join(said))

    def assign_slots(self, expected_revision, changes) -> EditResult:
        """Say which head each slot feeds, as ONE edit, without the caller naming tool numbers (owner,
        2026-11-27: "It would be better for openACE to manage Tn assignments"; the screen shows slots
        and heads only). `changes` rows: {"unit", "slot", "head"}; head None unassigns the slot.

        A slot that tools already use keeps those tools, moved to the new head. A slot nothing uses
        gets the lowest free tool number. Refused unless `expected_revision` is current."""
        if type(expected_revision) is not int or expected_revision != self.store.config_revision:
            return EditResult(False, "the configuration changed since this edit was reviewed "
                                     "(revision %s, now %d); read it again" % (expected_revision,
                                                                             self.store.config_revision),
                              "stale_revision")
        if not isinstance(changes, (list, tuple)) or not changes:
            return EditResult(False, "no slot assignments were given")
        topo, dm, ids, names, layout = self._copies()
        try:
            rows = []
            for row in changes:
                if not isinstance(row, dict):
                    return EditResult(False, "each slot assignment must be a mapping")
                unit, slot, head = row.get("unit"), row.get("slot"), row.get("head")
                if type(slot) is not int or not isinstance(unit, str) or not unit:
                    return EditResult(False, "each slot assignment needs a unit and a whole-number slot")
                check_destination_args(unit, slot)
                rows.append((unit, slot, head or None))
            if len({(u, sl) for u, sl, _h in rows}) != len(rows):
                return EditResult(False, "a slot is named twice in this edit")
            said = assign_slot_rows(dm, topo, rows, getattr(self.store, "unit_letters", None))
        except SlotRowsRefused as e:
            return EditResult(False, str(e))
        except (MapError, TopologyError, EditError, KeyError, TypeError, ValueError) as e:
            return EditResult(False, str(e) or type(e).__name__)
        return self._commit(topo, dm, ids, names, layout, "; ".join(said))

    def unmap_tool(self, tool: int) -> EditResult:
        topo, dm, ids, names, layout = self._copies()
        try:
            dm.unassign(tool, topo)                  # the routes are rebuilt from the tools that remain
        except (MapError, TopologyError) as e:
            return EditResult(False, str(e))
        return self._commit(topo, dm, ids, names, layout, "T%d unassigned" % tool)

    def _source(self, head, unit, slot):
        """(identity key, label for messages, error) for a filament SOURCE.

        2026-09-24: identity belongs to the source, not to a route. An ACE slot is its unit and slot,
        labelled whether or not a tool uses it yet, because a configuration screen will want to say what
        is in a slot before assigning it anywhere. A hand-fed source is its head. When a HEAD is named
        alongside a slot, it must agree with the head that slot's tools route it to -- never quietly win.
        """
        check_destination_args(unit, slot)
        topo = self.store.topology
        if unit is None:
            if not head or head not in topo.heads:
                return None, None, "HEAD=%r is not a configured head" % (head,)
            return head, "%s (by hand)" % head, None
        if head and head not in topo.heads:
            # A HEAD beside an unrouted slot creates no relationship, but a typo must still be caught
            # rather than silently succeeding (Codex, 2026-09-24).
            return None, None, "HEAD=%r is not a configured head" % (head,)
        if unit not in topo.units:
            return None, None, "unit %s is not configured" % unit
        if not 0 <= slot < topo.units[unit].slots:
            return None, None, "slot %d out of range for unit %s" % (slot, unit)
        routed_to = topo.head_for_slot(unit, slot)
        if head and routed_to is not None and routed_to != head:
            return None, None, ("%s:%d feeds %s, not %s; omit HEAD, or name the head its tools use"
                                % (unit, slot, routed_to, head))
        label = "%s:%d" % (unit, slot) + (" -> %s" % routed_to if routed_to else " (no tool uses it yet)")
        return "%s:%d" % (unit, slot), label, None

    def _source_busy(self, key):
        """Why the source `key` may not be relabelled right now, or "".

        An operation in progress depends on the identity of the source it is using -- its temperature
        above all. The old guard blocked EVERY edit while any head was busy; the route guard that replaced
        it (2026-09-24) blocks only route changes on changed heads, which is right for routing but left
        identity edits unguarded. This restores the protection for exactly the sources that need it: the
        ones whose head is busy. An unrouted slot reaches no head, so nothing can be using it."""
        topo = self.store.topology
        if ":" in key:
            unit, slot = key.rsplit(":", 1)
            head = topo.head_for_slot(unit, int(slot))
        else:
            head = key
        if head is None:
            return ""
        for entry in self._busy():
            busy_head, reason = entry if isinstance(entry, tuple) else (entry, "has a load/unload/swap in progress")
            if busy_head == head:
                return ("head %s %s; filament changes to its sources are rejected until it is released"
                        % (head, reason))
        return ""

    def set_filament(self, head: str, unit: Optional[str], slot: Optional[int], material: str, color: str,
                     temp: int, bed: int, name: str, spool_id: Optional[int], override: bool,
                     rfid_present: bool, vendor: str = "", line: str = "", color_name: str = "") -> EditResult:
        check_destination_args(unit, slot)
        if name and (vendor or line or color_name):
            return EditResult(False, "give NAME, or VENDOR/LINE/COLOR_NAME, not both: the name is built "
                                     "from the parts as <maker> <line> <material> <colour>")
        key, label, error = self._source(head, unit, slot)
        if error:
            return EditResult(False, error)
        busy = self._source_busy(key)
        if busy:
            return EditResult(False, busy)
        if rfid_present and not override:
            return EditResult(False, "%s has RFID data; add OVERRIDE=1 to replace it" % label)
        norm = normalize_color(color)
        if norm is None:
            return EditResult(False, "COLOR must be %s, got %r" % (COLOR_FORMS, color))
        topo, dm, ids, names, layout = self._copies()
        ids[key] = FilamentIdentity(material, norm, int(temp), int(bed), name or "", spool_id, None, "user",
                                    vendor or "", line or "", color_name or "")
        shown = ids[key].display_name() or material
        return self._commit(topo, dm, ids, names, layout,
                            "%s = %s %s %dC" % (label, shown, colour_text(norm), int(temp)),
                            identity_only=True)

    def patch_filament(self, head: str, unit: Optional[str], slot: Optional[int], material: Optional[str] = None,
                       color: Optional[str] = None, override: bool = False, rfid_present: bool = False) -> EditResult:
        """Change ONE field of a destination's identity and keep every other one (Orca interop,
        2026-09-22: AFC's lane-keyed SET_COLOR / SET_MATERIAL). Same RFID/override rule, same
        transactional commit as `set_filament`. A fresh destination gets the field with temperature 0
        (= unknown): nothing invents a heating policy, and selection still refuses without a temperature
        from OPENACE_SET_FILAMENT TEMP= or the slicer's expectations."""
        key, label, error = self._source(head, unit, slot)
        if error:
            return EditResult(False, error)
        busy = self._source_busy(key)
        if busy:
            return EditResult(False, busy)
        if rfid_present and not override:
            return EditResult(False, "%s has RFID data; add OVERRIDE=1 to replace it" % label)
        topo, dm, ids, names, layout = self._copies()
        current = ids.get(key, FilamentIdentity())
        norm = current.color
        if color is not None:
            norm = normalize_color(color)
            if norm is None:
                return EditResult(False, "COLOR must be %s, got %r" % (COLOR_FORMS, color))
        ids[key] = FilamentIdentity(current.material if material is None else material, norm,
                                    current.nozzle_temp, current.bed_temp, current.name, current.spool_id,
                                    current.weight, "user", current.vendor, current.line, current.color_name)
        note = "" if ids[key].nozzle_temp else (" (no temperature yet: set OPENACE_SET_FILAMENT TEMP= or let the "
                                                 "slicer expectations supply it)")
        return self._commit(topo, dm, ids, names, layout,
                            "%s = %s %s%s" % (label, ids[key].material, colour_text(norm), note),
                            identity_only=True)

    def rename_unit(self, unit: str, name: str) -> EditResult:
        if unit not in self.store.topology.units:
            return EditResult(False, "unknown unit %s" % unit)
        topo, dm, ids, names, layout = self._copies()
        name = str(name or "").strip()
        title = unit_title(getattr(self.store, "unit_letters", None), unit)
        if name:
            names[unit] = name
            message = "%s named %r" % (title, name)
        else:
            # An empty name removes the description: nothing is stored (owner, 2026-11-29).
            names.pop(unit, None)
            message = "%s: description removed" % title
        return self._commit(topo, dm, ids, names, layout, message)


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
