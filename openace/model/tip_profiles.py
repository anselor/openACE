"""Tip profiles and which one an unload uses (TIP-01, spec section 2.2 and 2.3).

A `TipProfileBook` holds the recipe's built-in profiles, the user's own (saved state only: owner rule,
zero-config), the user's material map entries, and per-slot / per-hand-fed-head overrides. Every change
bumps `revision`, which status publishes as `profiles_revision` so a screen knows to re-read.

Pure: no I/O, no host types. The binding persists `to_state()` and applies it only after the write.
"""
import copy
from dataclasses import dataclass
from typing import Dict, Iterable, List, Optional, Tuple

from ..domain import tip_recipe as tr
from ..domain.tip_recipe import Profile

STATE_KEYS = ("profiles", "material_map", "slots", "heads", "revision")


def material_key(material: Optional[str]) -> str:
    """The recipe's key: the first word of the material, upper case ("PLA Silk" -> "PLA")."""
    words = str(material or "").strip().split()
    return words[0].upper() if words else ""


def material_known(material: Optional[str]) -> bool:
    """A material the recipe's rules can read: not empty and not `Unknown`."""
    return _known(material)


def _known(material: Optional[str]) -> bool:
    text = str(material or "").strip()
    return bool(text) and text.upper() != "UNKNOWN"


def class_for(recipe: dict, material: Optional[str], head_target_c: Optional[float]) -> str:
    """The recipe's class rules (recipe section 4): prefixes on the upper-case material; without a
    material (or `Unknown`), the head's target temperature."""
    if _known(material):
        upper = str(material).strip().upper()
        for rule in recipe.get("class_by_material_prefix", ()):
            if upper.startswith(tuple(rule.get("prefixes", ()))) or upper in rule.get("equals", ()):
                return rule["class"]
        return recipe["default_class"]
    t = head_target_c if isinstance(head_target_c, (int, float)) else 0.0
    for rule in recipe.get("class_by_target_temp", ()):
        if t >= rule.get("min_c", float("-inf")) and t <= rule.get("max_c", float("inf")):
            return rule["class"]
    return recipe["default_class"]


def unload_temperature(recipe: dict, profile: Profile, material: Optional[str],
                       max_temp: Optional[float]) -> float:
    """The profile's own temperature, else recipe section 3 (250 by default, the table by material key,
    280 for the ABS shape without a material), capped at the heater's max_temp - 5."""
    if profile.temp_c is not None:
        temp = float(profile.temp_c)
    else:
        temp = float(recipe["unload_temp_min_c"])
        key = material_key(material) if _known(material) else ""
        table = recipe.get("unload_temps_c", {})
        if key and key in table:
            temp = float(table[key])
        elif not key and profile.name == tr.BUILTIN_PREFIX + "abs":
            temp = max(temp, float(recipe["unload_temp_abs_without_material_c"]))
    if isinstance(max_temp, (int, float)):
        temp = min(temp, float(max_temp) - float(recipe.get("unload_temp_max_temp_margin_c", 5)))
    return temp


@dataclass(frozen=True)
class TipChoice:
    profile: Profile
    why: str            # "slot", "head", "material", "material default", "class", "default"


class TipProfileBook:
    def __init__(self, recipe: Optional[dict] = None, recipe_problem: str = "") -> None:
        self.recipe = recipe
        self.recipe_problem = recipe_problem if recipe is None else ""
        self.builtins = tr.builtin_profiles(recipe) if recipe is not None else {}  # type: Dict[str, Profile]
        self.user = {}  # type: Dict[str, Profile]
        self.material_map = {}  # type: Dict[str, str]     # user entries: KEY -> profile name
        self.slots = {}  # type: Dict[str, str]            # "ace0:1" -> profile name
        self.heads = {}  # type: Dict[str, str]            # hand-fed head id -> profile name
        self.revision = 0
        # Start-up check (section 2.7): (profile name, head) -> why that built-in shape is refused there.
        self.refused = {}  # type: Dict[Tuple[str, str], str]

    # ------------------------------------------------------------------ reading
    @property
    def version(self) -> Optional[str]:
        return self.recipe.get("recipe_version") if self.recipe else None

    def profile(self, name: str) -> Optional[Profile]:
        return self.builtins.get(name) or self.user.get(name)

    def profiles(self) -> List[Profile]:
        return [self.builtins[k] for k in sorted(self.builtins)] + [self.user[k] for k in sorted(self.user)]

    def default_material_map(self) -> Dict[str, str]:
        """KEY -> built-in profile, for every material the recipe names."""
        if self.recipe is None:
            return {}
        keys = set(self.recipe.get("unload_temps_c", {}))
        for rule in self.recipe.get("class_by_material_prefix", ()):
            keys.update(rule.get("prefixes", ()))
            keys.update(rule.get("equals", ()))
        return dict((k, tr.BUILTIN_PREFIX + class_for(self.recipe, k, None)) for k in sorted(keys))

    def effective_material_map(self) -> Dict[str, str]:
        merged = self.default_material_map()
        merged.update(self.material_map)
        return merged

    def select(self, slot_key: Optional[str], head: Optional[str], material: Optional[str],
               head_target_c: Optional[float]) -> TipChoice:
        """Section 2.3, first match wins: the slot's (or hand-fed head's) override; the material map (a
        user entry over the default); the recipe's class rules; `recipe:pla`. Raises ValueError when
        no recipe is loaded."""
        if self.recipe is None:
            raise ValueError("the tip-shaping recipe is not loaded: %s" % self.recipe_problem)
        if slot_key and self.slots.get(slot_key) and self.profile(self.slots[slot_key]):
            return TipChoice(self.profile(self.slots[slot_key]), "slot")
        if not slot_key and head and self.heads.get(head) and self.profile(self.heads[head]):
            return TipChoice(self.profile(self.heads[head]), "head")
        key = material_key(material) if _known(material) else ""
        if key and self.profile(self.material_map.get(key, "")):
            return TipChoice(self.profile(self.material_map[key]), "material")
        if key and key in self.default_material_map():
            return TipChoice(self.builtins[self.default_material_map()[key]], "material default")
        cls = class_for(self.recipe, material, head_target_c)
        if cls in tr.CLASSES:
            return TipChoice(self.builtins[tr.BUILTIN_PREFIX + cls], "class")
        return TipChoice(self.builtins[tr.BUILTIN_PREFIX + "pla"], "default")

    def uses_of(self, name: str) -> List[Tuple[str, str]]:
        """Where `name` is selected: ("material", KEY), ("slot", "ace0:1"), ("head", "h2")."""
        found = [("material", k) for k, v in sorted(self.material_map.items()) if v == name]
        found += [("slot", k) for k, v in sorted(self.slots.items()) if v == name]
        found += [("head", k) for k, v in sorted(self.heads.items()) if v == name]
        return found

    def in_use_by(self, name: str) -> List[Tuple[str, str]]:
        """Like `uses_of`, plus the default material map for a built-in profile."""
        found = self.uses_of(name)
        if name in self.builtins:
            user = set(self.material_map)
            found = [("material", k) for k, v in self.default_material_map().items()
                     if v == name and k not in user] + found
            found.sort(key=lambda item: ({"material": 0, "slot": 1, "head": 2}[item[0]], item[1]))
        return found

    # ------------------------------------------------------------------ state
    def to_state(self) -> dict:
        return {"profiles": dict((n, tr.profile_to_dict(p)) for n, p in sorted(self.user.items())),
                "material_map": dict(sorted(self.material_map.items())),
                "slots": dict(sorted(self.slots.items())), "heads": dict(sorted(self.heads.items())),
                "revision": int(self.revision)}

    def load_state(self, state) -> List[str]:
        """Restore saved profiles and selections. What cannot be read is dropped and named."""
        warnings = []
        self.user, self.material_map, self.slots, self.heads = {}, {}, {}, {}
        if not isinstance(state, dict):
            return warnings if state in (None, {}) else ["saved tip profiles were unreadable and were ignored"]
        for name, raw in sorted((state.get("profiles") or {}).items()):
            try:
                if tr.name_problem(name):
                    raise tr.RecipeError(tr.name_problem(name))
                self.user[name] = tr.profile_from_dict(name, raw)
            except (tr.RecipeError, TypeError, ValueError) as exc:
                warnings.append("dropped saved tip profile %r: %s" % (name, exc))
        for field, target in (("material_map", self.material_map), ("slots", self.slots), ("heads", self.heads)):
            for key, name in sorted((state.get(field) or {}).items()):
                if isinstance(key, str) and isinstance(name, str) and (self.profile(name) or self.recipe is None):
                    target[key] = name
                else:
                    warnings.append("dropped tip profile choice %s %r -> %r (no such profile)" % (field, key, name))
        revision = state.get("revision", 0)
        self.revision = revision if isinstance(revision, int) and not isinstance(revision, bool) and revision >= 0 else 0
        return warnings

    def candidate(self) -> "TipProfileBook":
        """A copy to edit; the binding persists its `to_state()` and then `adopt`s it."""
        other = copy.copy(self)
        other.user, other.material_map = dict(self.user), dict(self.material_map)
        other.slots, other.heads = dict(self.slots), dict(self.heads)
        other.revision = self.revision + 1
        return other

    def adopt(self, other: "TipProfileBook") -> None:
        self.user, self.material_map = other.user, other.material_map
        self.slots, self.heads, self.revision = other.slots, other.heads, other.revision

    def check_heads(self, limits_by_head) -> List[str]:
        """Start-up (section 2.7): each built-in shape against each head's limits. A shape that does not
        fit a head is refused for that shape on that head only, with the reason; returns the reasons.
        `limits_by_head`: head id -> HeadLimits, or None when the head cannot be checked yet."""
        self.refused = {}
        for name in sorted(self.builtins):
            profile = self.builtins[name]
            for head in sorted(limits_by_head):
                limits = limits_by_head[head]
                if limits is None:
                    continue
                problems = tr.head_problems(profile, limits)
                if problems:
                    self.refused[(name, head)] = ("%s tip shape not usable on %s: %s"
                                                  % (tr.CLASS_LABELS[name[len(tr.BUILTIN_PREFIX):]],
                                                     limits.label, problems[0]))
        return [self.refused[key] for key in sorted(self.refused)]

    def names(self) -> Iterable[str]:
        return list(self.builtins) + list(self.user)
