"""REL-02: notice an old, shadowing or edited copy of a macro openACE itself ships.

Printer-agnostic. A printer target only DECLARES, as data, which macros its shipped config defines
(`SHIPPED_MACROS`: name -> (variable_openace_rev, sha256 of the committed `gcode` body, declared
variables), and `MACRO_LABELS`). This module does the comparison, so no printer target or adapter file
hashes anything (GEN-04, owner 2026-11-29: a target never recognises macro text by hash). It is only
ever applied to openACE-owned macros: a name that does not start with `_OPENACE_` is skipped, so it can
never become a fingerprint of another package's macros.
"""
import hashlib

OWN_PREFIX = "_OPENACE_"


def shipped_macro_problems(settings, shipped, labels, with_short=False):
    """One plain sentence per openACE-owned macro that does not match what this version ships.

    `settings` is Klipper's configfile status (`section -> option -> value`, sections lower-case).
    An old copy in a user file (its own revision, or none), an edit of the shipped file (same revision,
    different body), and a variable the shipped macro does not declare are each reported. A macro that
    is not loaded at all is left to the load preflight, which names it. With `with_short`, each item is
    (full sentence, one short line for a screen)."""
    problems = []
    for name in sorted(shipped or {}):
        if not str(name).upper().startswith(OWN_PREFIX):
            continue
        rev, digest, variables = shipped[name]
        section = (settings or {}).get("gcode_macro " + name.lower())
        if not isinstance(section, dict):
            continue
        label = (labels or {}).get(name, name)
        raw = section.get("variable_openace_rev")
        try:
            found = int(str(raw).strip()) if raw is not None else None
        except ValueError:
            found = None
        if found is None:
            problems.append(("The %s in your config has no revision: it is older than this openACE "
                             "(expected revision %d). A copy in openace.cfg may be replacing the shipped "
                             "one." % (label, rev), "The %s in your config is out of date." % label))
        elif found != rev:
            word = "older" if found < rev else "newer"
            problems.append(("The %s in your config is %s than this openACE (revision %d, expected %d). "
                             "A copy in openace.cfg may be replacing the shipped one." % (label, word, found, rev),
                             "The %s in your config is %s than this openACE." % (label, word)))
        elif hashlib.sha256(str(section.get("gcode", "")).encode("utf-8")).hexdigest() != digest:
            problems.append(("The %s in your config differs from the one this openACE ships; it may "
                             "have been edited." % label, "The %s in your config was edited." % label))
        extra = sorted(k[len("variable_"):] for k in section
                       if k.startswith("variable_") and k[len("variable_"):] not in variables)
        for variable in extra:
            text = "The %s setting %s in your config is not used by this version." % (label, variable)
            problems.append((text, text))
    return problems if with_short else [full for full, _short in problems]
