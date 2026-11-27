"""Stop submission and confirmation have one owner: MotionExecutor."""
import ast
import glob
import os


ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
EXECUTOR = os.path.join(ROOT, "openace", "coordinator", "motion_executor.py")
SOURCES = sorted(glob.glob(os.path.join(ROOT, "openace", "coordinator", "*.py")))
HOST_SOURCES = sorted(glob.glob(os.path.join(ROOT, "klipper", "extras", "openace*.py")))


def _violations(path, source=None):
    tree = ast.parse(source if source is not None else open(path).read(), path)
    violations = []
    false_names = {target.id for assign in ast.walk(tree) if isinstance(assign, ast.Assign)
                   and isinstance(assign.value, ast.Constant) and assign.value.value is False
                   for target in assign.targets if isinstance(target, ast.Name)}
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
            continue
        name = node.func.attr
        if name in ("stop", "stop_status"):
            if (name == "stop" and isinstance(node.func.value, ast.Attribute)
                    and node.func.value.attr == "motion_executor"):
                continue
            if name == "stop" and isinstance(node.func.value, ast.Name) \
                    and node.func.value.id == "executor":
                continue
            violations.append((node.lineno, name))
        elif name == "assist" and len(node.args) >= 2:
            off = node.args[1]
            if ((isinstance(off, ast.Constant) and off.value is False)
                    or (isinstance(off, ast.Name) and off.id in false_names)):
                violations.append((node.lineno, "assist(False)"))
        elif name == "assist":
            on = next((kw.value for kw in node.keywords if kw.arg == "on"), None)
            if ((isinstance(on, ast.Constant) and on.value is False)
                    or (isinstance(on, ast.Name) and on.id in false_names)):
                violations.append((node.lineno, "assist(on=False)"))
        elif name == "begin_emergency_stops":
            receiver = node.func.value
            if not (isinstance(receiver, ast.Name) and receiver.id == "MotionExecutor"):
                violations.append((node.lineno, "begin_emergency_stops"))
        elif name == "wait_for":
            receiver = node.func.value
            if ((isinstance(receiver, ast.Name) and receiver.id == "scheduler")
                    or (isinstance(receiver, ast.Attribute) and receiver.attr == "scheduler")):
                violations.append((node.lineno, "scheduler.wait_for"))
    return violations


def test_only_motion_executor_submits_or_interprets_blocking_stops():
    found = []
    for path in SOURCES:
        if path in (EXECUTOR, os.path.join(ROOT, "openace", "coordinator", "scheduler.py")):
            continue
        found += [(os.path.relpath(path, ROOT), line, what)
                  for line, what in _violations(path)]
    assert not found, found
    emergency = [(os.path.relpath(path, ROOT), line, what)
                 for path in HOST_SOURCES for line, what in _violations(path)
                 if what == "begin_emergency_stops"]
    assert not emergency, emergency


def test_stop_boundary_guard_detects_every_forbidden_form():
    source = '''
def bad(unit, scheduler, predicate):
    off = False
    unit.stop(0, "x")
    unit.assist(0, False, "off")
    unit.assist(0, off, "variable")
    unit.assist(0, on=False, op_id="keyword")
    unit.stop_status(0, "x")
    unit.begin_emergency_stops([0])
    scheduler.wait_for(predicate, 1, "x")
'''
    assert {what for _line, what in _violations("bad.py", source)} == {
        "stop", "assist(False)", "assist(on=False)", "stop_status",
        "begin_emergency_stops", "scheduler.wait_for"}
