"""JSON document form of openACE runtime state, stored via Klipper save_variables in phase 2."""
import copy
from dataclasses import dataclass, field
import json
import math
from typing import Any, Dict, Tuple

from .drying_plan import drying_state_from
from .labels import valid_letter
from .loaded import LOAD_CAUSES, Evidence, FilamentIdentity, HeadLoad, route_key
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
# 5 (2026-11-30): `slot_distances` (each slot's learned hub and head distances, RB-25) and `parked`
# (where openACE left a slot's filament out of rest). Both optional on read and additive on write.
# 6 (2026-11-30): `tip_profiles` (TIP-01): the user's tip profiles, their material map entries and the
# per-slot / per-hand-fed-head overrides. Optional on read and additive on write.
# 7 (2026-12-01): `strands` (RB-28 P3: per head, the slot whose loose strand may still be in that head's
# tube). Optional on read and additive on write.
# 8 (2026-12-01): `dryer_derated` (per unit, the dryer target a person had set before openACE lowered it
# for a print, and the lowered target), so it comes back after a restart too. Optional and additive.
# 9 (2026-12-01): `drying` (DRY-01: user drying profiles and each unit's humidity-drying plan). Optional
# and additive: a level-8 document loads with no plans and the built-in profiles.
# 10 (2026-12-02): RB-26: a load record's optional `cause` ("failed_load": an in-transit record left by a
# load that used all its attempts) and a parked record's optional `from_hi_mm` (the upper start of a
# withdrawal home). Optional and additive: an older build drops them (its warning names them).
# 11 (2026-12-05): PURGE-02 `last_through` (per head, the filament last through its nozzle: material,
# colour, nozzle temperature). Optional and additive.
# 12 (2026-12-07): RB-25C: a load record's optional `fed_mm` (in transit), `run_mm` and `start_back_mm`
# (loaded); a slot distance entry's optional `clear_mm` and `reach_mm`; `back_mm` also on a `clear` parked
# record. Optional and additive.
# 13 (2026-12-08): RB-34: a load record's `counts` (2; without it run_mm/start_back_mm are dropped); a slot distance entry's optional `head_hi_mm` (the route by the larger ACE count; `head_mm`
# is the smaller) and a parked record's optional `back_hi_mm` (the larger count of `back_mm`) and `counts` (2: its
# counts follow RB-34's smaller/larger rule). Optional and additive. A parked record without `counts` was written on
# decoder-only semantics: see `_parked_from`.
# 14 (2026-12-09): RB-36: a parked record's optional `pulled_home` (a near-rest record left by a withdrawal home from
# the head's sensor or a failed load's pull-back home). Optional and additive.
FEATURE_LEVEL = 14

_ROOT_KEYS = {"schema", "features", "layout", "wiring", "default_map", "identities", "loads",
              "units", "unit_identities", "registrations", "source_settings",
              "unit_letters", "slot_distances", "parked", "tip_profiles", "strands",
              "dryer_derated", "drying", "last_through"}
_STRAND_KEYS = {"unit", "slot"}
_LAST_THROUGH_KEYS = {"material", "color", "additional_colors", "appearance", "nozzle_temp"}
_DRYER_DERATED_KEYS = {"nominal", "cap"}
_DEST_KEYS = {"head", "unit", "slot"}
_IDENTITY_KEYS = {"material", "color", "nozzle_temp", "bed_temp", "name", "spool_id", "weight", "source",
                  "vendor", "line", "color_name"}
_LOAD_KEYS = {"state", "destination", "identity", "evidence", "cause", "fed_mm", "run_mm", "start_back_mm", "counts"}
_UNIT_KEYS = {"id", "name"}
_UNIT_IDENTITY_KEYS = {"location", "adapter", "device", "awaiting_uid"}
_SLOT_DISTANCE_KEYS = {"head", "unit", "slot", "hub_mm", "head_mm", "fingerprint", "clear_mm", "reach_mm",
                       "head_hi_mm", "counts"}
_PARKED_KEYS = {"head", "unit", "slot", "out_mm", "exact", "low_mm", "approx", "clean", "back_mm", "from_mm", "from_hi_mm", "cmd_mm",
                "clear", "unproven", "back_hi_mm", "counts", "pulled_home"}
# RB-34: the `counts` marker a parked record written under the smaller/larger rule carries.
PARKED_COUNTS_RULE = 2
# RB-34 rev 3c (§6): the counting rule's factor f for a pre-RB-34 clear_mm, re-applied as ceil(clear_mm / f). Fixed by
# the rule (the worst learn-time encoder under-read it covers), not the configurable rest_withdraw_fraction (RB-25).
COUNTS_RULE_F = 0.90
# Learned distances are whole millimetres within these bounds (RB-25).
DISTANCE_MIN_MM = 20
DISTANCE_MAX_MM = 5000
PARKED_MAX_MM = 10000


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
    registrations: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    source_settings: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    # Per unit, its display letter ("A", "B", ...): given at registration and stable from then on
    # (see model/labels.py). A document from before letters existed has none; the store assigns them.
    unit_letters: Dict[str, str] = field(default_factory=dict)
    # RB-25: per route (`route_key`), the slot's learned distances from its resting position: to just
    # short of the shared hub (`hub_mm`) and to the head's sensor (`head_mm`). A cache: the fingerprint
    # must match the route's current geometry before either is used; a malformed entry is a miss.
    slot_distances: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    # RB-25: per route, where openACE left that slot's filament out of rest (`out_mm` from rest, or
    # None when the position is not known; `exact` when it was measured). A record of filament, not a
    # cache: a slot with no entry is at rest. Malformed entries read as an unknown position.
    parked: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    # TIP-01: the user's tip profiles and selections (model/tip_profiles.py `TipProfileBook.to_state`).
    # Saved state is their only home (owner rule: zero-config, no config sections).
    tip_profiles: Dict[str, Any] = field(default_factory=dict)
    # RB-28 P3: per head, {"unit", "slot"} of a strand no slot grips that may still be in its tube.
    strands: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    # Per unit: {"nominal", "cap"} -- the dryer target a person had set, and the lower one openACE set
    # while a print fed from that unit. Restored when no print feeds from it (dryer restore).
    dryer_derated: Dict[str, Dict[str, int]] = field(default_factory=dict)
    # DRY-01: {"profiles": {family: {...}}, "plans": {unit: plan record}} (model/drying_plan.py).
    drying: Dict[str, Any] = field(default_factory=dict)
    # PURGE-02: per head, the filament last through its nozzle (model/loaded.py `last_through_record`).
    last_through: Dict[str, Dict[str, Any]] = field(default_factory=dict)


def tip_profiles_from(records):
    """The saved tip-profile document, structurally: a mapping with only the known sections, each a
    mapping. The book checks every profile and choice when it loads them, and names what it drops."""
    from .tip_profiles import STATE_KEYS
    if not isinstance(records, dict):
        return {}
    out = {}
    for key in STATE_KEYS:
        value = records.get(key)
        if key == "revision":
            if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
                out[key] = value
        elif isinstance(value, dict):
            out[key] = copy.deepcopy(value)
    return out


def _route_fields(key, entry, what):
    if not isinstance(entry, dict):
        raise PersistenceError("%s entry must be a mapping" % what)
    head, unit, slot = entry.get("head"), entry.get("unit"), entry.get("slot")
    if not isinstance(head, str) or not head or not isinstance(unit, str) or not unit:
        raise PersistenceError("%s head and unit must be nonempty strings" % what)
    if isinstance(slot, bool) or not isinstance(slot, int) or slot < 0:
        raise PersistenceError("%s slot must be a non-negative integer" % what)
    if key != route_key(head, unit, slot):
        raise PersistenceError("%s %r does not name %s" % (what, key, route_key(head, unit, slot)))
    return head, unit, slot


def _whole_distance(value, name):
    if value is None:
        return None
    if (isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value)
            or value != int(value) or not DISTANCE_MIN_MM <= value <= DISTANCE_MAX_MM):
        raise PersistenceError("slot distance %s must be null or a whole number in %d..%d"
                               % (name, DISTANCE_MIN_MM, DISTANCE_MAX_MM))
    return int(value)


def validated_slot_distance(key, entry):
    """A detached canonical slot-distance entry, or PersistenceError.

    RB-34 rev 3d (spec §6): an entry without `"counts": 2` was learned before RB-34 on the encoder count alone.
    Only its hub-side `clear_mm` survives, as `ceil(clear_mm / f)` (f = `COUNTS_RULE_F`, 0.90, fixed by the rule:
    re-applied by the smaller count it then withdraws at least what cleared, for any learn-time encoder ratio
    >= f); `hub_mm`, `head_mm`, `reach_mm` (forward-learned or eject-side) are dropped. The result is marked, so
    the adjustment happens once and every later write stores the adjusted value."""
    head, unit, slot = _route_fields(key, entry, "slot distance")
    hub, to_head = _whole_distance(entry.get("hub_mm"), "hub_mm"), _whole_distance(entry.get("head_mm"), "head_mm")
    if hub is not None and to_head is not None and not hub < to_head:
        raise PersistenceError("slot distance hub_mm must be less than head_mm")
    fingerprint = entry.get("fingerprint")
    if not isinstance(fingerprint, str):
        raise PersistenceError("slot distance fingerprint must be a string")
    counts = entry.get("counts")
    if counts is not None and (type(counts) is not int or counts != PARKED_COUNTS_RULE):
        raise PersistenceError("slot distance counts must be %d" % PARKED_COUNTS_RULE)
    out = {"head": head, "unit": unit, "slot": slot, "hub_mm": hub, "head_mm": to_head,
           "fingerprint": fingerprint, "counts": PARKED_COUNTS_RULE}
    # RB-25C: how far a retract from the head's sensor clears the hub (`clear_mm`, ACE reverse count, with
    # its margin) and the route's longest measured forward run to the sensor from behind a merge
    # (`reach_mm`). Written only when set, so an entry without them reads the same to an older build.
    for name in ("clear_mm", "reach_mm"):
        value = _whole_distance(entry.get(name), name)
        if value is not None:
            out[name] = value
    # RB-34 (N2): the route by the larger ACE count, read only by far-side uses; never below `head_mm`.
    high = _whole_distance(entry.get("head_hi_mm"), "head_hi_mm")
    if high is not None:
        if to_head is None or high < to_head:
            raise PersistenceError("slot distance head_hi_mm belongs with head_mm, at or above it")
        out["head_hi_mm"] = high
    if counts is None:
        out = _counts_rule_distance(out)      # validated as written, then the pre-RB-34 rule (once; marked)
    return out


def _counts_rule_distance(entry):
    """A validated entry learned before RB-34: only `ceil(clear_mm / f)` survives (see validated_slot_distance)."""
    out = dict(entry, hub_mm=None, head_mm=None, counts=PARKED_COUNTS_RULE)
    for name in ("reach_mm", "head_hi_mm"):
        out.pop(name, None)
    clear = entry.get("clear_mm")
    if isinstance(clear, (int, float)) and not isinstance(clear, bool) and math.isfinite(clear) and clear > 0:
        out["clear_mm"] = int(math.ceil(float(clear) / COUNTS_RULE_F))
    return out


def exact_at_rest(entry, out):
    return entry.get("exact") is True and out == 0.0


def validated_parked(key, entry):
    """A detached canonical parked-filament record, or PersistenceError. Strict: a combination this
    build did not write is an error (read as an unknown position by `_parked_from`, never as rest).

      * exact, `out_mm` 0: at rest. `clean`: the ACE loaded a spool since openACE last moved it.
        `back_mm`/`from_mm` (and `cmd_mm`, what was commanded, for calibration): openACE brought it
        home with a measured withdrawal of `back_mm` (by the
        ACE's count) from `from_mm` out (calibration of the reverse reading; see slot_distances). RB-34: `back_mm` is the smaller
        ACE count, `back_hi_mm` the larger (near-rest ends).
      * exact, `out_mm` > 0: measured there. `approx`: from a reverse reading; `low_mm` is then its
        nearest-rest estimate (`low_mm` <= `out_mm`).
      * not exact, `out_mm` set: somewhere between `low_mm` (0 when absent: an older, wide bound) and
        `out_mm`.
      * `out_mm` None: openACE moved it and does not know where it ended (`back_mm`: it came back that
        far, by the ACE's count, from the head's sensor). `clear`: it was localized
        (probed forward to a contact, or a probe met nothing within its bound) and backed off: it is
        behind the hub, distance unknown."""
    head, unit, slot = _route_fields(key, entry, "parked record")

    def number(value, name):
        if value is None:
            return None
        if (isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value)
                or not 0 <= value <= PARKED_MAX_MM):
            raise PersistenceError("parked %s must be null or finite in 0..%d" % (name, PARKED_MAX_MM))
        return float(value)
    out, low = number(entry.get("out_mm"), "out_mm"), number(entry.get("low_mm"), "low_mm")
    back, start = number(entry.get("back_mm"), "back_mm"), number(entry.get("from_mm"), "from_mm")
    command = number(entry.get("cmd_mm"), "cmd_mm")
    # RB-26: the upper estimate of `from_mm` when the withdrawal home started from an approximate position.
    start_hi = number(entry.get("from_hi_mm"), "from_hi_mm")
    # RB-28 P1: how far occupant identification has left this slot behind where it started, capped.
    net_back = number(entry.get("p1_net_back"), "p1_net_back")
    # RB-34: the larger ACE count of `back_mm`, and the record's counting rule.
    back_hi = number(entry.get("back_hi_mm"), "back_hi_mm")
    if back_hi is not None and (back is None or back_hi < back):
        raise PersistenceError("back_hi_mm belongs with back_mm, at or above it")
    counts = entry.get("counts")
    if counts is not None and (type(counts) is not int or counts != PARKED_COUNTS_RULE):
        raise PersistenceError("parked counts must be %d" % PARKED_COUNTS_RULE)
    if start_hi is not None and (start is None or start_hi < start):
        raise PersistenceError("from_hi_mm belongs with from_mm, at or above it")
    if command is not None and not (exact_at_rest(entry, out) and back is not None):
        raise PersistenceError("cmd_mm belongs with back_mm on an at-rest record")
    flags = {}
    for name in ("exact", "approx", "clean", "clear", "unproven", "pulled_home"):
        value = entry.get(name, False)
        if not isinstance(value, bool):
            raise PersistenceError("parked %s must be a boolean" % name)
        flags[name] = value
    exact = flags["exact"]
    if exact and out is None:
        raise PersistenceError("an exact parked record needs out_mm")
    at_rest = exact and out == 0.0
    if flags["clean"] and not at_rest:
        raise PersistenceError("a clean-rest record must be exact at 0 mm")
    unknown_back = out is None and back is not None and start is None
    if (back is not None or start is not None) and not unknown_back and \
            not (at_rest and back is not None and start is not None):
        raise PersistenceError("back_mm/from_mm belong together on an at-rest record (or back_mm alone "
                               "on an unknown position: how far it came back from the head)")
    if flags["pulled_home"] and not (at_rest and back is not None and start is not None):
        # RB-36: a withdrawal home (from the sensor, or a failed load's pull-back) whose far end may be in the hub
        raise PersistenceError("pulled_home belongs on an at-rest record with back_mm and from_mm")
    if flags["approx"] and not (exact and out > 0):
        raise PersistenceError("approx belongs on a measured position")
    if flags["clear"] and out is not None:
        raise PersistenceError("clear belongs on a record with no distance")
    if flags["unproven"] and not flags["clear"]:
        raise PersistenceError("unproven belongs on a clear record")
    if low is not None:
        if out is None or low > out or (exact and not flags["approx"]):
            raise PersistenceError("low_mm needs an upper bound or an approximate position above it")
    record = {"head": head, "unit": unit, "slot": slot, "out_mm": out, "exact": exact}
    for name, value in (("low_mm", low), ("back_mm", back), ("from_mm", start), ("from_hi_mm", start_hi),
                        ("cmd_mm", command),
                        ("p1_net_back", net_back), ("back_hi_mm", back_hi)):
        if value is not None:
            record[name] = value
    for name in ("approx", "clean", "clear", "unproven", "pulled_home"):
        if flags[name]:
            record[name] = True
    if counts is not None:
        record["counts"] = counts
    return record


def counts_rule_record(record):
    """RB-34 (N3): a parked record written before the smaller/larger counting rule (no `counts` marker), by its
    kind. Only a record whose far end came from a reverse count changes:
      * an exact record from a reverse reading (`approx`), a bounded one (not exact, `out_mm` set) and a near-rest
        one with `back_mm` (its far end is `from - back x f`): an unknown position (located once, before any
        other slot of its head moves);
      * a `clear` record: kept (behind the hub was proven by passage), its count (`back_mm`) dropped;
      * anything else (clean rest, a forward-only exact position, zero, an unknown position): kept as is.
    A record with the marker is returned unchanged."""
    if record.get("counts") == PARKED_COUNTS_RULE:
        return record
    head, unit, slot = record["head"], record["unit"], record["slot"]
    out, exact = record.get("out_mm"), record.get("exact")
    unknown = {"head": head, "unit": unit, "slot": slot, "out_mm": None, "exact": False}
    if exact and record.get("approx"):
        return unknown
    if not exact and out is not None:
        return unknown
    if exact and out == 0.0 and record.get("back_mm") is not None:
        return unknown
    if record.get("clear"):
        return dict((k, v) for k, v in record.items() if k not in ("back_mm", "back_hi_mm"))
    return record


def _slot_distances_from(records):
    result = {}
    if isinstance(records, dict):
        for key, entry in records.items():
            try:
                result[key] = validated_slot_distance(key, entry)
            except (PersistenceError, ValueError, OverflowError, TypeError):
                continue
    return result


def _parked_from(records):
    """Filament positions are never dropped: an entry that cannot be read becomes an unknown position
    for the route it names (when it names one), never "at rest"."""
    result = {}
    if isinstance(records, dict):
        for key, entry in records.items():
            try:
                result[key] = counts_rule_record(validated_parked(key, entry))
            except (PersistenceError, ValueError, OverflowError, TypeError):
                try:
                    head, unit, slot = _route_fields(key, entry, "parked record")
                except (PersistenceError, ValueError, OverflowError, TypeError, AttributeError):
                    continue
                result[key] = {"head": head, "unit": unit, "slot": slot, "out_mm": None, "exact": False}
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
    for section, keys in (("slot_distances", _SLOT_DISTANCE_KEYS), ("parked", _PARKED_KEYS),
                          ("strands", _STRAND_KEYS), ("dryer_derated", _DRYER_DERATED_KEYS),
                          ("last_through", _LAST_THROUGH_KEYS)):
        records = doc.get(section)
        if isinstance(records, dict):
            for key, value in records.items():
                unknown(value, keys, section + ".%s." % key)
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


def _load_to(l):
    entry = {"state": l.state,
             "destination": _dest_to(l.destination) if l.destination else None,
             "identity": _ident_to(l.identity) if l.identity else None,
             "evidence": l.evidence.value}
    if getattr(l, "cause", None):
        entry["cause"] = l.cause
    # RB-25C: written only when set, so a record without them reads the same to an older build.
    for key in ("fed_mm", "run_mm", "start_back_mm"):
        if getattr(l, key, None) is not None:
            entry[key] = getattr(l, key)
    entry["counts"] = PARKED_COUNTS_RULE      # RB-34 (M2): its distances follow the smaller/larger counting rule
    return entry


# PERSIST-01: Klipper's save_variables stores every variable through a default (interpolating)
# configparser, which cannot hold a '%' (a lone one refuses the save, '%%' comes back as '%' and then
# breaks every later save, '%(x)s' stops Klipper from starting). So no saved string may contain one: a
# string with a '%', or one that starts with the marker itself, is saved as the marker followed by its
# JSON form with '%' written as \u0025. Every other string is saved as it is, so documents written
# before this encoding read back unchanged. See docs/design/2026-12-05-persist-percent.md.
TEXT_MARK = "~openace-text~"


def _encode_text(value):
    if isinstance(value, str):
        if "%" in value or value.startswith(TEXT_MARK):
            return TEXT_MARK + json.dumps(value, ensure_ascii=False).replace("%", "\\u0025")
        return value
    if isinstance(value, dict):
        return {_encode_text(k): _encode_text(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return type(value)(_encode_text(v) for v in value)
    return value


def _decode_text(value):
    if isinstance(value, str):
        if value.startswith(TEXT_MARK):
            try:
                text = json.loads(value[len(TEXT_MARK):])
            except ValueError:
                return value          # not something openACE wrote: keep it as it is
            return text if isinstance(text, str) else value
        return value
    if isinstance(value, dict):
        return {_decode_text(k): _decode_text(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return type(value)(_decode_text(v) for v in value)
    return value


def to_document(state: RuntimeState) -> Dict[str, Any]:
    """The saved form of `state`. Its strings are encoded (`_encode_text`); `from_document` decodes."""
    return _encode_text(_document(state))


def _document(state: RuntimeState) -> Dict[str, Any]:
    return {
        "schema": SCHEMA_VERSION,
        "features": FEATURE_LEVEL,
        "layout": state.layout,
        "wiring": [[u, s, h] for (u, s), h in sorted(state.wiring.items())],
        "default_map": {str(t): _dest_to(d) for t, d in state.default_map.items()},
        "identities": {k: _ident_to(v) for k, v in state.identities.items()},
        "loads": {h: _load_to(l) for h, l in state.loads.items()},
        "units": [{"id": u, "name": n} for u, n in sorted(state.unit_names.items())],
        "unit_identities": {u: dict(v) for u, v in sorted(state.unit_identities.items())},
        "registrations": validated_registrations(state.registrations),
        "source_settings": validated_sources(state.source_settings),
        "unit_letters": _unit_letters_from(state.unit_letters),
        "slot_distances": _slot_distances_from(state.slot_distances),
        "parked": _parked_from(state.parked),
        "tip_profiles": tip_profiles_from(state.tip_profiles),
        "strands": strands_from(state.strands),
        "dryer_derated": dryer_derated_from(state.dryer_derated),
        "drying": drying_state_from(state.drying),
        "last_through": last_through_from(state.last_through),
    }


def last_through_from(records):
    """Canonical last-through records. A malformed field reads as unknown; a non-mapping entry is
    dropped (the head's last filament is then unknown, which purges the most)."""
    from ..domain.purge_rule import normalise_colour
    result = {}
    if isinstance(records, dict):
        for head, entry in sorted(records.items(), key=lambda item: str(item[0])):
            if not isinstance(head, str) or not isinstance(entry, dict):
                continue
            material, temp = entry.get("material"), entry.get("nozzle_temp")
            extra = entry.get("additional_colors")
            extra = [normalise_colour(c) for c in extra] if isinstance(extra, list) else []
            colour = normalise_colour(entry.get("color"))
            if None in extra:                      # any bad colour makes the colour unknown (§D)
                colour, extra = None, []
            result[head] = {
                "material": material if isinstance(material, str) and material else None,
                "color": colour,
                "additional_colors": extra,
                "appearance": entry.get("appearance") if isinstance(entry.get("appearance"), str) else None,
                "nozzle_temp": temp if isinstance(temp, (int, float)) and not isinstance(temp, bool)
                and math.isfinite(temp) and temp > 0 else None}
    return result


def strands_from(records):
    """Canonical loose-strand markers. A malformed entry on a named head is KEPT as a marker (the safe
    direction: the next load on that head probes first); one with no head is dropped."""
    result = {}
    if isinstance(records, dict):
        for head, entry in sorted(records.items(), key=lambda item: str(item[0])):
            if not isinstance(head, str):
                continue
            unit = entry.get("unit") if isinstance(entry, dict) else None
            slot = entry.get("slot") if isinstance(entry, dict) else None
            valid = isinstance(unit, str) and isinstance(slot, int) and not isinstance(slot, bool) and slot >= 0
            result[head] = {"unit": unit, "slot": slot} if valid else {"unit": "", "slot": 0}
    return result


def dryer_derated_from(records):
    """Canonical dryer-derate records: whole degrees, nominal above cap, both in 1..150. A malformed
    entry is dropped (a dryer simply stays where it is), never a corrupt document."""
    result = {}
    if isinstance(records, dict):
        for unit_id, entry in sorted(records.items(), key=lambda item: str(item[0])):
            if not isinstance(unit_id, str) or not isinstance(entry, dict):
                continue
            nominal, cap = entry.get("nominal"), entry.get("cap")
            if any(isinstance(v, bool) or not isinstance(v, int) or not 1 <= v <= 150 for v in (nominal, cap)):
                continue
            if nominal > cap:
                result[unit_id] = {"nominal": nominal, "cap": cap}
    return result


def _authority_from(doc, section, keys, validator):
    records = doc.get(section, {})
    # Retain the established fixed-field downgrade policy: a future writer's extra
    # fields are named in the warning, whereas malformed known authority is corrupt.
    if document_feature_level(doc) > FEATURE_LEVEL and isinstance(records, dict):
        records = {key: {name: value for name, value in entry.items() if name in keys}
                   if isinstance(entry, dict) else entry for key, entry in records.items()}
    return validator(records)


def from_document(doc: Dict[str, Any]) -> RuntimeState:
    doc = _decode_text(doc)
    try:
        if not isinstance(doc, dict):
            raise PersistenceError("state document must be a mapping")
        schema = _version(doc.get("schema", 0), "schema")
        document_feature_level(doc)       # strict even when this reader ignores newer feature data
        if schema > SCHEMA_VERSION:
            raise PersistenceError("state schema %d is newer than supported %d" % (schema, SCHEMA_VERSION))
        if schema != SCHEMA_VERSION:
            # RB-29: no build before schema 1 was ever published; there is nothing to migrate from.
            raise PersistenceError("state schema %d is not supported (this build reads schema %d)"
                                   % (schema, SCHEMA_VERSION))
        wiring = {(u, int(s)): h for u, s, h in doc.get("wiring", [])}
        default_map = {int(t): _dest_from(d) for t, d in doc.get("default_map", {}).items()}
        identities = {k: _ident_from(v) for k, v in doc.get("identities", {}).items()}
        loads = {}
        for h, l in doc.get("loads", {}).items():
            evidence = _evidence_from(l.get("evidence", "none"))
            cause = l.get("cause")
            # rb26-review: a cause only on an in-transit record, and only one this build writes.
            cause = cause if cause in LOAD_CAUSES and evidence in (Evidence.IN_TRANSIT, Evidence.IN_TRANSIT_OUT) \
                else None
            moving = evidence in (Evidence.IN_TRANSIT, Evidence.IN_TRANSIT_OUT)
            # RB-34 (M2): a record written before the smaller/larger rule (no "counts": 2) learned run_mm and
            # start_back_mm from the encoder alone: the record stands, those two eject-side bounds are dropped
            counted = l.get("counts") == PARKED_COUNTS_RULE and type(l.get("counts")) is int

            def mm(key, allowed):
                # RB-25C: a malformed distance, or one on a record kind this build never writes it on, is
                # dropped (the record stands; a bound it would have given is simply not known).
                value = l.get(key)
                if not allowed or isinstance(value, bool) or not isinstance(value, (int, float)) \
                        or not math.isfinite(value) or not 0 <= value <= PARKED_MAX_MM:
                    return None
                return float(value)
            loads[h] = HeadLoad(l["state"],
                                _dest_from(l["destination"]) if l.get("destination") else None,
                                _ident_from(l["identity"]) if l.get("identity") else None,
                                evidence, cause,
                                mm("fed_mm", moving and counted),
                                mm("run_mm", l["state"] == "loaded" and not moving and counted),
                                mm("start_back_mm", l["state"] == "loaded" and not moving and counted))
        unit_names = {}
        for entry in doc.get("units", []):
            unit_names[entry["id"]] = str(entry.get("name", ""))
        unit_identities = {}
        for unit_id, record in (doc.get("unit_identities") or {}).items():
            if isinstance(record, dict):
                unit_identities[str(unit_id)] = {k: record.get(k) for k in
                                                 ("location", "adapter", "device")}
                if record.get("awaiting_uid") is True:
                    # Unit-is-its-UID 1.7: registered by ADD/ADOPT and waiting for its first UID.
                    unit_identities[str(unit_id)]["awaiting_uid"] = True
        return RuntimeState(wiring, default_map, identities, loads, doc.get("layout", "head_major"),
                            unit_names, unit_identities,
                            _authority_from(doc, "registrations", REGISTRATION_KEYS, validated_registrations),
                            _authority_from(doc, "source_settings", SOURCE_KEYS, validated_sources),
                            _unit_letters_from(doc.get("unit_letters")),
                            _slot_distances_from(doc.get("slot_distances")),
                            _parked_from(doc.get("parked")),
                            tip_profiles_from(doc.get("tip_profiles")),
                            strands_from(doc.get("strands")),
                            dryer_derated_from(doc.get("dryer_derated")),
                            drying_state_from(doc.get("drying")),
                            last_through_from(doc.get("last_through")))
    except PersistenceError:
        raise
    except (KeyError, TypeError, ValueError, AttributeError) as e:
        raise PersistenceError("unreadable openACE state: %s" % e)
