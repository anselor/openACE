"""Serialise and strip G-code parameters so a wrapped command can be rebuilt without corruption.

Klipper parses extended (non-traditional) command parameters with `GCodeDispatch._get_extended_params`.
Two upstream forms exist and this module is safe under both:
  * Klipper <= v0.12.0: `extended_r` strips everything from the FIRST `#`, `*` or `;` in the command line,
    then `shlex.split(eargs)` (POSIX) splits the remainder and each token is `split('=', 1)`.
  * Klipper >= v0.13.0 / master: `shlex.shlex(rawparams, posix=True)` with `whitespace_split = True` and
    `commenters = '#;'`, then the same `split('=', 1)`.
The exact revisions this module is checked against (refs, commit SHAs and file blob hashes) are recorded
in tests/klipper/extended_params.py, which ports both forms verbatim.
Because the older form cuts at `#`, `*` and `;` even inside quotes, values containing those characters (or a
newline) cannot be carried by any extended command and are rejected here instead of being silently truncated.
"""
import re
from typing import Dict, Iterable, List, Optional, Tuple

REJECTED_CHARS = ("#", "*", ";", "\n", "\r")
_KEY_RE = re.compile(r"^[A-Z_][A-Z0-9_]*$")
_NEEDS_QUOTES = re.compile(r"[\s'\"\\=]")


class ParamError(Exception):
    pass


def quote_param_value(value: str) -> str:
    """POSIX single-quote a value the way `shlex.split` will undo. Raises on characters the parser cannot carry."""
    text = "" if value is None else str(value)
    for bad in REJECTED_CHARS:
        if bad in text:
            raise ParamError("value %r contains %r, which Klipper's extended-command parser treats as a comment "
                             "or line break and cannot carry" % (text, bad))
    if text and not _NEEDS_QUOTES.search(text):
        return text
    return "'" + text.replace("'", "'\\''") + "'"


def serialize_extended_params(command: str, params: Dict[str, str], order: Optional[Iterable[str]] = None) -> str:
    """Rebuild a full extended command line that `_get_extended_params` parses back to `params`."""
    keys = list(order) if order is not None else list(params)
    parts = [command]
    for key in keys:
        if key not in params:
            continue
        up = str(key).upper()
        if not _KEY_RE.match(up):
            raise ParamError("parameter name %r is not a valid Klipper extended parameter name" % (key,))
        parts.append("%s=%s" % (up, quote_param_value(params[key])))
    return " ".join(parts)


_TOKEN_RE = re.compile(r"""\s*\b(OPENACE_[A-Z0-9_]*)\s*=\s*("[^"]*"|'[^']*'|\S+)""")


def strip_openace_tokens(raw: str) -> Tuple[str, Dict[str, str]]:
    """Remove `OPENACE_*=<value>` tokens from a RAW command line remainder, returning the remainder and the
    tokens found. Used for M23, whose filename is `gcmd.get_raw_command_parameters().strip()` upstream
    (klippy/extras/virtual_sdcard.py `cmd_M23`), so the rest of the line must be forwarded byte-for-byte."""
    found = {}  # type: Dict[str, str]

    def take(m):
        value = m.group(2)
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        found[m.group(1)] = value
        return ""

    remainder = _TOKEN_RE.sub(take, raw)
    return remainder.strip(), found
