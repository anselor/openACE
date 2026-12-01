"""Tip-profile commands (TIP-01 section 2.2): create, delete and read tip profiles, and choose one per
material, per ACE slot or per hand-fed head.

Profiles and choices live in saved state only (owner rule: zero-config, never config sections). Every
change is persisted first and applied only after the write succeeded, and bumps the book's revision,
which status publishes as `profiles_revision`.

The printer-dependent checks (each configured head's extrude-only limits) and the "is it in use right
now" checks are supplied by the host as plain values, so this module stays pure.
"""
import json
from typing import Callable, Dict, List, Mapping, Optional, Tuple, Union

from ..domain import tip_recipe as tr
from ..model.tip_profiles import TipProfileBook, material_key
from .commands import EditResult


HeadLimitMap = Mapping[str, Union[tr.HeadLimits, str]]


def profile_summary(book: TipProfileBook, profile: tr.Profile, with_moves: bool) -> dict:
    total = tr.totals(profile)
    row = {"name": profile.name, "label": profile.display, "builtin": profile.builtin,
           "net_retract_mm": total.net_retract_mm, "forward_mm": total.forward_mm,
           "reverse_mm": total.reverse_mm, "unload_temp_c": profile.temp_c, "fan": profile.fan,
           "duration_s": tr.duration_s(profile)}
    if with_moves:
        row["moves"] = tr.format_moves(profile)
    return row


class TipProfileEditor:
    def __init__(self, book: TipProfileBook, persist: Callable[[dict], None],
                 read_only: Callable[[], str]) -> None:
        """`persist(state)` writes the book's saved state (raises on failure); `read_only()` is why
        nothing may be saved right now, or ""."""
        self.book = book
        self._persist = persist
        self._read_only = read_only

    # ------------------------------------------------------------------ helpers
    def _commit(self, candidate: TipProfileBook, message: str) -> EditResult:
        why = self._read_only()
        if why:
            return EditResult(False, why)
        try:
            self._persist(candidate.to_state())
        except Exception as exc:
            return EditResult(False, "the tip profiles could not be saved, so nothing changed: %s" % exc)
        self.book.adopt(candidate)
        return EditResult(True, message)

    def _uses_text(self, uses: List[Tuple[str, str]], labels: Callable[[str, str], str]) -> str:
        return ", ".join(labels(kind, key) for kind, key in uses)

    # ------------------------------------------------------------------ profiles
    def set_profile(self, name: str, moves_text: Optional[str], from_name: Optional[str],
                    temp: Optional[float], head_limits: HeadLimitMap, busy: str = "") -> EditResult:
        """Create or replace a user profile. `busy`: why this profile may not change right now ("")."""
        if self.book.recipe is None:
            return EditResult(False, "tip shaping is unavailable: %s" % self.book.recipe_problem)
        problem = tr.name_problem(name or "")
        if problem:
            return EditResult(False, problem)
        if busy:
            return EditResult(False, busy)
        base = None
        if from_name:
            base = self.book.profile(from_name)
            if base is None:
                return EditResult(False, "there is no tip profile %r to copy" % from_name)
        elif name not in self.book.user and moves_text is None:
            return EditResult(False, "a new tip profile needs its moves, or a profile to copy")
        if base is None:
            base = self.book.user.get(name)
        if moves_text is not None:
            try:
                moves = tr.parse_moves(moves_text)
            except ValueError as exc:
                return EditResult(False, str(exc))
        else:
            moves = base.moves
        temp_c = base.temp_c if (temp is None and base is not None) else temp
        profile = tr.Profile(name, tuple(moves), temp_c, None)
        if name not in self.book.user and len(self.book.user) >= tr.MAX_PROFILES:
            return EditResult(False, "there are already %d tip profiles; delete one first" % tr.MAX_PROFILES)
        problems, notes = tr.validate_profile(profile, head_limits)
        if problems:
            return EditResult(False, "tip profile %s refused: %s" % (name, "; ".join(problems)))
        candidate = self.book.candidate()
        candidate.user[name] = profile
        total = tr.totals(profile)
        message = "tip profile %s saved (pulls back %s mm net, about %.0f s)" % (
            name, total.net_retract_mm, tr.duration_s(profile))
        if notes:
            message += "; " + "; ".join(notes)
        return self._commit(candidate, message)

    def delete_profile(self, name: str, labels: Callable[[str, str], str], busy: str = "") -> EditResult:
        if name in self.book.builtins:
            return EditResult(False, "%s is one of the recipe's own shapes and cannot be deleted" % name)
        if name not in self.book.user:
            return EditResult(False, "there is no tip profile %r" % name)
        if busy:
            return EditResult(False, busy)
        uses = self.book.uses_of(name)
        if uses:
            return EditResult(False, "tip profile %s is still chosen for %s; choose another there first"
                              % (name, self._uses_text(uses, labels)))
        candidate = self.book.candidate()
        del candidate.user[name]
        return self._commit(candidate, "tip profile %s deleted" % name)

    def get(self, name: Optional[str], labels: Callable[[str, str], str]) -> Tuple[bool, str]:
        """One JSON line: one profile with its moves, or everything a screen needs to edit them."""
        if name:
            profile = self.book.profile(name)
            if profile is None:
                return False, "there is no tip profile %r" % name
            return True, json.dumps(profile_summary(self.book, profile, True), sort_keys=True)
        doc = {"recipe_version": self.book.version, "profiles_revision": self.book.revision,
               "profiles": [profile_summary(self.book, p, True) for p in self.book.profiles()],
               "material_map": self.book.effective_material_map(),
               "slots": dict((labels("slot", k), v) for k, v in sorted(self.book.slots.items())),
               "heads": dict((labels("head", k), v) for k, v in sorted(self.book.heads.items()))}
        return True, json.dumps(doc, sort_keys=True)

    # ------------------------------------------------------------------ choices
    def select(self, kind: str, key: str, profile_name: str, where: str,
               head_limits: HeadLimitMap) -> EditResult:
        """Choose `profile_name` (or DEFAULT, to clear the choice) for a material KEY, a slot "ace0:1"
        or a hand-fed head. `where` is the plain label for messages ("PLA", "A2", "Head 3");
        `head_limits` the heads the profile can run on there."""
        if self.book.recipe is None:
            return EditResult(False, "tip shaping is unavailable: %s" % self.book.recipe_problem)
        clear = str(profile_name or "").strip().upper() == "DEFAULT"
        profile = None if clear else self.book.profile(profile_name)
        if not clear and profile is None:
            return EditResult(False, "there is no tip profile %r" % profile_name)
        if profile is not None:
            problems = []
            for head in sorted(head_limits):
                limits = head_limits[head]
                if isinstance(limits, tr.HeadLimits):
                    problems.extend("%s: %s" % (limits.label, p) for p in tr.head_problems(profile, limits))
            if problems:
                return EditResult(False, "%s cannot be used for %s: %s"
                                  % (profile.display, where, "; ".join(problems)))
        candidate = self.book.candidate()
        table = {"material": candidate.material_map, "slot": candidate.slots, "head": candidate.heads}[kind]
        if clear:
            table.pop(key, None)
            return self._commit(candidate, "%s uses the default tip shape again" % where)
        table[key] = profile.name
        return self._commit(candidate, "%s now uses the tip shape %s" % (where, profile.display))


def material_select_key(text: str) -> str:
    """MATERIAL= as typed -> the recipe's key (first word, upper case)."""
    return material_key(text)
