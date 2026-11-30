"""Owner, 2026-11-29 (GEN-04): no printer adapter may recognise another package's macros by content hash.

The ZR-Ultra target once fingerprinted the loaded RESUME/M24/WIPE_NOZZLE/... sources with sha256 and
split the printer's resume into its own stages when they matched. A target describes its printer
through its declared interface and live checks, never by recognising someone else's macro text, so
the printer target and adapter files do not import a hashing module at all."""
import ast
import pathlib

ROOT = pathlib.Path(__file__).resolve().parents[2]
HASHING = {"hashlib", "zlib", "binascii"}


def _target_files():
    extras = ROOT / "klipper" / "extras"
    return sorted(list(extras.glob("openace_printer_*.py")) + list(extras.glob("openace_adapter_*.py")))


def test_printer_targets_and_adapters_import_no_hashing_module():
    files = _target_files()
    assert files, "no printer target or adapter files found"
    found = []
    for path in files:
        tree = ast.parse(path.read_text(), str(path))
        for node in ast.walk(tree):
            names = ([a.name for a in node.names] if isinstance(node, ast.Import)
                     else [node.module or ""] if isinstance(node, ast.ImportFrom) else [])
            for name in names:
                if name.split(".")[0] in HASHING:
                    found.append("%s:%d imports %s" % (path.relative_to(ROOT), node.lineno, name))
    assert not found, "\n".join(found)
