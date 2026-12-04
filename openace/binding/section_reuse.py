"""REL-04 F2a: hand back unchanged status sections as the objects already served.

A status build makes new objects for everything, so Klipper's webhooks diff compared the whole tree
field by field on every subscription tick, and an in-process reader could not tell "unchanged" without
comparing too. After each build, every top-level section that compares equal (`==`, in C) to the
previous build's is replaced by the previous object. Nothing is skipped and nothing is keyed: equal
content is equal content, so this cannot serve stale data.

Run it only on FULLY ASSEMBLED output: a section that a later step changes in place must never be one
that was already served. The result is always a new top-level dict; the previous one is not touched.

`==` is Python's equality, so 1, 1.0 and True compare equal, and that is deliberate: Klipper's
webhooks subscription diff compares each field with the same `==`/`!=`, so a change only between such
values was never sent to a subscriber before either. A section whose only change is of that kind keeps
its previous representation. A top-level value of a different type is never reused.
"""
from typing import Any, Dict, Mapping, Optional, Tuple

_MISSING = object()


def reuse_equal_sections(new: Mapping[str, Any],
                         previous: Optional[Mapping[str, Any]]) -> Tuple[Dict[str, Any], int]:
    """(a new dict with `new`'s keys, the number of sections taken from `previous`)."""
    if not previous:
        return dict(new), 0
    out = {}
    reused = 0
    for key, value in new.items():
        old = previous.get(key, _MISSING)
        if old is not _MISSING and type(old) is type(value) and (old is value or old == value):
            out[key] = old
            reused += old is not value
        else:
            out[key] = value
    return out, reused
