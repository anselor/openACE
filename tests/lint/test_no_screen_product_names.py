"""REL-02 (lead, 2026-12-02): no shipped openACE file names a WM+ command or object.

A touchscreen extends openACE only through openACE-named hooks that the screen defines in its own
config: a resume macro marked `variable_openace_hold_resume: True`, and `_OPENACE_PRE_HOME`. So nothing
under `config/`, `klipper/extras/` or `openace/` may name one of WM+'s commands or objects.

Scope and exemption: only the shipped trees are scanned. Tests are not shipped. A test double of a
screen, or a captured screen config under `tests/fixtures/` or `tests/klipper/fixtures/`, may use the
real names, because it stands in for the screen's own files. A user's `openace.cfg` is not shipped
either: it may name a screen command (for example `hold_resume_commands: WMP_RECOVERY_RETRY_TOOL`
while a screen catches up), and nothing here or in the installer flags that.
"""
import os
import re

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SHIPPED = ("config", os.path.join("klipper", "extras"), "openace")
PATTERN = re.compile(r"WMP|wmp_|wm_material")


def _shipped_files():
    for tree in SHIPPED:
        for dirpath, dirnames, filenames in os.walk(os.path.join(ROOT, tree)):
            dirnames[:] = [d for d in dirnames if d != "__pycache__"]
            for name in filenames:
                if name.endswith((".py", ".cfg", ".json", ".md", ".txt")):
                    yield os.path.join(dirpath, name)


def test_no_shipped_file_names_a_screen_command_or_object():
    hits = []
    for path in _shipped_files():
        with open(path, errors="replace") as f:
            for number, line in enumerate(f, 1):
                if PATTERN.search(line):
                    hits.append("%s:%d: %s" % (os.path.relpath(path, ROOT), number, line.strip()))
    assert hits == [], "screen product names in shipped files:\n" + "\n".join(hits)


def test_the_scan_covers_the_shipped_trees():
    files = list(_shipped_files())
    assert any(p.endswith(os.path.join("config", "openace-zr_ultra.cfg")) for p in files)
    assert any(p.endswith(os.path.join("klipper", "extras", "openace.py")) for p in files)
    assert any(os.sep + "openace" + os.sep + "binding" + os.sep in p for p in files)
