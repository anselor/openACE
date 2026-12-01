"""RB-28 T-L: openACE never asks a person what is in a head.

No user-facing string in the product names the removed declaration commands -- `CONFIRM=1` with a head,
`FORGET`, `EMPTY=1` -- or tells a person to run `OPENACE_RECOVER`. Docstrings and comments are not
user-facing; the command's own registration name is not a hint.
"""
import ast
import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parents[2]
FILES = sorted(list((ROOT / "openace").rglob("*.py")) + list((ROOT / "klipper" / "extras").glob("*.py")))
FORBIDDEN = re.compile(r"OPENACE_RECOVER|\bFORGET\b|EMPTY=1|HEAD=\S*\s+CONFIRM=1|CONFIRM=1\s+(?:UNIT|SLOT)=")
CONFIGS = sorted((ROOT / "config").glob("*.cfg"))
ALLOWED = {"OPENACE_RECOVER"}          # the command's registration name


def strings(path):
    tree = ast.parse(path.read_text(), str(path))
    docstrings = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            body = getattr(node, "body", [])
            if body and isinstance(body[0], ast.Expr) and isinstance(getattr(body[0], "value", None), ast.Constant) \
                    and isinstance(body[0].value.value, str):
                docstrings.add(id(body[0].value))
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docstrings:
            yield node.lineno, node.value


def test_no_user_facing_string_asks_what_is_in_a_head():
    found = []
    for path in FILES:
        for line, text in strings(path):
            if text in ALLOWED or "(?" in text:      # the registration name; internal regex patterns
                continue
            if FORBIDDEN.search(text):
                found.append("%s:%d: %r" % (path.relative_to(ROOT), line, text[:100]))
    assert not found, "\n".join(found)


def test_no_shipped_config_text_asks_what_is_in_a_head():
    """The shipped configs are read by people too: no line (comment or not) names the removed
    declarations or tells a person to run OPENACE_RECOVER."""
    found = []
    for path in CONFIGS:
        for number, line in enumerate(path.read_text().splitlines(), 1):
            if FORBIDDEN.search(line):
                found.append("%s:%d: %s" % (path.relative_to(ROOT), number, line.strip()[:100]))
    assert CONFIGS and not found, "\n".join(found)


def test_the_pattern_catches_every_removed_form():
    for text in ("run OPENACE_RECOVER", "or FORGET to discard", "HEAD=h0 EMPTY=1", "HEAD=h0 CONFIRM=1",
                 "CONFIRM=1 UNIT=ace0", "CONFIRM=1 SLOT=0"):
        assert FORBIDDEN.search(text), text
    assert not FORBIDDEN.search("OPENACE_UNIT_RETRACT UNIT= SLOT= MM= CONFIRM=1")
