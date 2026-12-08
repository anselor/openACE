"""Runtime state held by the binding: default map, identities, loaded registry, unit names, revisions.

Every edit is prepared as a candidate and only applied after it has been persisted (see commands.Editor),
so this class exposes `candidate_literal()` (serialise a proposed state) separately from `apply()`.
"""
import copy
from typing import Dict, List, Optional

from ..model.labels import assign_unit_letters
from ..model.loaded import FilamentIdentity, LoadedRegistry
from ..model.maps import DefaultToolMap, MapError
from ..model.persistence import (FEATURE_LEVEL, PersistenceError, RuntimeState, document_feature_level,
                                 from_document, to_document, unrecognized_document_paths,
                                 validated_slot_distance)
from ..model.loaded import route_key
from ..model.topology import DEFAULT_UNIT_SLOTS, Topology, TopologyError, Unit
from ..model.unit_settings import (DEFAULT_FEEDER_HOLD_MM, validated_registrations,
                                  validated_sources)


class StateStore:
    """(phase 3) also remembers, per unit, the identity last observed on its binding, so a replacement
    can be recognised after a restart rather than only within one session (R9)."""

    def __init__(self, topology: Topology, max_tools: int, registration_overrides=None,
                 source_overrides=None) -> None:
        self.topology = topology
        # A store built from a topology alone (core callers without a binding, and tests) takes the
        # topology's units as its registrations; the Klipper binding always passes its units as overrides.
        self._topology_units = dict(topology.units) if registration_overrides is None else {}
        self.registration_overrides = validated_registrations(
            {} if registration_overrides is None else registration_overrides)
        self.source_overrides = validated_sources({} if source_overrides is None else source_overrides)
        self.registrations = {}
        self.source_settings = {}
        self.default_map = DefaultToolMap(max_tools)
        self.identities = {}  # type: Dict[str, FilamentIdentity]
        self.unit_names = {}  # type: Dict[str, str]
        # Display letter per registered unit, saved with the document and stable once given.
        self.unit_letters = assign_unit_letters({}, topology.units)  # type: Dict[str, str]
        self.unit_identities = {}  # type: Dict[str, Dict[str, Optional[str]]]
        self.slot_distances = {}  # type: Dict[str, dict]
        self.tip_profiles = {}  # type: Dict[str, object]   # TipProfileBook.to_state() as saved (TIP-01)
        # Per unit: the dryer target a person had set before openACE lowered it for a print (see
        # persistence.RuntimeState.dryer_derated).
        self.dryer_derated = {}  # type: Dict[str, dict]
        # DRY-01: user drying profiles and each unit's humidity-drying plan (persistence.RuntimeState.drying).
        self.drying = {}  # type: Dict[str, dict]
        self.loaded = LoadedRegistry(list(topology.heads))
        self.layout = "head_major"
        self.config_revision = 0
        self.document_status = "empty"      # "empty" | "ok" | "corrupt" | "incompatible"
        self._write_loss_warning = None  # type: Optional[str]

    def _registrations_with_overrides(self, records):
        effective = {}
        for uid, unit in self._topology_units.items():
            kind, value = unit.binding.split(":", 1)
            effective[uid] = {"generation": unit.generation, "slots": unit.slots, kind: value}
        for uid, values in records.items():
            effective.setdefault(uid, {}).update(values)
        for uid, values in self.registration_overrides.items():
            effective.setdefault(uid, {}).update(values)
        return validated_registrations(effective)

    def _sources_with_overrides(self, records):
        effective = copy.deepcopy(records)
        for key, values in self.source_overrides.items():
            effective.setdefault(key, {}).update(values)
        result = validated_sources(effective)
        for values in result.values():
            if ("feeder_to_inlet_mm" in values and values["feeder_to_inlet_mm"] <=
                    values.get("feeder_hold_mm", DEFAULT_FEEDER_HOLD_MM)):
                raise PersistenceError("feeder_to_inlet_mm must exceed effective feeder_hold_mm")
        return result

    def effective_registrations(self):
        """Detached sparse configuration; absent fields are binding-owned defaults."""
        return self._registrations_with_overrides(self.registrations)

    def effective_source_settings(self, key=None):
        result = self._sources_with_overrides(self.source_settings)
        return result if key is None else result.get(key, {})

    def setting_origins(self, kind, key):
        return self.all_setting_origins(kind, (key,))[key]

    def all_setting_origins(self, kind, keys):
        """`setting_origins` for many keys at once. The configured registrations are validated ONCE
        here: per key, that validation covered every unit, so a status build asking per setting per
        unit was quadratic in units (REL-03)."""
        if kind not in ("registration", "source"):
            raise ValueError("setting kind must be registration or source")
        result = {}
        if not keys:
            return result   # nothing is validated for nothing asked: a status with no units never raises here
        if kind == "registration":
            stored, overrides = self.registrations, self.registration_overrides
            configured = self._registrations_with_overrides({})
        else:
            stored, overrides, configured = self.source_settings, self.source_overrides, {}
        for key in keys:
            origins = {name: "config" for name in configured.get(key, {})}
            origins.update({name: "persisted" for name in stored.get(key, {})})
            origins.update({name: "config" for name in overrides.get(key, {})})
            result[key] = origins
        return result

    def settings_inputs(self):
        """Everything effective settings, their origins and the slot inventory are computed from.

        Each is REPLACED when it changes and never edited in place (edits build a candidate from
        copies and `apply_*`/`load_document` assign the result), so an unchanged tuple, compared item
        by item with `is`, means unchanged settings. A cache keyed on this must hold the tuple itself:
        holding the objects keeps their ids from being reused."""
        return (self.registrations, self.source_settings, self.registration_overrides,
                self.source_overrides, self._topology_units, self.topology, self.topology.units)

    def _config_topology(self, registrations, sources):
        effective = self._registrations_with_overrides(registrations)
        units = {}
        for uid, record in effective.items():
            generation = record.get("generation", "ace2")
            assist = record.get("assist_mode", "buffer")
            if assist == "buffer" and record.get("stop_survives_disconnect"):
                raise PersistenceError("buffer regulation does not establish stop_survives_disconnect")
            bindings = [(kind, record[kind]) for kind in ("usb_serial", "usb_path") if record.get(kind)]
            if len(bindings) != 1:
                raise PersistenceError("unit %s requires exactly one USB binding" % uid)
            kind, value = bindings[0]
            units[uid] = Unit(uid, generation, "%s:%s" % (kind, value), record.get("slots", DEFAULT_UNIT_SLOTS))
        for key in self._sources_with_overrides(sources):
            uid, slot = key.rsplit(":", 1)
            if uid not in units or int(slot) >= units[uid].slots:
                raise PersistenceError("source %s is outside registered inventory" % key)
        return Topology(dict(self.topology.heads), units)

    def candidate_config(self, registrations, source_settings):
        """Prepare complete declared authority; caller owns guards, persistence and activation."""
        if self.document_status in ("corrupt", "incompatible"):
            raise PersistenceError("cannot edit configuration while openace_state is %s" % self.document_status)
        registrations = validated_registrations(registrations)
        source_settings = validated_sources(source_settings)
        topology = self._config_topology(registrations, source_settings)
        try:
            topology.rebuild_routes(self.default_map.assigned().values())
        except TopologyError as error:
            raise PersistenceError("configuration leaves dangling tools: %s" % error)
        candidate = self.snapshot()
        candidate.registrations = registrations
        candidate.source_settings = source_settings
        candidate.wiring = dict(topology.wiring)
        candidate.unit_names = {uid: name for uid, name in candidate.unit_names.items() if uid in topology.units}
        candidate.unit_identities = {uid: value for uid, value in candidate.unit_identities.items() if uid in topology.units}
        # Unit-is-its-UID 1.7: a unit registered now (OPENACE_UNIT_ADD / ADOPT) is saved as waiting for
        # its first firmware UID; that marker, not an empty identity, lets it take the first one it sees.
        for uid in sorted(set(topology.units) - set(self.topology.units)):
            candidate.unit_identities.setdefault(uid, {"location": None, "adapter": None, "device": None,
                                                       "awaiting_uid": True})
        # A removed unit gives its letter up; a newly registered one takes the lowest free letter, in
        # the same write that registers it. Every other unit keeps its letter.
        candidate.unit_letters = assign_unit_letters(candidate.unit_letters, topology.units)
        candidate._config_base_revision = self.config_revision
        return candidate

    def candidate_config_literal(self, candidate):
        self._validate_config_candidate(candidate)
        return repr(to_document(candidate))

    def _validate_config_candidate(self, candidate):
        if (self.document_status in ("corrupt", "incompatible")
                or getattr(candidate, "_config_base_revision", None) != self.config_revision):
            raise PersistenceError("configuration candidate is stale or state is not writable")
        topology = self._config_topology(validated_registrations(candidate.registrations),
                                         validated_sources(candidate.source_settings))
        try:
            topology.rebuild_routes(candidate.default_map.values())
        except TopologyError as error:
            raise PersistenceError("configuration leaves dangling tools: %s" % error)
        if candidate.default_map != self.default_map.assigned() or candidate.wiring != topology.wiring:
            raise PersistenceError("configuration candidate changed tool routes")
        return topology

    def configuration_topology(self, candidate):
        """Detached validated inventory/routes for binding-owned passive checks before save."""
        return self._validate_config_candidate(candidate)

    def apply_config(self, candidate, revision):
        """Apply after successful persistence; no I/O or runtime activation lives here."""
        topology = self._validate_config_candidate(candidate)
        self.topology = topology
        self.registrations = copy.deepcopy(candidate.registrations)
        self.source_settings = copy.deepcopy(candidate.source_settings)
        self.unit_names = dict(candidate.unit_names)
        self.unit_letters = assign_unit_letters(candidate.unit_letters, topology.units)
        self.unit_identities = copy.deepcopy(candidate.unit_identities)
        self.config_revision = revision
        self.document_status = "ok"

    # ----- adoption: a registration, its name and its slot assignments as ONE candidate -----
    def candidate_adoption(self, unit_id, registrations, name, assign, identity=None):
        """One candidate holding a newly registered unit, its custom name and its slot assignments.

        `registrations` is the complete saved set including `unit_id`. `assign(default_map, topology)`
        edits a detached tool map against the detached candidate topology and may raise to refuse.
        Nothing live is touched; the caller owns guards, the single save and activation."""
        candidate = self.candidate_config(registrations, self.source_settings)
        topology = self._config_topology(candidate.registrations, candidate.source_settings)
        default_map = copy.deepcopy(self.default_map)
        topology.rebuild_routes(default_map.assigned().values())
        assign(default_map, topology)
        topology.rebuild_routes(default_map.assigned().values())
        candidate.default_map = default_map.assigned()
        candidate.wiring = dict(topology.wiring)
        if name:
            candidate.unit_names[unit_id] = name
        if identity:
            # Unit-is-its-UID 1.7: the UID OPENACE_UNIT_ADOPT identified is saved with the registration.
            candidate.unit_identities[unit_id] = dict(identity)
        candidate._adoption = (topology, default_map)
        return candidate

    def _validate_adoption(self, candidate):
        if (self.document_status in ("corrupt", "incompatible")
                or getattr(candidate, "_config_base_revision", None) != self.config_revision
                or getattr(candidate, "_adoption", None) is None):
            raise PersistenceError("adoption candidate is stale or state is not writable")
        return candidate._adoption

    def candidate_adoption_literal(self, candidate):
        self._validate_adoption(candidate)
        return repr(to_document(candidate))

    def apply_adoption(self, candidate, revision):
        """Apply after successful persistence; no I/O or runtime activation lives here."""
        topology, default_map = self._validate_adoption(candidate)
        self.topology = topology
        self.default_map = default_map
        self.registrations = copy.deepcopy(candidate.registrations)
        self.unit_names = dict(candidate.unit_names)
        self.unit_letters = assign_unit_letters(candidate.unit_letters, topology.units)
        self.unit_identities = copy.deepcopy(candidate.unit_identities)
        self.config_revision = revision
        self.document_status = "ok"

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
            self.topology = self._config_topology(self.registrations, self.source_settings)
            self.unit_letters = assign_unit_letters(self.unit_letters, self.topology.units)
            self.document_status = "empty"
            return warnings
        try:
            st = from_document(doc)
            restored_topology = self._config_topology(st.registrations, st.source_settings)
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
        self.topology = restored_topology
        self.registrations = copy.deepcopy(st.registrations)
        self.source_settings = copy.deepcopy(st.source_settings)
        restored = DefaultToolMap(max_tools)
        for tool, d in sorted(st.default_map.items()):
            try:
                restored.assign(tool, d, self.topology)
            except (MapError, TopologyError) as e:
                warnings.append("dropped default map T%d -> %s: %s" % (tool, d, e))
        self.default_map = restored
        derived = dict(self.topology.wiring)
        stored = dict(st.wiring)
        if stored != derived:
            for key, head in sorted(stored.items()):
                if key not in derived:
                    warnings.append("dropped stored wiring %s:%d -> %s (no tool declares that route)"
                                    % (key[0], key[1], head))
                elif derived[key] != head:
                    warnings.append("ignored stored wiring %s:%d -> %s (tool table declares %s)"
                                    % (key[0], key[1], head, derived[key]))
            for key, head in sorted(derived.items()):
                if key not in stored:
                    warnings.append("derived route %s:%d -> %s from the tool table (stored wiring was absent)"
                                    % (key[0], key[1], head))
        self.identities = dict(st.identities)
        self.unit_names = {u: n for u, n in st.unit_names.items() if u in self.topology.units}
        # Saved letters are kept; a unit without one (every document written before letters existed,
        # or a unit a config section declared since) takes the lowest free letter in sorted id order.
        # Deterministic, so nothing has to be written until the next edit saves them.
        self.unit_letters = assign_unit_letters(st.unit_letters, self.topology.units)
        self.unit_identities = {u: dict(v) for u, v in st.unit_identities.items()
                                if u in self.topology.units}
        for unit in sorted(set(st.unit_names) - set(self.topology.units)):
            warnings.append("dropped display name for unknown unit %s" % unit)
        for head, load in st.loads.items():
            if head in self.topology.heads:
                self.loaded.set(head, load)
                self.loaded.hold_unknown(head)     # a SAVED unknown was deliberate; keep it that way
            else:
                warnings.append("dropped loaded record for unknown head %s" % head)
        self.slot_distances = {}
        for key, entry in st.slot_distances.items():
            if self._route_wired(entry, self.topology):
                self.slot_distances[key] = dict(entry)
            else:
                warnings.append("dropped slot distances %s (that slot no longer feeds that head)" % key)
        # Parked filament is kept for every route that still exists; a record for a route that is gone
        # names filament nothing can move any more, and is reported.
        parked = {}
        for key, entry in st.parked.items():
            if self._route_wired(entry, self.topology):
                parked[key] = dict(entry)
            else:
                warnings.append("dropped parked record %s (that slot no longer feeds that head)" % key)
        self.loaded.restore_parked(parked)
        self.tip_profiles = dict(st.tip_profiles)
        self.loaded.restore_strands(st.strands)
        self.loaded.restore_last_through(st.last_through)
        self.dryer_derated = {u: dict(v) for u, v in st.dryer_derated.items() if u in self.topology.units}
        plans = {}
        for unit_id, record in sorted((st.drying.get("plans") or {}).items()):
            if unit_id not in self.topology.units:
                warnings.append("dropped the drying plan of unknown unit %s" % unit_id)
                continue
            plans[unit_id] = copy.deepcopy(record)
            if self.dryer_derated.pop(unit_id, None) is not None:
                # One owner per unit (DRY-01 §2): a unit with a plan belongs to the plan.
                warnings.append("dropped the dryer derate record of %s: a drying plan owns that unit" % unit_id)
        self.drying = {"profiles": copy.deepcopy(st.drying.get("profiles") or {}), "plans": plans} \
            if st.drying else {}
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
                            self.loaded.persistable(), self.layout, dict(self.unit_names),
                            dict(self.unit_identities),
                            copy.deepcopy(self.registrations), copy.deepcopy(self.source_settings),
                            dict(self.unit_letters), copy.deepcopy(self.slot_distances),
                            self.loaded.parked_records(), copy.deepcopy(self.tip_profiles),
                            self.loaded.strand_records(), copy.deepcopy(self.dryer_derated),
                            copy.deepcopy(self.drying), self.loaded.last_through_records())

    # ----- learned slot distances (RB-25; persist first, then cache-only apply) -----
    @staticmethod
    def _route_wired(entry, topology) -> bool:
        return (entry.get("head") in topology.heads
                and topology.head_for_slot(entry.get("unit"), entry.get("slot")) == entry.get("head"))

    def read_slot_distances(self, destination, fingerprint):
        """(hub_mm, head_mm) learned for this route when its fingerprint still matches, else (None, None)."""
        if self.document_status in ("corrupt", "incompatible") or destination.is_direct:
            return None, None
        key = route_key(destination.head, destination.unit, destination.slot)
        if key not in self.slot_distances:
            return None, None
        try:
            entry = validated_slot_distance(key, self.slot_distances.get(key))
        except (PersistenceError, ValueError, OverflowError, TypeError):
            return None, None
        if not self._route_wired(entry, self.topology) or entry["fingerprint"] != fingerprint:
            return None, None
        return entry["hub_mm"], entry["head_mm"]

    def read_slot_routes(self, destination, fingerprint):
        """RB-25C: (clear_mm, reach_mm) for this route when its fingerprint still matches, else (None, None)."""
        if self.document_status in ("corrupt", "incompatible") or destination.is_direct:
            return None, None
        key = route_key(destination.head, destination.unit, destination.slot)
        try:
            entry = validated_slot_distance(key, self.slot_distances.get(key))
        except (PersistenceError, ValueError, OverflowError, TypeError, AttributeError):
            return None, None
        if not self._route_wired(entry, self.topology) or entry["fingerprint"] != fingerprint:
            return None, None
        return entry.get("clear_mm"), entry.get("reach_mm")

    def read_slot_head_hi(self, destination, fingerprint):
        """RB-34: `head_hi_mm` (the route by the larger ACE count) for this route when its fingerprint still
        matches, else None."""
        if self.document_status in ("corrupt", "incompatible") or destination.is_direct:
            return None
        key = route_key(destination.head, destination.unit, destination.slot)
        try:
            entry = validated_slot_distance(key, self.slot_distances.get(key))
        except (PersistenceError, ValueError, OverflowError, TypeError, AttributeError):
            return None
        if not self._route_wired(entry, self.topology) or entry["fingerprint"] != fingerprint:
            return None
        return entry.get("head_hi_mm")

    _KEEP = object()

    def slot_distance_candidate(self, destination, fingerprint, hub_mm=None, head_mm=None, clear_mm=_KEEP,
                                reach_mm=_KEEP, head_hi_mm=_KEEP) -> RuntimeState:
        """`clear_mm`/`reach_mm` (RB-25C) and `head_hi_mm` (RB-34) are kept from the stored entry (same
        fingerprint) unless given; a kept `head_hi_mm` below a new `head_mm` is raised to it."""
        if self.document_status in ("corrupt", "incompatible"):
            raise PersistenceError("cannot record slot distances while openace_state is %s" % self.document_status)
        key = route_key(destination.head, destination.unit, destination.slot)
        kept_clear, kept_reach = self.read_slot_routes(destination, fingerprint)
        clear_mm = kept_clear if clear_mm is StateStore._KEEP else clear_mm
        reach_mm = kept_reach if reach_mm is StateStore._KEEP else reach_mm
        if head_hi_mm is StateStore._KEEP:
            head_hi_mm = self.read_slot_head_hi(destination, fingerprint)
        if head_mm is None:
            head_hi_mm = None
        elif head_hi_mm is not None:
            # RB-33: kept even when equal to head_mm, so a learned larger count is told from none learned
            head_hi_mm = max(int(head_mm), int(head_hi_mm))
        entry = validated_slot_distance(key, {"head": destination.head, "unit": destination.unit,
                                              "slot": destination.slot, "hub_mm": hub_mm,
                                              "head_mm": head_mm, "fingerprint": fingerprint,
                                              "clear_mm": clear_mm, "reach_mm": reach_mm,
                                              "head_hi_mm": head_hi_mm, "counts": 2})   # RB-34: written marked
        if not self._route_wired(entry, self.topology):
            raise PersistenceError("route %s is not configured" % key)
        candidate = self.snapshot()
        candidate.slot_distances[key] = entry
        candidate._distance_base_revision = self.config_revision    # never serialized
        return candidate

    def apply_slot_distances(self, candidate: RuntimeState) -> None:
        """Apply only after successful persistence. Does not change configuration revision/state."""
        if (self.document_status in ("corrupt", "incompatible")
                or getattr(candidate, "_distance_base_revision", None) != self.config_revision):
            raise PersistenceError("slot distance candidate is stale or state is not writable")
        updated = {}
        for key, value in candidate.slot_distances.items():
            entry = validated_slot_distance(key, value)
            if not self._route_wired(entry, self.topology):
                raise PersistenceError("slot distances %s changed before apply" % key)
            updated[key] = entry
        self.slot_distances = updated
        self.document_status = "ok"

    # ----- tip profiles (TIP-01; persist first, then apply) -----
    def tip_profiles_candidate(self, state) -> RuntimeState:
        if self.document_status in ("corrupt", "incompatible"):
            raise PersistenceError("cannot save tip profiles while openace_state is %s" % self.document_status)
        candidate = self.snapshot()
        candidate.tip_profiles = copy.deepcopy(state)
        return candidate

    def apply_tip_profiles(self, candidate: RuntimeState) -> None:
        """Apply only after successful persistence."""
        self.tip_profiles = copy.deepcopy(candidate.tip_profiles)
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
        topology.rebuild_routes(default_map.assigned().values())
        distances = {k: copy.deepcopy(v) for k, v in self.slot_distances.items() if self._route_wired(v, topology)}
        parked = {k: v for k, v in self.loaded.parked_records().items() if self._route_wired(v, topology)}
        return repr(to_document(RuntimeState(dict(topology.wiring), default_map.assigned(), dict(identities),
                                             self.loaded.persistable(), layout, dict(unit_names),
                                             dict(self.unit_identities),
                                             copy.deepcopy(self.registrations), copy.deepcopy(self.source_settings),
                                             assign_unit_letters(self.unit_letters, topology.units),
                                             distances, parked, copy.deepcopy(self.tip_profiles),
                                             self.loaded.strand_records(), copy.deepcopy(self.dryer_derated),
                            copy.deepcopy(self.drying), self.loaded.last_through_records())))

    def apply(self, topology, default_map, identities, unit_names, layout, revision: int) -> None:
        topology.rebuild_routes(default_map.assigned().values())
        self.topology = topology
        self.default_map = default_map
        self.identities = identities
        self.unit_names = unit_names
        self.unit_letters = assign_unit_letters(self.unit_letters, topology.units)
        self.layout = layout
        self.config_revision = revision
        # RB-25: a slot's distances and parked record belong to its route; a route the edit removed
        # loses them. Fingerprints catch a geometry change on a route that stays.
        self.slot_distances = {k: v for k, v in self.slot_distances.items() if self._route_wired(v, topology)}
        self.loaded.restore_parked({k: v for k, v in self.loaded.parked_records().items()
                                    if self._route_wired(v, topology)})
        self.document_status = "ok"
