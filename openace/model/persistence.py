"""JSON document form of openACE runtime state, stored via Klipper save_variables in phase 2."""
from dataclasses import dataclass, field
import math
from typing import Any, Dict, Tuple

from .labels import valid_letter
from .loaded import Evidence, FilamentIdentity, HeadLoad
from .topology import Destination
from .unit_settings import (PersistenceError, REGISTRATION_KEYS, SOURCE_KEYS,
                            validated_registrations, validated_sources)

# N10, fix round 1: `unit_identities` (phase-3 R9) was added to the document without bumping this.
# Deliberate, not an oversight: the key is optional on read (`from_document` treats a missing one as
# `{}`) and additive on write, so a schema-1 document written before this key existed and a document
# written after both load correctly in both directions. Bump this only for a change an old reader
# would misinterpret, not for an additive optional field.
SCHEMA_VERSION = 1
# A schema change means the document cannot be interpreted structurally.  A feature-level change is
# deliberately different: an older build may read the fields it knows and, under the rollback policy,
# later write its own fixed field set.  The counter makes that destructive downgrade visible.
# 2 (2026-09-24): filament identities may carry `vendor`, `line` and `color_name`.
# 3 (2026-10-19): sparse command-managed registration and source settings authority.
# 4 (2026-11-28): `unit_letters`, the stable display letter of each registered unit.
FEATURE_LEVEL = 4

_ROOT_KEYS = {"schema", "features", "layout", "wiring", "default_map", "identities", "loads",
              "units", "unit_identities", "learned_paths", "registrations", "source_settings",
              "unit_letters"}
_DEST_KEYS = {"head", "unit", "slot"}
_IDENTITY_KEYS = {"material", "color", "nozzle_temp", "bed_temp", "name", "spool_id", "weight", "source",
                  "vendor", "line", "color_name"}
_LOAD_KEYS = {"state", "destination", "identity", "evidence"}
_UNIT_KEYS = {"id", "name"}
_UNIT_IDENTITY_KEYS = {"location", "adapter", "device"}
_LEARNED_PATH_KEYS = {"head", "clearance_mm", "fingerprint"}


@dataclass
class RuntimeState:
    wiring: Dict[Tuple[str, int], str] = field(default_factory=dict)
    default_map: Dict[int, Destination] = field(default_factory=dict)
    identities: Dict[str, FilamentIdentity] = field(default_factory=dict)
    loads: Dict[str, HeadLoad] = field(default_factory=dict)
    layout: str = "head_major"
    unit_names: Dict[str, str] = field(default_factory=dict)
    # Per unit, the identity last OBSERVED on its binding: {"location", "adapter", "device"}. It is an
    # observation, not configuration -- it is what lets a replacement be recognised after a restart
    # rather than only within one session (phase-3 R9).
    unit_identities: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    # Optional learned clearance cache. A missing/invalid entry is a cache miss, never movement
    # evidence; its fingerprint must match the caller's current topology/settings before reuse.
    learned_paths: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    registrations: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    source_settings: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    # Per unit, its display letter ("A", "B", ...): given at registration and stable from then on
    # (see model/labels.py). A document from before letters existed has none; the store assigns them.
    unit_letters: Dict[str, str] = field(default_factory=dict)


def validated_learned_path(key, entry):
    """Return a detached canonical cache entry, rejecting unusable observation records.

    Entries are keyed by HEAD (operator, 2026-09-20: the clearance is a property of the head's hub,
    and a slot key was wiped every time a spool changed). Slot-keyed pre-release entries are not
    migrated: accepting one would revive a cache whose geometry this build cannot establish."""
    if not isinstance(key, str) or not key or ":" in key:
        raise PersistenceError("learned path key must be a head id")
    if not isinstance(entry, dict):
        raise PersistenceError("learned path entry must be a mapping")
    head, clearance, fingerprint = (entry.get("head", key), entry.get("clearance_mm"),
                                    entry.get("fingerprint"))
    if not isinstance(head, str) or not head:
        raise PersistenceError("learned path head must be a nonempty string")
    if head != key:
        raise PersistenceError("learned path %s names head %s" % (key, head))
    if (isinstance(clearance, bool) or not isinstance(clearance, (int, float))
            or not 0 <= clearance <= 10000 or not math.isfinite(clearance)):
        raise PersistenceError("learned path clearance_mm must be finite in 0..10000")
    if not isinstance(fingerprint, str):
        raise PersistenceError("learned path fingerprint must be a string")
    return {"head": head, "clearance_mm": clearance, "fingerprint": fingerprint}


def _learned_paths_from(records):
    # A corrupt optional cache never poisons the authoritative wiring/map document. The binding
    # reports discarded entries and leaves the original stored document untouched for inspection.
    result = {}
    if isinstance(records, dict):
        for key, entry in records.items():
            try:
                valid = validated_learned_path(key, entry)
            except (PersistenceError, ValueError, OverflowError):
                continue
            result[key] = valid
    return result


def _version(value, name):
    if type(value) is not int or value < 0:
        raise PersistenceError("state %s must be a non-negative integer" % name)
    return value


def document_feature_level(doc):
    """The writer capability recorded in a document; missing means the pre-counter baseline."""
    if not isinstance(doc, dict):
        raise PersistenceError("state document must be a mapping")
    return _version(doc.get("features", 0), "features")


def unrecognized_document_paths(doc):
    """Mechanically name fields this fixed-key writer will omit on its next write.

    Names are evidence, not semantic interpretation: an older build cannot know what a future field
    means. Dynamic map keys (tool ids, heads and unit ids) are intentionally not reported.
    """
    if not isinstance(doc, dict):
        return ()
    found = []
    def unknown(mapping, allowed, prefix):
        if isinstance(mapping, dict):
            found.extend(prefix + str(key) for key in mapping if key not in allowed)
    unknown(doc, _ROOT_KEYS, "")
    for key, value in (doc.get("default_map") or {}).items() if isinstance(doc.get("default_map"), dict) else ():
        unknown(value, _DEST_KEYS, "default_map.%s." % key)
    for key, value in (doc.get("identities") or {}).items() if isinstance(doc.get("identities"), dict) else ():
        unknown(value, _IDENTITY_KEYS, "identities.%s." % key)
    for key, value in (doc.get("loads") or {}).items() if isinstance(doc.get("loads"), dict) else ():
        unknown(value, _LOAD_KEYS, "loads.%s." % key)
        if isinstance(value, dict):
            unknown(value.get("destination"), _DEST_KEYS, "loads.%s.destination." % key)
            unknown(value.get("identity"), _IDENTITY_KEYS, "loads.%s.identity." % key)
    units = doc.get("units")
    if isinstance(units, list):
        for index, value in enumerate(units):
            unknown(value, _UNIT_KEYS, "units.%d." % index)
    identities = doc.get("unit_identities")
    if isinstance(identities, dict):
        for key, value in identities.items():
            unknown(value, _UNIT_IDENTITY_KEYS, "unit_identities.%s." % key)
    learned = doc.get("learned_paths")
    if isinstance(learned, dict):
        for key, value in learned.items():
            unknown(value, _LEARNED_PATH_KEYS, "learned_paths.%s." % key)
    for section, keys in (("registrations", REGISTRATION_KEYS), ("source_settings", SOURCE_KEYS)):
        records = doc.get(section)
        if isinstance(records, dict):
            for key, value in records.items():
                unknown(value, keys, section + ".%s." % key)
    return tuple(sorted(found))


def _dest_to(d: Destination) -> Dict[str, Any]:
    return {"head": d.head, "unit": d.unit, "slot": d.slot}


def _dest_from(o: Dict[str, Any]) -> Destination:
    return Destination(o["head"], o.get("unit"), o.get("slot"))


def _ident_to(i: FilamentIdentity) -> Dict[str, Any]:
    out = {"material": i.material, "color": i.color, "nozzle_temp": i.nozzle_temp,
           "bed_temp": i.bed_temp, "name": i.name, "spool_id": i.spool_id,
           "weight": i.weight, "source": i.source}
    # Written only when set, so an identity that uses none of them reads the same to an older build.
    for key in ("vendor", "line", "color_name"):
        if getattr(i, key):
            out[key] = getattr(i, key)
    return out


def _ident_from(o: Dict[str, Any]) -> FilamentIdentity:
    return FilamentIdentity(o.get("material", ""), o.get("color", ""), int(o.get("nozzle_temp", 0)),
                            int(o.get("bed_temp", 0)), o.get("name", ""), o.get("spool_id"),
                            o.get("weight"), o.get("source", "user"), str(o.get("vendor", "")),
                            str(o.get("line", "")), str(o.get("color_name", "")))


def _evidence_from(value) -> Evidence:
    """An evidence grade written by another build is history this build cannot interpret: it reads
    as plain remembered state, never as a corrupt document (which would discard the whole topology)."""
    try:
        return Evidence(value)
    except ValueError:
        return Evidence.PERSISTED


def _unit_letters_from(records):
    # Display data, not authority: a malformed entry is dropped (the store gives that unit the lowest
    # free letter again) and never makes the wiring/map document unreadable.
    result = {}
    if isinstance(records, dict):
        for unit_id, letter in sorted(records.items(), key=lambda item: str(item[0])):
            if isinstance(unit_id, str) and valid_letter(letter) and letter not in result.values():
                result[unit_id] = letter
    return result


def to_document(state: RuntimeState) -> Dict[str, Any]:
    return {
        "schema": SCHEMA_VERSION,
        "features": FEATURE_LEVEL,
        "layout": state.layout,
        "wiring": [[u, s, h] for (u, s), h in sorted(state.wiring.items())],
        "default_map": {str(t): _dest_to(d) for t, d in state.default_map.items()},
        "identities": {k: _ident_to(v) for k, v in state.identities.items()},
        "loads": {h: {"state": l.state,
                      "destination": _dest_to(l.destination) if l.destination else None,
                      "identity": _ident_to(l.identity) if l.identity else None,
                      "evidence": l.evidence.value}
                  for h, l in state.loads.items()},
        "units": [{"id": u, "name": n} for u, n in sorted(state.unit_names.items())],
        "unit_identities": {u: dict(v) for u, v in sorted(state.unit_identities.items())},
        "learned_paths": _learned_paths_from(state.learned_paths),
        "registrations": validated_registrations(state.registrations),
        "source_settings": validated_sources(state.source_settings),
        "unit_letters": _unit_letters_from(state.unit_letters),
    }


def _authority_from(doc, section, keys, validator):
    records = doc.get(section, {})
    # Retain the established fixed-field downgrade policy: a future writer's extra
    # fields are named in the warning, whereas malformed known authority is corrupt.
    if document_feature_level(doc) > FEATURE_LEVEL and isinstance(records, dict):
        records = {key: {name: value for name, value in entry.items() if name in keys}
                   if isinstance(entry, dict) else entry for key, entry in records.items()}
    return validator(records)


def from_document(doc: Dict[str, Any]) -> RuntimeState:
    try:
        if not isinstance(doc, dict):
            raise PersistenceError("state document must be a mapping")
        schema = _version(doc.get("schema", 0), "schema")
        document_feature_level(doc)       # strict even when this reader ignores newer feature data
        if schema > SCHEMA_VERSION:
            raise PersistenceError("state schema %d is newer than supported %d" % (schema, SCHEMA_VERSION))
        # schema 0 (pre-release) and 1 share this shape; future migrations go here.
        wiring = {(u, int(s)): h for u, s, h in doc.get("wiring", [])}
        default_map = {int(t): _dest_from(d) for t, d in doc.get("default_map", {}).items()}
        identities = {k: _ident_from(v) for k, v in doc.get("identities", {}).items()}
        loads = {}
        for h, l in doc.get("loads", {}).items():
            loads[h] = HeadLoad(l["state"],
                                _dest_from(l["destination"]) if l.get("destination") else None,
                                _ident_from(l["identity"]) if l.get("identity") else None,
                                _evidence_from(l.get("evidence", "none")))
        unit_names = {}
        for entry in doc.get("units", []):
            unit_names[entry["id"]] = str(entry.get("name", ""))
        unit_identities = {}
        for unit_id, record in (doc.get("unit_identities") or {}).items():
            if isinstance(record, dict):
                unit_identities[str(unit_id)] = {k: record.get(k) for k in
                                                 ("location", "adapter", "device")}
        return RuntimeState(wiring, default_map, identities, loads, doc.get("layout", "head_major"),
                            unit_names, unit_identities, _learned_paths_from(doc.get("learned_paths", {})),
                            _authority_from(doc, "registrations", REGISTRATION_KEYS, validated_registrations),
                            _authority_from(doc, "source_settings", SOURCE_KEYS, validated_sources),
                            _unit_letters_from(doc.get("unit_letters")))
    except PersistenceError:
        raise
    except (KeyError, TypeError, ValueError, AttributeError) as e:
        raise PersistenceError("unreadable openACE state: %s" % e)
