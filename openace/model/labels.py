"""What a person calls a unit and a slot (owner, 2026-11-28: "Users are not accustomed to
0-indexing... Why not go with ace A, ace B. Then slots can be A1, A2, B1, B2").

Each registered unit has a display LETTER. openACE owns it and publishes it, so every front end
agrees. It is given when the unit is registered (the lowest free letter) and then never moves: not
on reconnect, rename, restart, or when another unit is removed. Internal ids (`ace0`, `ace0:1`) stay
exactly as they are in saved state, configuration, keys and command arguments; people just stop
seeing them. A custom unit name is an added description, never a replacement for the letter.

Pure: no I/O, no host types. The binding and the Klipper layer both use these functions, so a label
is spelled the same everywhere.
"""
import re
from typing import Dict, Iterable, Mapping, Optional, Tuple

_LETTER = re.compile(r"^[A-Z]+$")
_SLOT_LABEL = re.compile(r"^([A-Za-z]+)([0-9]+)$")


def letter_for_index(index: int) -> str:
    """0 -> "A", 25 -> "Z", 26 -> "AA" (nobody has 27 units; the sequence simply never runs out)."""
    index = int(index)
    if index < 0:
        raise ValueError("letter index must be >= 0")
    out = ""
    index += 1
    while index:
        index, rem = divmod(index - 1, 26)
        out = chr(ord("A") + rem) + out
    return out


def valid_letter(value) -> bool:
    return isinstance(value, str) and bool(_LETTER.match(value))


def next_free_letter(taken: Iterable[str]) -> str:
    """The lowest letter nothing in `taken` uses: what a unit registered now would get."""
    used = set(taken)
    index = 0
    while letter_for_index(index) in used:
        index += 1
    return letter_for_index(index)


def assign_unit_letters(existing: Optional[Mapping[str, str]], unit_ids: Iterable[str]) -> Dict[str, str]:
    """Letters for exactly `unit_ids`: a unit that has one keeps it, a unit that is gone gives its
    letter up, and each unit without one takes the lowest free letter, in sorted id order (so saved
    state from before letters existed reads ace0 -> A, ace1 -> B, and keeps them from then on).
    A malformed or duplicated stored letter is treated as absent."""
    wanted = sorted(set(unit_ids))
    result = {}  # type: Dict[str, str]
    for unit_id in wanted:
        letter = (existing or {}).get(unit_id)
        if valid_letter(letter) and letter not in result.values():
            result[unit_id] = letter
    for unit_id in wanted:
        if unit_id not in result:
            result[unit_id] = next_free_letter(result.values())
    return result


def unit_description(unit_id: str, name: Optional[str]) -> str:
    """The custom name when it really is one: not empty and not just the unit's id."""
    text = str(name or "").strip()
    return "" if not text or text == unit_id else text


def unit_title(letters: Optional[Mapping[str, str]], unit_id: str, name: Optional[str] = None) -> str:
    """"ACE A", plus " - <name>" where a full title is wanted and a real custom name exists. A unit
    with no letter (not registered) is named by its id."""
    letter = (letters or {}).get(unit_id)
    title = "ACE %s" % letter if letter else "ACE %s" % unit_id
    described = unit_description(unit_id, name)
    return "%s - %s" % (title, described) if described else title


def slot_label(letters: Optional[Mapping[str, str]], unit_id: str, slot: int) -> str:
    """Letter + 1-based slot number: ace0 slot index 1 -> "A2". A unit with no letter (not
    registered) falls back to "<id> slot <n>"."""
    letter = (letters or {}).get(unit_id)
    if letter:
        return "%s%d" % (letter, int(slot) + 1)
    return "%s slot %d" % (unit_id, int(slot) + 1)


def slot_words(letters: Optional[Mapping[str, str]], unit_id: str, slot: int) -> str:
    """A slot as log lines name it: "ACE A slot 2" (1-based). A unit with no letter keeps its id:
    "ace1 slot 1"."""
    letter = (letters or {}).get(unit_id)
    return "%s slot %d" % ("ACE %s" % letter if letter else unit_id, int(slot) + 1)


def source_label(letters: Optional[Mapping[str, str]], source: Optional[str]) -> Optional[str]:
    """The slot label of a source key (`ace0:1` -> "A2"); None for a hand-fed head (`external:h0`),
    for no source, and for a unit that has no letter."""
    if not source or ":" not in source or source.startswith("external:"):
        return None
    unit_id, _sep, slot = source.rpartition(":")
    if not slot.isdigit() or not (letters or {}).get(unit_id):
        return None
    return slot_label(letters, unit_id, int(slot))


def resolve_unit(text: Optional[str], letters: Optional[Mapping[str, str]]) -> Optional[str]:
    """A UNIT argument as typed -> the unit id it names. An existing id always wins; otherwise a bare
    letter (any case) names the unit that carries it. Anything else is returned unchanged, so the
    command's own "unknown unit" answer still names what was typed."""
    if text is None:
        return None
    raw = str(text)
    letters = letters or {}
    if raw in letters:
        return raw
    wanted = raw.strip().upper()
    for unit_id, letter in letters.items():
        if letter == wanted:
            return unit_id
    return raw


def parse_slot_label(text: Optional[str], letters: Optional[Mapping[str, str]]) -> Optional[Tuple[str, int]]:
    """"A2" (any case) -> ("ace0", 1) when a unit carries that letter and the number is >= 1; else
    None. The slot index returned is 0-based, as every command and key spells it."""
    match = _SLOT_LABEL.match(str(text or "").strip())
    if not match:
        return None
    wanted, number = match.group(1).upper(), int(match.group(2))
    if number < 1:
        return None
    for unit_id, letter in (letters or {}).items():
        if letter == wanted:
            return unit_id, number - 1
    return None


def relabel_units(text, letters: Optional[Mapping[str, str]]) -> str:
    """Unit ids inside a message a person will read, reworded with the labels: `ace0:1` and
    "ace0 slot 2" -> "A2"; "unit ace0" and a bare `ace0` -> "ACE A".

    Left alone on purpose: a command argument (`UNIT=ace0`), a config section (`[openace_unit ace0]`),
    a path, and an id given in parentheses as the reference beside its label ("ACE B registered
    (ace1)"). Only units that have a letter are touched."""
    text = str(text or "")
    lettered = {u: l for u, l in (letters or {}).items() if l}
    if not lettered:
        return text
    ids = "|".join(re.escape(u) for u in sorted(lettered, key=len, reverse=True))
    text = re.sub(r"(?<![=\w/])(?:slot )?(%s):(\d+)\b" % ids,
                  lambda m: slot_label(lettered, m.group(1), int(m.group(2))), text)
    text = re.sub(r"(?<![=\w/])(?:(?:ACE unit|[Uu]nit) )?(%s) slot (\d+)\b" % ids,
                  lambda m: slot_label(lettered, m.group(1), int(m.group(2)) - 1), text)
    text = re.sub(r"(?<![=\w/])(?:ACE unit|[Uu]nit) (%s)\b(?!:\d|=)" % ids,
                  lambda m: unit_title(lettered, m.group(1)), text)
    text = re.sub(r"(?<![=\w/(\-])(?<!openace_unit )(%s)\b(?!:\d|=)" % ids,
                  lambda m: unit_title(lettered, m.group(1)), text)
    return text


def apply_label_params(params, letters: Optional[Mapping[str, str]],
                       pairs=(("UNIT", "SLOT"), ("PROBE_UNIT", "PROBE_SLOT"))) -> Optional[str]:
    """Let a command be typed with the labels a person sees. Rewrites `params` (a command's parsed
    parameter dict) in place to the internal forms every command already takes, and returns a
    problem to refuse with, or None.

    `UNIT=A` (any case) names the registered unit with that letter; `SLOT=A2` stands for that unit
    and its 0-based slot (`UNIT=ace0 SLOT=1`). Every existing form is left exactly as typed."""
    for unit_key, slot_key in pairs:
        typed_unit = params.get(unit_key)
        if typed_unit is not None:
            params[unit_key] = resolve_unit(typed_unit, letters)
        typed_slot = params.get(slot_key)
        named = parse_slot_label(typed_slot, letters) if typed_slot is not None else None
        if named is None:
            continue
        unit_id, index = named
        if typed_unit is not None and params[unit_key] != unit_id:
            return ("%s=%s names a slot of %s, but %s=%s was also given; give one or the other"
                    % (slot_key, typed_slot, unit_title(letters, unit_id), unit_key, typed_unit))
        params[unit_key] = unit_id
        params[slot_key] = str(index)
    return None
