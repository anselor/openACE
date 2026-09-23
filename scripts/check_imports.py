#!/usr/bin/env python3
"""Fail if anything under a package imports a module it is not allowed to.

`grep` cannot do this job: the phase-2 plan, the docstrings and the comments all talk about `klippy`,
`configfile` and `import serial` on purpose, and a text match on those words rejects correct source.
This walks the tree with `ast` and looks at real `Import` / `ImportFrom` statements only.

Usage: check_imports.py <package-dir> [...] [--forbid name,...] [--allow-in name=path/prefix ...]

Default forbidden roots: serial, klippy, extras, configfile.

`--allow-in serial=openace/transport` carves out the ONE place a forbidden import belongs. Phase 3 needs
exactly that: `openace/transport/serial_port.py` is the only module that may `import serial`, so a driver
or the coordinator cannot start doing blocking I/O of its own without this gate failing.
"""
import argparse
import ast
import os
import sys

DEFAULT_FORBIDDEN = ("serial", "klippy", "extras", "configfile")


def imported_roots(tree):
    """Every top-level module name a file imports, as (root, full_name, lineno)."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield alias.name.split(".")[0], alias.name, node.lineno
        elif isinstance(node, ast.ImportFrom):
            if node.level:                      # relative import: never an outside package
                continue
            if node.module:
                yield node.module.split(".")[0], node.module, node.lineno


def allowed_here(root, path, allowances):
    """Is this forbidden root explicitly allowed for this file's location?"""
    normalised = os.path.normpath(path).replace(os.sep, "/")
    return any(normalised.startswith(prefix.rstrip("/") + "/") or normalised == prefix
               for prefix in allowances.get(root, ()))


def check_file(path, forbidden, allowances=None):
    with open(path, "rb") as f:
        source = f.read()
    try:
        tree = ast.parse(source, filename=path)
    except SyntaxError as e:
        return ["%s:%s: syntax error: %s" % (path, e.lineno, e.msg)]
    allowances = allowances or {}
    return ["%s:%d: imports %r, which %s must not import"
            % (path, lineno, full, os.path.dirname(path) or path)
            for root, full, lineno in imported_roots(tree)
            if root in forbidden and not allowed_here(root, path, allowances)]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("paths", nargs="+")
    parser.add_argument("--forbid", default=",".join(DEFAULT_FORBIDDEN))
    parser.add_argument("--allow-in", action="append", default=[], metavar="NAME=PATH",
                        help="permit NAME to be imported by files under PATH (repeatable)")
    args = parser.parse_args(argv)
    forbidden = {name.strip() for name in args.forbid.split(",") if name.strip()}
    allowances = {}
    for entry in args.allow_in:
        name, _, prefix = entry.partition("=")
        if not name or not prefix:
            parser.error("--allow-in takes NAME=PATH, got %r" % entry)
        allowances.setdefault(name.strip(), []).append(prefix.strip().replace(os.sep, "/"))
    problems = []
    for path in args.paths:
        if os.path.isfile(path):
            problems += check_file(path, forbidden, allowances)
            continue
        for dirpath, dirnames, filenames in os.walk(path):
            dirnames[:] = sorted(d for d in dirnames if d != "__pycache__")
            for name in sorted(filenames):
                if name.endswith(".py"):
                    problems += check_file(os.path.join(dirpath, name), forbidden, allowances)
    for problem in problems:
        print(problem, file=sys.stderr)
    if problems:
        print("check_imports: %d forbidden import(s)" % len(problems), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
