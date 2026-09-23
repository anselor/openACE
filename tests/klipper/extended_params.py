"""Literal ports of Klipper's two `GCodeDispatch._get_extended_params` implementations.

Kept in one place so both the harness and the pure serialisation tests exercise the same code.
Both files were fetched on 2026-09-16 and their content verified against the GitHub API blob hashes,
so the exact revision each port reproduces is recorded here and can be re-checked with
`git hash-object klippy/gcode.py` in a Klipper checkout:

  v0.12 form (`extended_r` + `shlex.split`)
    ref:          tag v0.12.0 (tag commit 0d67d9c45d2dc39f8b4be7d1bb54b94b2698a2b6)
    file blob:    07e312f98f3d583b460fb7800e068c93052e259d  (klippy/gcode.py, 19619 bytes)
    last commit touching that file at or before the tag:
                  f97fd7c6e392e376bd1552afdd39a2150d3e21d0  (2022-01-18)
    url:          https://raw.githubusercontent.com/Klipper3d/klipper/v0.12.0/klippy/gcode.py

  v0.13 form (`shlex.shlex(posix=True)` with commenters '#;')
    ref:          master at 9871eeef13b7e9d37287b0df4106b25d7e47bdf8 (2026-09-15)
    file blob:    f18bde12dca9c62e026ada493c99d8929a366191  (klippy/gcode.py, 21351 bytes)
    last commit touching that file:
                  e7592888311aec3893b37badc9c69d35507c951e  (2026-07-30)
    url:          https://raw.githubusercontent.com/Klipper3d/klipper/master/klippy/gcode.py

Re-verify before trusting these ports against a newer Klipper:
  curl -s "https://api.github.com/repos/Klipper3d/klipper/commits?path=klippy/gcode.py&per_page=1"
"""
import re
import shlex


class MalformedCommand(Exception):
    pass


# v0.12.0: strip from the first '#', '*' or ';' with a regex, then shlex.split the remainder.
extended_r = re.compile(
    r'^\s*(?:N[0-9]+\s*)?'
    r'(?P<cmd>[a-zA-Z_][a-zA-Z0-9_]+)(?:\s+|$)'
    r'(?P<args>[^#*;]*?)'
    r'\s*(?:[#*;].*)?$')


def parse_extended_params_v012(commandline):
    m = extended_r.match(commandline)
    if m is None:
        raise MalformedCommand("Malformed command '%s'" % (commandline,))
    try:
        eparams = [earg.split('=', 1) for earg in shlex.split(m.group('args'))]
        return {k.upper(): v for k, v in eparams}
    except ValueError:
        raise MalformedCommand("Malformed command '%s'" % (commandline,))


def parse_extended_params_v013(rawparams):
    """v0.13.0 and master: shlex.shlex(posix) with whitespace_split and commenters '#;'."""
    s = shlex.shlex(rawparams, posix=True)
    s.whitespace_split = True
    s.commenters = '#;'
    try:
        eparams = [earg.split('=', 1) for earg in s]
        return {k.upper(): v for k, v in eparams}
    except ValueError:
        raise MalformedCommand("Malformed command '%s'" % (rawparams,))
