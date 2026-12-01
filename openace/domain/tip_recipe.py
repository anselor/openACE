"""The shared tip-shaping recipe and openACE's tip profiles (TIP-01).

`docs/reference/tip-shaping-recipe.md` is the recipe openACE shares with the screen's own tip
shaping (used when openACE is absent); its JSON block is
shipped byte-for-byte as `openace/recipes/tip_shaping.json` (a drift test keeps the two equal). A
PROFILE is one tip shape: an ordered list of extruder moves with `M400` barrier markers, an optional
unload temperature and (recipe v2, after hardware check H6) an optional fan. The recipe's classes are
the built-in profiles `recipe:pla`, `recipe:abs`, `recipe:soft` and `recipe:petg`; a person can add
their own, kept in saved state only.

Pure: no host types. Distances are mm of filament (positive feeds toward the nozzle), feed rates
mm/min, as in the recipe.
"""
import json
import math
import os
import re
from dataclasses import dataclass
from typing import Dict, List, Mapping, Optional, Sequence, Tuple, Union

RECIPE_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                           "recipes", "tip_shaping.json")
KNOWN_VERSIONS = ("v1",)
BARRIER = "M400"
BUILTIN_PREFIX = "recipe:"
CLASSES = ("pla", "abs", "soft", "petg")
CLASS_LABELS = {"pla": "PLA", "abs": "ABS", "soft": "TPU", "petg": "PETG"}

# Profile validation (spec section 2.2).
NAME_RE = re.compile(r"^[a-z0-9_-]{1,24}$")
MAX_PROFILES = 32
MAX_MOVES = 40
MAX_MOVE_MM = 150.0
MIN_F = 10.0
MAX_F = 6000.0
MAX_DWELL_S = 30.0
MAX_FORWARD_MM = 150.0
MAX_DURATION_S = 120.0
UNLOAD_MARGIN_MM = 10.0
# Fan fields are refused until hardware check H6 shows which fan `M106` drives on the active head.
FAN_ALLOWED = False
# The longest single forward move recipe v1 already runs while the ACE pays out (petg's third cooling
# move, +10 mm at F150 = 4 s). Until hardware check H2 qualifies more, a forward move inside the armed
# span that takes longer is "not qualified" (review note 5).
ARMED_FORWARD_MAX_S = 4.0
# The furthest recipe v1 pulls with the ACE not paying out, before its arm marker: pla/abs -35, -5
# (40 mm), undone by the re-plunge. A profile that pulls further than this before its marker is armed
# before its first pull instead (TIP-01 implementation review, optional guard).
UNASSISTED_PULL_MAX_MM = 40.0


class RecipeError(ValueError):
    """The recipe file is missing, unreadable, of an unknown version, or not a valid recipe."""


@dataclass(frozen=True)
class Move:
    e: float
    f: float
    dwell_s: float = 0.0
    fan: Optional[float] = None

    @property
    def seconds(self) -> float:
        return abs(self.e) / self.f * 60.0 + self.dwell_s


Step = Union[Move, str]


@dataclass(frozen=True)
class Profile:
    name: str
    moves: Tuple[Step, ...]
    temp_c: Optional[float] = None
    fan: Optional[float] = None
    label: str = ""
    builtin: bool = False

    @property
    def display(self) -> str:
        return self.label or self.name


@dataclass(frozen=True)
class Totals:
    forward_mm: float
    reverse_mm: float
    net_retract_mm: float


@dataclass(frozen=True)
class Segment:
    """Moves sent as one G-code script, queued back to back; `arm` = the rollback assist is switched on
    after the barrier before this segment (the first segment with a pull)."""
    moves: Tuple[Move, ...]
    arm: bool = False

    @property
    def pulls(self) -> bool:
        return any(m.e < 0 for m in self.moves)


# ---------------------------------------------------------------------------------------- loading
def _move_from(raw, where: str) -> Step:
    if raw == BARRIER:
        return BARRIER
    if isinstance(raw, (list, tuple)) and len(raw) == 2:
        e, f, dwell, fan = raw[0], raw[1], 0.0, None
    elif isinstance(raw, dict):
        unknown = set(raw) - {"e", "f", "dwell_s", "fan"}
        if unknown:
            raise RecipeError("%s: unknown move fields %s" % (where, sorted(unknown)))
        e, f, dwell, fan = raw.get("e"), raw.get("f"), raw.get("dwell_s", 0.0), raw.get("fan")
    else:
        raise RecipeError("%s: a move is [E, F], {\"e\": ..., \"f\": ...} or \"M400\", not %r" % (where, raw))
    for value, name in ((e, "e"), (f, "f"), (dwell, "dwell_s")):
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            raise RecipeError("%s: %s must be a finite number, not %r" % (where, name, value))
    if fan is not None and (isinstance(fan, bool) or not isinstance(fan, (int, float))):
        raise RecipeError("%s: fan must be a number 0..1, not %r" % (where, fan))
    return Move(float(e), float(f), float(dwell), None if fan is None else float(fan))


def parse_recipe(data) -> dict:
    """Check a decoded recipe object; returns it with each class's moves parsed under `"_moves"`."""
    if not isinstance(data, dict):
        raise RecipeError("the recipe is not a JSON object")
    version = data.get("recipe_version")
    if version not in KNOWN_VERSIONS:
        raise RecipeError("recipe version %r is not one this build knows (%s)"
                          % (version, ", ".join(KNOWN_VERSIONS)))
    classes = data.get("classes")
    if not isinstance(classes, dict) or set(classes) != set(CLASSES):
        raise RecipeError("the recipe must define exactly the classes %s" % ", ".join(CLASSES))
    parsed = {}
    for cls in CLASSES:
        moves = classes[cls].get("moves") if isinstance(classes[cls], dict) else None
        if not isinstance(moves, list) or not moves:
            raise RecipeError("recipe class %s has no moves" % cls)
        steps = tuple(_move_from(m, "recipe class %s move %d" % (cls, i + 1)) for i, m in enumerate(moves))
        if any(isinstance(s, Move) and s.fan is not None for s in steps) and not FAN_ALLOWED:
            raise RecipeError("recipe class %s carries a fan setting, which is refused until it is "
                              "checked which fan it drives" % cls)
        parsed[cls] = steps
    for key in ("unload_temp_min_c", "unload_temp_abs_without_material_c", "unload_temp_max_temp_margin_c"):
        if isinstance(data.get(key), bool) or not isinstance(data.get(key), (int, float)):
            raise RecipeError("recipe %s must be a number" % key)
    if not isinstance(data.get("unload_temps_c"), dict):
        raise RecipeError("recipe unload_temps_c must be an object")
    if data.get("default_class") not in CLASSES:
        raise RecipeError("recipe default_class must be one of %s" % ", ".join(CLASSES))
    out = dict(data)
    out["_moves"] = parsed
    return out


def load_recipe(path: str = RECIPE_PATH) -> dict:
    try:
        with open(path, "r") as handle:
            data = json.load(handle)
    except (OSError, IOError) as exc:
        raise RecipeError("the tip-shaping recipe file could not be read: %s" % exc)
    except ValueError as exc:
        raise RecipeError("the tip-shaping recipe file is not valid JSON: %s" % exc)
    return parse_recipe(data)


def profile_from_class(recipe: dict, cls: str) -> Profile:
    return Profile(BUILTIN_PREFIX + cls, tuple(recipe["_moves"][cls]), None, None,
                   "%s (recipe %s)" % (CLASS_LABELS[cls], recipe["recipe_version"]), True)


def builtin_profiles(recipe: dict) -> Dict[str, Profile]:
    return dict((BUILTIN_PREFIX + cls, profile_from_class(recipe, cls)) for cls in CLASSES)


# ---------------------------------------------------------------------------------------- arithmetic
def moves_of(profile: Profile) -> List[Move]:
    return [m for m in profile.moves if isinstance(m, Move)]


def totals(profile: Profile) -> Totals:
    moves = moves_of(profile)
    forward = sum(m.e for m in moves if m.e > 0)
    reverse = -sum(m.e for m in moves if m.e < 0)
    return Totals(_tidy(forward), _tidy(reverse), _tidy(reverse - forward))


def duration_s(profile: Profile) -> float:
    return round(sum(m.seconds for m in moves_of(profile)), 1)


def _tidy(value: float) -> float:
    rounded = round(value, 3)
    return int(rounded) if rounded == int(rounded) else rounded


def _arm_marker(profile: Profile) -> Optional[int]:
    """Index (in `profile.moves`) of the barrier the rollback assist is armed at: the first `M400`
    marker with a pull after it, as the recipe's macro arms at its M400 before the final pull phase.
    None when no marker precedes a pull."""
    steps = list(profile.moves)
    for i, step in enumerate(steps):
        if step == BARRIER and any(isinstance(s, Move) and s.e < 0 for s in steps[i + 1:]):
            if unassisted_pull_mm(steps[:i]) > UNASSISTED_PULL_MAX_MM + 1e-9:
                return None        # too much pulled before the marker: arm before the first pull
            return i
    return None


def unassisted_pull_mm(steps: Sequence[Step]) -> float:
    """How far `steps` pull the filament back at their deepest, from where it was before their first
    pull: pull travel not undone by a following forward move (forward moves before the first pull do
    not count)."""
    depth = deepest = 0.0
    pulled = False
    for step in steps:
        if not isinstance(step, Move):
            continue
        if step.e < 0:
            pulled = True
            depth += -step.e
        elif pulled:
            depth = max(0.0, depth - step.e)
        deepest = max(deepest, depth)
    return deepest


def segments(profile: Profile) -> Tuple[Segment, ...]:
    """Split at the `M400` markers. The rollback assist is armed after the barrier of the first marker
    that comes before the final pull phase (recipe v1: the M400 after the re-plunge, as the shared
    recipe's macro does), so a re-plunge never runs with the ACE paying out. A profile with no marker
    before any of its pulls gets a forced split before its first reverse move instead: the assist is
    then still armed after a barrier and before any pull. Empty segments are dropped; when the arming
    segment would be empty the arm moves to the next one."""
    out = []  # type: List[Segment]
    current = []  # type: List[Move]
    marker = _arm_marker(profile)
    armed = False
    arm_next = False

    def close():
        nonlocal current, arm_next
        if current:
            out.append(Segment(tuple(current), arm_next))
            arm_next = False
        current = []

    for i, step in enumerate(profile.moves):
        if step == BARRIER:
            close()
            if i == marker and not armed:
                arm_next = armed = True
            continue
        if marker is None and step.e < 0 and not armed:
            close()
            arm_next = armed = True
        current.append(step)
    close()
    return tuple(out)


def armed_span(profile: Profile) -> List[Tuple[int, Move]]:
    """(1-based move number, move) from the first move of the armed segment to the last pull: where
    the ACE pays out."""
    numbered = list(enumerate(moves_of(profile), 1))
    pulls = [n for n, m in numbered if m.e < 0]
    if not pulls:
        return []
    count, first = 0, None
    for segment in segments(profile):
        if segment.arm:
            first = count + 1
            break
        count += len(segment.moves)
    if first is None:
        return []
    return [(n, m) for n, m in numbered if first <= n <= pulls[-1]]


# ---------------------------------------------------------------------------------------- text form
def parse_moves(text: str) -> Tuple[Step, ...]:
    """`"20@400,10@1500,-35@3000,|,-35@3300"`: E@F per move, `|` a barrier; `E@F:D` adds a dwell of D s."""
    steps = []  # type: List[Step]
    for i, item in enumerate(t.strip() for t in str(text or "").split(",")):
        if not item:
            continue
        if item == "|":
            steps.append(BARRIER)
            continue
        match = re.match(r"^([+-]?[0-9.]+)@([0-9.]+)(?::([0-9.]+))?$", item)
        if not match:
            raise ValueError("move %d (%r) is not E@F, for example -35@3000" % (len(moves_only(steps)) + 1, item))
        try:
            e, f = float(match.group(1)), float(match.group(2))
            dwell = float(match.group(3)) if match.group(3) else 0.0
        except ValueError:
            raise ValueError("move %d (%r) is not E@F, for example -35@3000" % (len(moves_only(steps)) + 1, item))
        steps.append(Move(e, f, dwell))
    return tuple(steps)


def moves_only(steps: Sequence[Step]) -> List[Move]:
    return [s for s in steps if isinstance(s, Move)]


def _num(value: float) -> str:
    return ("%g" % value) if value != int(value) else "%d" % int(value)


def format_moves(profile: Profile) -> str:
    parts = []
    for step in profile.moves:
        if step == BARRIER:
            parts.append("|")
        else:
            text = "%s@%s" % (_num(step.e), _num(step.f))
            if step.dwell_s:
                text += ":%s" % _num(step.dwell_s)
            parts.append(text)
    return ",".join(parts)


def profile_to_dict(profile: Profile) -> dict:
    """The saved-state form (also the shape `OPENACE_TIP_PROFILE GET` returns, without the label)."""
    moves = []
    for step in profile.moves:
        if step == BARRIER:
            moves.append(BARRIER)
        elif step.dwell_s or step.fan is not None:
            entry = {"e": step.e, "f": step.f}
            if step.dwell_s:
                entry["dwell_s"] = step.dwell_s
            if step.fan is not None:
                entry["fan"] = step.fan
            moves.append(entry)
        else:
            moves.append([step.e, step.f])
    return {"moves": moves, "temp_c": profile.temp_c, "fan": profile.fan}


def profile_from_dict(name: str, raw) -> Profile:
    if not isinstance(raw, dict) or not isinstance(raw.get("moves"), list):
        raise RecipeError("tip profile %s is not a saved profile" % name)
    steps = tuple(_move_from(m, "tip profile %s move %d" % (name, i + 1)) for i, m in enumerate(raw["moves"]))
    temp = raw.get("temp_c")
    if temp is not None and (isinstance(temp, bool) or not isinstance(temp, (int, float))
                             or not math.isfinite(temp)):
        raise RecipeError("tip profile %s temp_c must be a number or null" % name)
    fan = raw.get("fan")
    if fan is not None and (isinstance(fan, bool) or not isinstance(fan, (int, float))):
        raise RecipeError("tip profile %s fan must be a number or null" % name)
    return Profile(name, steps, None if temp is None else float(temp), None if fan is None else float(fan))


# ---------------------------------------------------------------------------------------- validation
@dataclass(frozen=True)
class HeadLimits:
    """One head's extrude-only limits and unload geometry, read from the printer (`tip_limits`)."""
    label: str
    max_extrude_only_distance: float
    max_extrude_only_velocity: float
    load_mm: float
    capture_mm: float
    margin_mm: float = UNLOAD_MARGIN_MM
    min_extrude_temp: Optional[float] = None
    max_temp: Optional[float] = None


def remainder_mm(profile: Profile, limits: HeadLimits) -> float:
    """What the extruder still retracts after the tip shape to clear the gear nip."""
    return _tidy(limits.load_mm + limits.capture_mm + limits.margin_mm - totals(profile).net_retract_mm)


def name_problem(name: str) -> str:
    if not isinstance(name, str) or name.startswith(BUILTIN_PREFIX):
        return "the name may not start with %r: those are the recipe's own shapes" % BUILTIN_PREFIX
    if not NAME_RE.match(name):
        return "the name must be 1 to 24 characters: lower-case letters, digits, - and _"
    return ""


def shape_problems(profile: Profile) -> List[str]:
    """Every head-independent rule of section 2.2, each as a plain sentence."""
    problems = []
    moves = moves_of(profile)
    if not moves:
        return ["a tip shape needs at least one move"]
    if len(moves) > MAX_MOVES:
        problems.append("a tip shape has at most %d moves; this one has %d" % (MAX_MOVES, len(moves)))
    for n, move in enumerate(moves, 1):
        if not math.isfinite(move.e) or move.e == 0 or abs(move.e) > MAX_MOVE_MM:
            problems.append("move %d (%s mm) must be non-zero and at most %g mm either way"
                            % (n, _num(move.e) if math.isfinite(move.e) else move.e, MAX_MOVE_MM))
        if not math.isfinite(move.f) or not MIN_F <= move.f <= MAX_F:
            problems.append("move %d speed F%s must be %g to %g mm/min" % (n, _num(move.f), MIN_F, MAX_F))
        if not math.isfinite(move.dwell_s) or not 0 <= move.dwell_s <= MAX_DWELL_S:
            problems.append("move %d pause must be 0 to %g s" % (n, MAX_DWELL_S))
        if move.fan is not None and not FAN_ALLOWED:
            problems.append("move %d sets the fan, which is not allowed until it is checked which fan "
                            "that drives" % n)
    if profile.fan is not None and not FAN_ALLOWED:
        problems.append("a fan setting is not allowed until it is checked which fan that drives")
    if problems:
        return problems
    total = totals(profile)
    if not any(m.e < 0 for m in moves):
        problems.append("a tip shape needs at least one retracting move")
    elif total.net_retract_mm <= 0:
        problems.append("a tip shape must pull back more than it pushes (net %s mm)"
                        % _num(-total.net_retract_mm))
    if total.forward_mm > MAX_FORWARD_MM:
        problems.append("the forward moves add up to %s mm; at most %g mm (purging belongs to the load)"
                        % (_num(total.forward_mm), MAX_FORWARD_MM))
    seconds = sum(m.seconds for m in moves)
    if seconds > MAX_DURATION_S:
        problems.append("the tip shape takes about %.0f s; at most %g s" % (seconds, MAX_DURATION_S))
    problems.extend(armed_span_problems(profile))
    return problems


def armed_span_problems(profile: Profile) -> List[str]:
    """Review note 5: while the ACE pays out, the extruder must keep pulling. The ACE 2 raises
    `assist_error` about 1 s after pulling stops, so the time spent not pulling between pulls (forward
    moves and pauses, added up across consecutive moves) may not exceed what recipe v1 already runs
    (`ARMED_FORWARD_MAX_S`) until hardware check H2 qualifies more."""
    problems = []
    span = armed_span(profile)
    last = span[-1][0] if span else 0
    idle, start = 0.0, None
    for n, move in span:
        if move.e < 0:
            if idle > ARMED_FORWARD_MAX_S + 1e-9:
                problems.append("not qualified: %.1f s without pulling (from move %d) while the ACE pays "
                                "out (at most %g s)" % (idle, start, ARMED_FORWARD_MAX_S))
            idle, start = 0.0, None
            if move.dwell_s and n < last:
                idle, start = move.dwell_s, n
            continue
        if start is None:
            start = n
        idle += move.seconds
    return problems


def head_problems(profile: Profile, limits: HeadLimits, temp_c: Optional[float] = None) -> List[str]:
    """The per-head rules: every move within the head's extrude-only distance and speed, the unload
    remainder within (0, max_extrude_only_distance], and the profile's temperature within the heater's
    range."""
    problems = []
    for n, move in enumerate(moves_of(profile), 1):
        if abs(move.e) > limits.max_extrude_only_distance:
            problems.append("move %d (%s mm) exceeds max_extrude_only_distance %s"
                            % (n, _num(move.e), _num(limits.max_extrude_only_distance)))
        if move.f / 60.0 > limits.max_extrude_only_velocity + 1e-9:
            problems.append("move %d (%s mm/s) is faster than max_extrude_only_velocity %s"
                            % (n, _num(round(move.f / 60.0, 2)), _num(round(limits.max_extrude_only_velocity, 2))))
    remainder = remainder_mm(profile, limits)
    if remainder <= 0:
        problems.append("the tip shape pulls back %s mm, which leaves nothing to clear the gears with "
                        "(load %s + capture %s + margin %s mm)"
                        % (_num(totals(profile).net_retract_mm), _num(limits.load_mm),
                           _num(limits.capture_mm), _num(limits.margin_mm)))
    elif remainder > limits.max_extrude_only_distance:
        problems.append("the pull-back after the tip shape (%s mm) exceeds max_extrude_only_distance %s"
                        % (_num(remainder), _num(limits.max_extrude_only_distance)))
    temp = profile.temp_c if temp_c is None else temp_c
    if temp is not None and limits.min_extrude_temp is not None and limits.max_temp is not None:
        if not limits.min_extrude_temp <= temp <= limits.max_temp - 5:
            problems.append("the unload temperature %s C is outside %s..%s C"
                            % (_num(temp), _num(limits.min_extrude_temp), _num(limits.max_temp - 5)))
    return problems


def validate_profile(profile: Profile, head_limits: Mapping[str, Union[HeadLimits, str]]
                     ) -> Tuple[List[str], List[str]]:
    """(problems, notes). `head_limits` maps each configured head to its limits, or to the reason it
    cannot be checked; such heads are skipped and named in the notes ("not checked for Head 4: not
    configured"). Each per-head problem names the head."""
    problems = [] if profile.builtin else ([name_problem(profile.name)] if name_problem(profile.name) else [])
    shape = shape_problems(profile)
    problems.extend(shape)
    notes = []
    if shape:
        return problems, notes
    for head in sorted(head_limits):
        limits = head_limits[head]
        if isinstance(limits, str):
            notes.append(limits)
            continue
        problems.extend("%s: %s" % (limits.label, p) for p in head_problems(profile, limits))
    return problems, notes
