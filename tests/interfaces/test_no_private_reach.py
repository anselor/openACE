"""The core and the binding use a unit only through its declared protocols (the unit contract).

Every reach past `FilamentUnit` / `UnitDriver` is a place where device behaviour leaks into shared code
and where the next device-specific fix gets bolted on (docs/analysis/2026-09-28-driver-boundary-audit.md).
This test reads the source and names every attribute taken off a unit, a driver, or a unit's declared
capabilities that the contract does not declare.

Which expressions hold a unit is tracked per function: the conventional names, `self.units[...]`,
`self.units.get(...)`, `<x>.driver`, `<container>['unit']`, and anything assigned or looped from those
(Codex review of 7a4c2bb).
"""
import ast
import dataclasses
import glob
import os

from openace.interfaces.filament_unit import FilamentUnit, UnitDriver
from openace.interfaces.types import AssistCaps, ParkCaps, SpeedCaps, UnitCapabilities

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SOURCES = (sorted(glob.glob(os.path.join(ROOT, "openace", "coordinator", "*.py")))
           + sorted(glob.glob(os.path.join(ROOT, "klipper", "extras", "openace*.py"))))
CORE_NAMES = {"unit", "driver", "probe_driver", "u"}
BINDING_NAMES = {"driver"}     # in the binding, `unit` is the runtime wrapper or the parsed config


def _declared():
    names = {"unit_id"}
    for proto in (FilamentUnit, UnitDriver):
        names |= {n for n in vars(proto) if not n.startswith("__")}
        names |= set(getattr(proto, "__annotations__", {}))
    return names


def _fields(cls):
    return {f.name for f in dataclasses.fields(cls)} | {n for n in vars(cls) if not n.startswith("_")}


DECLARED = _declared()
CAPS = {"": _fields(UnitCapabilities), "assist": _fields(AssistCaps), "speeds": _fields(SpeedCaps),
        "park": _fields(ParkCaps)}


class _Checker:
    def __init__(self, path, core):
        self.path, self.core, self.reaches = path, core, []

    def report(self, node, what):
        self.reaches.append("%s:%d %s" % (os.path.relpath(self.path, ROOT), node.lineno, what))

    # --- what holds a unit ----------------------------------------------------------------------
    def is_unit(self, node, units):
        if isinstance(node, ast.Name):
            return node.id in units
        if isinstance(node, ast.Attribute):
            return node.attr == "driver"
        if isinstance(node, ast.Subscript):
            key = node.slice.value if isinstance(node.slice, ast.Index) else node.slice   # py3.8 and later
            if isinstance(key, ast.Constant) and key.value == "unit":
                return True                                               # watch['unit']
            return self.core and self.is_units_table(node.value)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "get":
            return self.core and self.is_units_table(node.func.value)     # self.units.get(x)
        return False

    @staticmethod
    def is_units_table(node):
        return (isinstance(node, ast.Attribute) and node.attr == "units"
                and isinstance(node.value, ast.Name) and node.value.id == "self")

    def is_caps(self, node, units, caps):
        if isinstance(node, ast.Name):
            return node.id in caps
        return (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and node.func.attr == "capabilities" and self.is_unit(node.func.value, units))

    # --- per function ---------------------------------------------------------------------------
    def function(self, fn):
        units = set(CORE_NAMES if self.core else BINDING_NAMES)
        caps = set()
        body = list(ast.walk(fn))
        for _ in range(3):                         # propagate aliases to a fixed point
            for node in body:
                if isinstance(node, ast.Assign):
                    for target in node.targets:
                        if isinstance(target, ast.Name):
                            if self.is_unit(node.value, units):
                                units.add(target.id)
                            elif self.is_caps(node.value, units, caps):
                                caps.add(target.id)
                elif isinstance(node, ast.For):
                    self.loop_target(node, units)
                elif isinstance(node, ast.comprehension):
                    self.loop_target(node, units)
        for node in body:
            if isinstance(node, ast.Attribute):
                if self.is_unit(node.value, units) and node.attr not in DECLARED:
                    self.report(node, node.attr)
                elif self.is_caps(node.value, units, caps) and node.attr not in CAPS[""]:
                    self.report(node, "capabilities()." + node.attr)
                elif (isinstance(node.value, ast.Attribute) and node.value.attr in ("assist", "speeds", "park")
                      and self.is_caps(node.value.value, units, caps) and node.attr not in CAPS[node.value.attr]):
                    self.report(node, "capabilities().%s.%s" % (node.value.attr, node.attr))
            elif (isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "getattr"
                  and node.args and (self.is_unit(node.args[0], units) or self.is_caps(node.args[0], units, caps))):
                self.report(node, "getattr")

    def loop_target(self, node, units):
        source = node.iter
        values = (isinstance(source, ast.Call) and isinstance(source.func, ast.Attribute)
                  and self.core and self.is_units_table(source.func.value))
        if not values:
            return
        if source.func.attr == "values" and isinstance(node.target, ast.Name):
            units.add(node.target.id)
        elif (source.func.attr == "items" and isinstance(node.target, ast.Tuple)
              and len(node.target.elts) == 2 and isinstance(node.target.elts[1], ast.Name)):
            units.add(node.target.elts[1].id)


def _reaches(path, source=None):
    core = os.sep + "coordinator" + os.sep in path
    checker = _Checker(path, core)
    tree = ast.parse(source if source is not None else open(path).read(), path)
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            checker.function(node)
    return sorted(set(checker.reaches))


def test_core_and_binding_read_units_only_through_the_protocols():
    reaches = [r for path in SOURCES for r in _reaches(path)]
    assert not reaches, "reaches past the unit contract:\n" + "\n".join(reaches)


def test_the_guard_sees_every_way_the_core_holds_a_unit():
    """Each form below must be caught; a guard that passes everything proves nothing."""
    core = os.path.join(ROOT, "openace", "coordinator", "probe.py")
    source = '''
def f(self, unit, watch):
    unit.slot_report()
    self.units["a"].config
    self.units.get("a").identity
    watch["unit"]._guards
    candidate = unit
    candidate.telemetry_report
    for uid, other in self.units.items():
        other.stop_request_ids
    for each in self.units.values():
        each.clear_error
    getattr(unit, "x", None)
    unit.capabilities().feed_assist
    caps = unit.capabilities()
    caps.assist.required_while_loading
    caps.assist.nonsense
    caps.rollback_assist
'''
    found = [r.split(" ", 1)[1] for r in _reaches(core, source)]
    for what in ("slot_report", "config", "identity", "_guards", "telemetry_report", "stop_request_ids",
                 "clear_error", "getattr", "capabilities().feed_assist", "capabilities().assist.nonsense",
                 "capabilities().rollback_assist"):
        assert what in found, (what, found)
    assert "capabilities().assist.required_while_loading" not in found
