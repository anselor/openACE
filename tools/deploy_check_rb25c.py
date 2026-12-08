#!/usr/bin/env python3
"""RB-25C rev 10 deploy check (docs/design/2026-12-07-rb25-unknown-routes-converge.md §8, test R8-12).

The ZR-Ultra target ships interim route values for Head 2 (E 1500 mm, occupant bound 1700 mm) until H0
measures the route lengths of A1, A2 and A4 on hardware. The build is not deployed while any interim entry
lacks one of those route lengths.

Run from the repository root:

    python3 tools/deploy_check_rb25c.py

Exit status 0: nothing interim ships without its route lengths, and every shipped route's bound (route - 100)
covers its head's shipped expected clear point (rev 11b, §3.4.5). Exit status 1: the problems are printed.
This is deliberately NOT part of the normal test gate: H0 is a hardware step that comes later.
"""
import importlib.util
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FEEDER_GRIP_MARGIN_MM = 100.0     # openace/coordinator/pair_bounds.py: U = route - this


def problems(table):
    """Every reason the route table may not deploy: an interim entry without a shipped route length for each
    of its slots."""
    found = []
    for head, entry in sorted((table or {}).items()):
        if not isinstance(entry, dict) or not entry.get("interim"):
            continue
        routes = entry.get("route_mm") or {}
        missing = [label for label in entry.get("route_slots") or () if not routes.get(label)]
        if missing or not entry.get("route_slots"):
            found.append("%s ships interim values (expected_clear_mm %s, occupant_bound_mm %s) without H0 route "
                         "lengths for %s" % (head, entry.get("expected_clear_mm"), entry.get("occupant_bound_mm"),
                                             ", ".join(missing) or "its slots"))
    # rev 11b (§3.4.5): a shipped route whose bound (route - the feeder grip) is short of the head's shipped E
    # makes U < E by construction: a shipping error, not a runtime case
    for head, entry in sorted((table or {}).items()):
        if not isinstance(entry, dict):
            continue
        e = entry.get("expected_clear_mm")
        for label, route in sorted((entry.get("route_mm") or {}).items()):
            if e and route and float(route) - FEEDER_GRIP_MARGIN_MM < float(e):
                found.append("%s ships route_mm %s %s: its bound %s is short of the head's expected_clear_mm %s"
                             % (head, label, route, float(route) - FEEDER_GRIP_MARGIN_MM, e))
    return found


def shipped_table():
    sys.path.insert(0, ROOT)
    path = os.path.join(ROOT, "klipper", "extras", "openace_printer_zr_ultra.py")
    spec = importlib.util.spec_from_file_location("openace_printer_zr_ultra_check", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.ROUTE_DEFAULTS


def main():
    found = problems(shipped_table())
    if found:
        print("RB-25C deploy check FAILED: do not deploy (H0 first, spec section 8):")
        for line in found:
            print("  - " + line)
        return 1
    print("RB-25C deploy check passed: no interim route values ship without H0 route lengths.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
