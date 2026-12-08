"""RB-25C §3.0.4: the next step a person reads is worded for the context. "Press Resume" only while a
print is running or paused for its job; outside a print there is no Resume (hardware 2026-12-07: an idle
Unload failure said "then press Resume"). Every coordinator reason builds it through `retry_words`."""
import ast
import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parents[2] / "openace" / "coordinator"
RESUME = re.compile(r"\bRESUME\b|[Pp]ress Resume|then Resume")
# Texts that are only ever shown inside a print, by construction (reviewed one by one):
ALLOWED = {
    ("wording.py", "press Resume to try again"),          # the helpers themselves
    ("wording.py", "press Resume"),
    ("select.py", "Paused during a filament change. Press Resume to finish the change and continue the print."),
    ("select.py", "The filament change was stopped. Press Resume to continue the print."),
    # Assist alerts carry `"resume": True`: the screen offers its own Resume action with them.
    ("assist.py", "The ACE reconnected. Press Resume to continue."),
    ("assist.py", "The ACE is disconnected. Check its USB cable and its power, then press Resume once it is "
                  "plugged back in."),
    ("assist.py", "openACE could not confirm the rollback assist on %s:%d stopped; the unit reports %s. Press "
                  "Resume to try again."),
    ("assist.py", "%s:%d stopped helping during tip shaping (the unit reported an error). %s %sPress Resume "
                  "to try again."),
}


def _literals(path):
    tree = ast.parse(path.read_text())
    skip = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Module)):
            body = getattr(node, "body", [])
            if body and isinstance(body[0], ast.Expr) and isinstance(getattr(body[0], "value", None), ast.Constant):
                skip.add(id(body[0].value))
        if isinstance(node, ast.Call):
            func = node.func
            name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
            owner = getattr(getattr(func, "value", None), "id", "")
            if owner == "logging" or name in ("info", "warning", "debug", "exception", "error") and owner == "logging":
                for arg in ast.walk(node):
                    if isinstance(arg, ast.Constant):
                        skip.add(id(arg))
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in skip:
            yield node.lineno, node.value


def test_no_hard_coded_resume_in_reasons():
    found = []
    for path in sorted(ROOT.glob("*.py")):
        for line, text in _literals(path):
            if RESUME.search(text) and (path.name, text) not in ALLOWED:
                found.append("%s:%d: %r" % (path.name, line, text))
    assert not found, "build the next step with retry_words():\n" + "\n".join(found)
