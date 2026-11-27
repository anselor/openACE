import ast

from .ast_helpers import ROOT, parse


WORKFLOWS = tuple(ROOT / "openace" / "coordinator" / name for name in (
    "adaptive.py", "adaptive_flow.py", "assist.py", "edge_feed.py", "measure.py",
    "qualify.py", "recovery.py", "select.py", "unload.py", "unload_only.py"))


def _violations(path, source=None):
    tree = parse(path, source)
    rows = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and node.id in {
                "OperationRecord", "OperationRecords", "Reservations"}:
            rows.append((node.lineno, node.id))
        if isinstance(node, ast.Attribute) and node.attr in {"records", "reservations"}:
            value = node.value
            if isinstance(value, ast.Attribute) and value.attr == "operation_manager":
                rows.append((node.lineno, "operation_manager." + node.attr))
    return rows


def test_workflows_do_not_reach_operation_storage_or_reservations():
    found = {path.name: _violations(path) for path in WORKFLOWS if _violations(path)}
    assert found == {}


def test_operation_storage_guard_has_negative_coverage(tmp_path):
    path = tmp_path / "workflow.py"
    source = '''
def bad(self):
    record = self.operation_manager.records.get("op")
    owner = self.operation_manager.reservations.holder("head:h0")
    return OperationRecord, OperationRecords, Reservations, record, owner
'''
    assert set(value for _line, value in _violations(path, source)) == {
        "operation_manager.records", "operation_manager.reservations",
        "OperationRecord", "OperationRecords", "Reservations"}
