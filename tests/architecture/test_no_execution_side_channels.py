"""Execution results are local values; production may not recreate coordinator side channels."""
import ast
import glob
import os

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
FORBIDDEN = {"last_motion_reason", "last_action_reason", "last_action_data"}
FORBIDDEN_WAIT_WRAPPERS = {"_heater_ready", "_printer_event"}


def test_production_has_no_execution_result_side_channels():
    found = []
    paths = glob.glob(os.path.join(ROOT, "openace", "**", "*.py"), recursive=True)
    paths += glob.glob(os.path.join(ROOT, "klipper", "extras", "openace*.py"))
    for path in paths:
        tree = ast.parse(open(path).read(), path)
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and node.attr in FORBIDDEN:
                found.append((os.path.relpath(path, ROOT), node.lineno, node.attr))
            elif isinstance(node, ast.Name) and node.id in FORBIDDEN:
                found.append((os.path.relpath(path, ROOT), node.lineno, node.id))
    assert not found, found


def test_heater_and_target_event_waits_have_no_coordinator_wrapper():
    found = []
    paths = glob.glob(os.path.join(ROOT, "openace", "coordinator", "*.py"))
    for path in paths:
        tree = ast.parse(open(path).read(), path)
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) \
                    and node.name in FORBIDDEN_WAIT_WRAPPERS:
                found.append((os.path.relpath(path, ROOT), node.lineno, node.name))
            if isinstance(node, ast.Attribute) and node.attr in FORBIDDEN_WAIT_WRAPPERS:
                found.append((os.path.relpath(path, ROOT), node.lineno, node.attr))
    assert not found, found


def test_guard_detects_attribute_and_name_forms():
    tree = ast.parse("self.last_motion_reason = last_action_data\nself.last_action_reason = None\n")
    found = {node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)}
    found |= {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}
    assert FORBIDDEN <= found


def test_sensor_feed_helpers_do_not_accept_a_coordinator():
    from openace.coordinator.edge_feed import edge_feed, capture_feed
    import inspect
    assert tuple(inspect.signature(edge_feed).parameters)[:6] == (
        "executor", "operation", "destination", "unit", "plan", "ports")
    assert tuple(inspect.signature(capture_feed).parameters)[:7] == (
        "executor", "operation", "unit", "d", "sub", "plan", "ports")
