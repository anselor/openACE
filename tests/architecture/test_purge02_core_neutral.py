"""PURGE-02 §G: the purge resolver, its rule and the last-through record are core, printer-neutral."""
import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parents[2]
CORE = ("openace/domain/purge_rule.py", "openace/coordinator/purge.py", "openace/model/loaded.py",
        "openace/model/expectations.py")
NAMES = re.compile(r"zr[-_ ]?ultra|wondermaker|WM\+|wmp|2\.405", re.I)


def test_no_printer_or_screen_names_or_numbers_in_the_purge_core():
    found = ["%s: %s" % (rel, m.group(0)) for rel in CORE
             for m in NAMES.finditer((ROOT / rel).read_text())]
    assert not found, found
