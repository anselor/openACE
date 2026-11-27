"""Every production assist start declares its physical semantics at the call site."""
import ast
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
FILES = tuple((ROOT / "openace" / "coordinator").glob("*.py")) + (
    ROOT / "klipper" / "extras" / "openace.py",)


def _starts_without_purpose(path):
    findings = []
    tree = ast.parse(path.read_text(), filename=str(path))
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute) \
                or node.func.attr != "assist":
            continue
        on = node.args[1] if len(node.args) > 1 else next(
            (kw.value for kw in node.keywords if kw.arg == "on"), None)
        if isinstance(on, ast.Constant) and on.value is False:
            continue
        if not any(kw.arg == "purpose" for kw in node.keywords):
            findings.append(node.lineno)
    return findings


def test_every_production_assist_start_declares_purpose():
    assert not {str(path.relative_to(ROOT)): lines for path in FILES
                if (lines := _starts_without_purpose(path))}


def test_guard_detects_a_missing_purpose(tmp_path):
    source = tmp_path / "bad.py"
    source.write_text("def bad(unit):\n    unit.assist(0, True, 'op')\n")
    assert _starts_without_purpose(source) == [2]
