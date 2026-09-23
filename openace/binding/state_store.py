"""Runtime state held by the binding: default map, identities, loaded registry, unit names, revisions.

Every edit is prepared as a candidate and only applied after it has been persisted (see commands.Editor),
so this class exposes `candidate_literal()` (serialise a proposed state) separately from `apply()`.
"""
import copy
from typing import Dict, List, Optional

from ..model.loaded import FilamentIdentity, LoadedRegistry
from ..model.maps import DefaultToolMap
from ..model.persistence import (FEATURE_LEVEL, PersistenceError, RuntimeState, document_feature_level,
                                 from_document, to_document, unrecognized_document_paths,
                                 validated_learned_path)
from ..model.topology import Topology, TopologyError


class StateStore:
    """(phase 3) also remembers, per unit, the identity last observed on its binding, so a replacement
    can be recognised after a restart rather than only within one session (R9)."""

    def __init__(self, topology: Topology, max_tools: int) -> None:
        self.topology = topology
        self.default_map = DefaultToolMap(max_tools)
        self.identities = {}  # type: Dict[str, FilamentIdentity]
        self.unit_names = {}  # type: Dict[str, str]
        self.unit_identities = {}  # type: Dict[str, Dict[str, Optional[str]]]
        self.learned_paths = {}  # type: Dict[str, dict]
        self.loaded = LoadedRegistry(list(topology.heads))
        self.layout = "head_major"
        self.config_revision = 0
        self.document_status = "empty"      # "empty" | "ok" | "corrupt" | "incompatible"
        self._write_loss_warning = None  # type: Optional[str]

    # ----- persistence -----
    def load_document(self, doc: Optional[dict]) -> List[str]:
        """`doc` is `sv.allVariables.get(STATE_KEY)`: `None` means the key is genuinely ABSENT (a fresh
        install, nothing saved yet -- `document_status` is "empty"). Anything else is PRESENT, even a
        falsy value like `[]`, `False`, `0` or `""` -- `ast.literal_eval`'d straight from the saved
        variables file, so a present-but-falsy value is exactly as malformed as any other value that is
        not the document openACE wrote, and must be reported "corrupt", never silently treated the same
        as no saved state at all."""
        # A StateStore normally loads once, but keeping this method self-contained prevents a warning
        # from an earlier document being repeated before a later document's write.
        self._write_loss_warning = None
        warnings = []  # type: List[str]
        if doc is None:
            self.document_status = "empty"
            return warnings
        try:
            st = from_document(doc)
        except PersistenceError as e:
            self.document_status = "corrupt"
            evidence = repr(doc)
            if len(evidence) > 200:
                evidence = evidence[:200] + "...(truncated)"
            return ["openace_state unreadable, starting from defaults (loaded state unknown; the stored "
                    "document is left untouched so it can be inspected): %s [value: %s]" % (e, evidence)]
        source_features = document_feature_level(doc)
        if source_features > FEATURE_LEVEL:
            paths = unrecognized_document_paths(doc)
            named = (" Unrecognised fields that this build will drop: %s."
                     % ", ".join(paths)) if paths else (
                         " This build cannot name any unrecognised field; the newer level may change "
                         "semantics it does not understand.")
            self._write_loss_warning = (
                "openace_state feature level %d is newer than this build's level %d. Recognised state "
                "was loaded, but the first state write by this older build will replace the document "
                "with its fixed field set and discard unsupported data.%s"
                % (source_features, FEATURE_LEVEL, named))
            warnings.append(self._write_loss_warning)
        max_tools = self.default_map.max_tools
        incompatible = sorted(tool for tool in st.default_map if not 0 <= tool < max_tools)
        if incompatible:
            # Do NOT partially restore: an assignment nothing in the current configuration can hold is a
            # reason to distrust the whole document, not to load everything except that one tool. Leave the
            # store at its just-constructed configured defaults (nothing above has mutated it yet) and the
            # document untouched on disk -- exactly the same "openACE decides, the file is evidence" rule
            # `document_status == "corrupt"` already follows.
            self.document_status = "incompatible"
            offending = ", ".join("T%d" % t for t in incompatible)
            return ["openace_state assigns %s above the configured max_virtual_tools=%d (loaded configured "
                    "defaults instead; the stored document is left untouched): raise max_virtual_tools to "
                    "cover %s, or run OPENACE_RESET_STATE FORCE=1 to discard the stored assignments"
                    % (offending, max_tools, offending)]
        for (unit, slot), head in sorted(st.wiring.items()):
            if unit not in self.topology.units or head not in self.topology.heads:
                warnings.append("dropped wiring %s:%d -> %s (not in config)" % (unit, slot, head))
                continue
            try:
                current = [s for (u, s), h in self.topology.wiring.items() if u == unit and h == head]
                self.topology.wire(head, unit, current + [slot])
            except TopologyError as e:
                warnings.append("dropped wiring %s:%d -> %s: %s" % (unit, slot, head, e))
        for tool, d in sorted(st.default_map.items()):
            if self.topology.has_destination(d):
                self.default_map.assign(tool, d, self.topology)
            else:
                warnings.append("dropped default map T%d -> %s (destination no longer wired)" % (tool, d))
        self.identities = dict(st.identities)
        self.unit_names = {u: n for u, n in st.unit_names.items() if u in self.topology.units}
        self.unit_identities = {u: dict(v) for u, v in st.unit_identities.items()
                                if u in self.topology.units}
        for unit in sorted(set(st.unit_names) - set(self.topology.units)):
            warnings.append("dropped display name for unknown unit %s" % unit)
        for head, load in st.loads.items():
            if head in self.topology.heads:
                self.loaded.set(head, load)
        self.learned_paths = {}
        raw_cache = doc.get("learned_paths", {})
        if not isinstance(raw_cache, dict):
            warnings.append("dropped malformed learned_paths cache; learned clearance unavailable")
        else:
            # `st.learned_paths` is already validated and keyed by head; anything in the raw cache that
            # did not survive is reported. Slot-keyed pre-release entries are deliberately not migrated.
            for key, entry in st.learned_paths.items():
                if self._learned_path_wired(key, entry):
                    self.learned_paths[key] = dict(entry)
                else:
                    warnings.append("dropped learned path %r (head not configured)" % (key,))
            kept = set(self.learned_paths)
            for key in raw_cache:
                head = raw_cache[key].get("head", key) if isinstance(raw_cache[key], dict) else None
                if head not in kept:
                    warnings.append("dropped learned path %r (invalid cache or head not configured)" % (key,))
        self.loaded.demote_to_persisted()
        self.layout = st.layout
        self.document_status = "ok"
        return warnings

    def take_write_loss_warning(self):
        """Repeat a newer-feature warning immediately before the first destructive downgrade write."""
        warning, self._write_loss_warning = self._write_loss_warning, None
        return warning

    def snapshot(self) -> RuntimeState:
        return RuntimeState(dict(self.topology.wiring), self.default_map.assigned(), dict(self.identities),
                            self.loaded.all(), self.layout, dict(self.unit_names),
                            dict(self.unit_identities), copy.deepcopy(self.learned_paths))

    # ----- learned clearance observations (persist first, then cache-only apply) -----
    def _learned_path_wired(self, key, entry) -> bool:
        return entry["head"] == key and key in self.topology.heads

    def read_learned_path(self, head, fingerprint):
        """The head's saved hub clearance when its geometry fingerprint still matches, else None.
        Keyed by head: every source wired to the head shares its hub (operator, 2026-09-19), and a
        spool change never touches it (operator, 2026-09-20)."""
        if self.document_status in ("corrupt", "incompatible"):
            return None
        try:
            entry = validated_learned_path(head, self.learned_paths.get(head))
        except (PersistenceError, ValueError, OverflowError):
            return None
        if not self._learned_path_wired(head, entry) or entry["fingerprint"] != fingerprint:
            return None
        return entry["clearance_mm"]

    read_learned_path_for_head = read_learned_path

    def learned_path_candidate(self, head, clearance, fingerprint) -> RuntimeState:
        if self.document_status in ("corrupt", "incompatible"):
            raise PersistenceError("cannot update learned paths while openace_state is %s" % self.document_status)
        entry = validated_learned_path(head, {"head": head, "clearance_mm": clearance,
                                            "fingerprint": fingerprint})
        if not self._learned_path_wired(head, entry):
            raise PersistenceError("learned path head %s is not configured" % head)
        candidate = self.snapshot()
        candidate.learned_paths[head] = entry
        # Internal transaction guard, intentionally absent from the serialized document. The caller
        # passes this same candidate after persistence; a config edit must not resurrect an old cache.
        candidate._learned_base_revision = self.config_revision
        return candidate

    def apply_learned_path(self, candidate: RuntimeState) -> None:
        """Apply only after successful persistence. Does not change configuration revision/state."""
        if (self.document_status in ("corrupt", "incompatible")
                or getattr(candidate, "_learned_base_revision", None) != self.config_revision):
            raise PersistenceError("learned path candidate is stale or state is not writable")
        updated = {}
        for key, value in candidate.learned_paths.items():
            entry = validated_learned_path(key, value)
            if not self._learned_path_wired(key, entry):
                raise PersistenceError("learned path source/head changed before apply")
            updated[key] = entry
        self.learned_paths = updated
        self.document_status = "ok"

    # ----- observed unit identity (phase 3, R9) -----
    def unit_identity(self, unit_id):
        return dict(self.unit_identities.get(unit_id, {}))

    def remember_unit_identity(self, unit_id, record) -> None:
        """Record what was observed. The caller persists separately: this is an observation about the
        hardware, and losing it costs a re-confirmation, not a wrong move."""
        self.unit_identities[unit_id] = dict(record)

    def to_literal(self) -> str:
        return repr(to_document(self.snapshot()))

    # ----- candidate handling (used by the Editor's persist-then-swap commit) -----
    def copies(self):
        """A deep copy of everything an edit may change."""
        return (copy.deepcopy(self.topology), copy.deepcopy(self.default_map), dict(self.identities),
                dict(self.unit_names), self.layout)

    def candidate_literal(self, topology, default_map, identities, unit_names, layout) -> str:
        # An edit's document keeps the learned clearances of heads that still exist (2026-09-20).
        kept = {k: copy.deepcopy(v) for k, v in self.learned_paths.items() if k in topology.heads}
        return repr(to_document(RuntimeState(dict(topology.wiring), default_map.assigned(), dict(identities),
                                             self.loaded.all(), layout, dict(unit_names),
                                             dict(self.unit_identities), kept)))

    def apply(self, topology, default_map, identities, unit_names, layout, revision: int) -> None:
        self.topology = topology
        self.default_map = default_map
        self.identities = identities
        self.unit_names = unit_names
        self.layout = layout
        self.config_revision = revision
        # Operator (2026-09-20): an edit keeps the learned clearances. Geometry changes are caught by
        # the route fingerprint (wiring, heads, units, paths); identity, map and name edits never
        # move the hub. Only a head that no longer exists loses its entry.
        self.learned_paths = {k: v for k, v in self.learned_paths.items() if k in topology.heads}
        self.document_status = "ok"
