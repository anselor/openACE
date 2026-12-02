"""Drying policy: what a unit's dryer may be set to, given what is in it (owner, 2026-11-27).

"The available target temperatures should be determined by the materials loaded. And limited to the
lowest temperature material in the unit." -- so PLA beside PETG holds the unit at PLA's temperature.
While a print is feeding from the unit the ceiling drops further, to a temperature "low enough to
prevent material slight softening from causing it to deform while sitting compressed in the extruder
gears". The table is the owner-approved starting point; 65 C is the ACE's own cap."""
from typing import Dict, List, Optional

DEFAULT_MINUTES = 480
# family -> (drying C, ceiling C while a print feeds from the unit)
TABLE = {
    "PLA": (45, 40), "PVA": (45, 40),
    "TPU": (60, 45),
    "PETG": (65, 55),
    "ABS": (65, 65), "ASA": (65, 65), "PA": (65, 65), "PC": (65, 65),
}
# An identified material that is not in the table, or a present slot with no material set, is held to
# the most cautious row: the unit must not be heated past what it could be holding.
CAUTIOUS = min(TABLE.values())
# DRY-01 §3: each family's usual drying time in minutes (Prusa's published drying table where it lists the
# material). It is the fallback time of a humidity plan and sets its maximum (twice it).
MIN_MINUTES = {"PLA": 360, "PETG": 360, "TPU": 300, "ABS": 240, "ASA": 240, "PA": 480, "PC": 480, "PVA": 480}
# The selected level (% RH as it would read at room temperature), one value for every material until
# hardware run H3 shows what a dried spool's box settles to. Placeholder (H3).
DEFAULT_LEVEL = 20
LEVEL_RANGE = (5, 60)
_PROFILE_KEYS = ("temp_c", "level_rh", "min_min", "max_min")
_ALIASES = (("PCTG", "PETG"), ("PETG", "PETG"), ("PET", "PETG"), ("PLA", "PLA"), ("PVA", "PVA"), ("BVOH", "PVA"),
            ("TPU", "TPU"), ("TPE", "TPU"), ("ABS", "ABS"), ("ASA", "ASA"), ("NYLON", "PA"), ("PA", "PA"),
            ("PC", "PC"))


def family(material) -> Optional[str]:
    """`Matte PLA`, `PLA+`, `PLA-CF` -> PLA; `PCTG` -> PETG; unknown -> None."""
    text = str(material or "").upper()
    for token in text.replace("+", " ").replace("-", " ").replace("_", " ").split():
        for prefix, name in _ALIASES:
            if token == prefix or (token.startswith(prefix) and prefix in ("PLA", "PETG", "PCTG", "ABS", "ASA", "TPU")):
                return name
        if token.startswith("PA") and token[2:].isdigit():       # PA6, PA12
            return "PA"
    return None


def policy(slots: Dict[str, Optional[str]], unit_min: int, unit_max: int, unit_minutes: int,
           feeding: bool) -> dict:
    """`slots`: source key -> material text for every slot that reads PRESENT (None/"" when not set).
    Returns the JSON-safe block published as `openace_dryer.units[unit].policy`."""
    limit, feeding_cap, limited_by = int(unit_max), int(unit_max), None
    for key in sorted(slots):
        dry, grip = TABLE.get(family(slots[key]) or "", CAUTIOUS)
        if dry < limit:
            limit, limited_by = dry, key
        feeding_cap = min(feeding_cap, grip)
    limit = max(int(unit_min), min(limit, int(unit_max)))
    minutes = min(DEFAULT_MINUTES, int(unit_minutes))
    choices = []  # type: List[dict]
    for name, (dry, grip) in TABLE.items():
        nominal = min(dry, int(unit_max))
        if nominal > limit:
            continue
        effective = min(nominal, feeding_cap, grip) if feeding else nominal
        times = profile(name, unit_minutes)
        choices.append({"material": name, "temp": nominal, "effective": max(int(unit_min), effective),
                        "minutes": minutes, "min_min": times["min_min"], "max_min": times["max_min"]})
    choices.sort(key=lambda c: (-c["temp"], c["material"]))
    present = [family(m) for m in slots.values()]
    # The sensible default: the highest choice the unit allows that is actually one of the loaded
    # families; with nothing identified, the most cautious one.
    loaded = [c for c in choices if c["material"] in present and c["temp"] == limit]
    recommended = (loaded or [c for c in choices if c["temp"] == limit] or choices or [None])[0]
    return {"limit": limit, "limited_by": limited_by, "feeding": bool(feeding),
            # The ceiling while a print feeds from this unit, whatever is selected.
            "feeding_limit": max(int(unit_min), min(feeding_cap, limit)),
            "recommended": recommended["material"] if recommended else None, "choices": choices}


def resolve(block: dict, material=None, temp=None):
    """The (nominal, effective, reason) a start request means under `block`. `reason` is set, and the
    temperatures are None, when the request is not allowed."""
    choices = {c["material"]: c for c in block["choices"]}
    if material is not None:
        choice = choices.get(family(material) or str(material).upper())
        if choice is None:
            return None, None, "material %s is not available for this unit now" % material
        return choice["temp"], choice["effective"], ""
    if temp is None:
        choice = choices.get(block["recommended"])
        if choice is None:
            return None, None, "no drying temperature is available for this unit"
        return choice["temp"], choice["effective"], ""
    nominal = int(temp)
    if nominal > block["limit"]:
        return None, None, "limit"
    effective = min(nominal, block["feeding_limit"]) if block["feeding"] else nominal
    return nominal, effective, ""


def _whole(value):
    return isinstance(value, int) and not isinstance(value, bool)


def user_profiles_from(records) -> dict:
    """User drying profiles as saved: family -> {temp_c, level_rh, min_min, max_min}, whole numbers.
    A malformed entry is dropped (the built-in profile applies), never an error."""
    out = {}
    if isinstance(records, dict):
        for name, entry in sorted(records.items(), key=lambda item: str(item[0])):
            if name not in TABLE or not isinstance(entry, dict):
                continue
            if all(_whole(entry.get(k)) for k in _PROFILE_KEYS):
                out[name] = {k: entry[k] for k in _PROFILE_KEYS}
    return out


def profile(name, unit_minutes, user=None) -> dict:
    """The drying profile of a material family (§3): temperature, level and times, the user's own
    when one is saved. `max_min` is twice `min_min`, both capped by the unit's maximum."""
    fam = family(name) or str(name or "").upper()
    longest = int(unit_minutes)
    saved = (user or {}).get(fam)
    if saved:
        return {"material": fam, "temp_c": saved["temp_c"], "min_min": min(saved["min_min"], longest),
                "max_min": min(saved["max_min"], longest), "level_rh": saved["level_rh"], "builtin": False}
    dry = TABLE.get(fam, CAUTIOUS)[0]
    usual = min(MIN_MINUTES.get(fam, max(MIN_MINUTES.values())), longest)
    return {"material": fam, "temp_c": dry, "min_min": usual, "max_min": min(2 * usual, longest),
            "level_rh": DEFAULT_LEVEL, "builtin": True}


def check_profile(name, temp_c, level_rh, min_min, max_min, unit_min, unit_max, unit_minutes) -> str:
    """Why a user profile is not acceptable, in words, or "" (§4 OPENACE_DRY_PROFILE)."""
    if name not in TABLE:
        return "%s is not a known material family (%s)" % (name, ", ".join(sorted(TABLE)))
    ceiling = min(TABLE[name][0], int(unit_max))
    if not int(unit_min) <= temp_c <= ceiling:
        return "%d C is outside %d..%d C (%s is not dried above %d C)" % (temp_c, unit_min, ceiling, name, ceiling) \
            if temp_c > ceiling else "%d C is below the unit's minimum of %d C" % (temp_c, unit_min)
    if not LEVEL_RANGE[0] <= level_rh <= LEVEL_RANGE[1]:
        return "humidity %d %% is outside %d..%d %%" % ((level_rh,) + LEVEL_RANGE)
    if not 0 < min_min <= max_min <= int(unit_minutes):
        return "the times must be 0 < minimum <= maximum <= %d minutes" % int(unit_minutes)
    return ""
