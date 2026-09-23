"""Load a `klipper/extras/*.py` module for testing, always from its current source.

The extra is loaded under a distinct module name (`openace_extra`) so the `openace` PACKAGE stays the
package, and the source is compiled on every call rather than through `SourceFileLoader`. Bytecode caching
keys on the source's size and mtime, and an edit that changes neither - reordering lines, which is exactly
what a bug fix in a wrapper often is - can leave a stale `__pycache__` entry that runs the OLD code while
the file on disk shows the new. A test suite that can silently exercise code the file no longer contains is
worse than no test suite, so this pays a millisecond per load to make that impossible.
"""
import importlib.util
import os

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def load_extra(name="openace"):
    path = os.path.join(ROOT, "klipper", "extras", name + ".py")
    spec = importlib.util.spec_from_file_location(name + "_extra", path)
    mod = importlib.util.module_from_spec(spec)
    with open(path) as f:
        source = f.read()
    exec(compile(source, path, "exec"), mod.__dict__)
    return mod
