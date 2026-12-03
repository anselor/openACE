"""REL-02 review: the extra loads the `openace` package by its own location and never puts the
checkout root on sys.path, so the checkout's other top-level directories (`config`, `scripts`,
`install`, `docs`, `third_party`, `tests`) can never be imported by name as if they were code, even as
namespace packages. Run in a clean, isolated interpreter (pytest itself has the root on sys.path)."""
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

PROBE = r"""
import importlib.util, os, sys
link_dir = sys.argv[1]
spec = importlib.util.spec_from_file_location("openace_extra", os.path.join(link_dir, "openace.py"))
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
import openace
root = sys.argv[2]
on_path = [p for p in sys.path if os.path.realpath(p or ".") == root]
leaked = [n for n in ("config", "scripts", "install", "docs", "third_party", "tests")
          if importlib.util.find_spec(n) is not None]
print(os.path.realpath(openace.__file__).startswith(root + os.sep), on_path, leaked)
"""


def test_only_the_openace_package_is_importable_from_the_checkout(tmp_path):
    links = tmp_path / "extras"
    links.mkdir()
    os.symlink(os.path.join(ROOT, "klipper", "extras", "openace.py"), str(links / "openace.py"))
    out = subprocess.run([sys.executable, "-I", "-c", PROBE, str(links), os.path.realpath(ROOT)],
                         capture_output=True, text=True, cwd=str(tmp_path))
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == "True [] []"
