"""REL-02: only `extras/openace.py` is linked into Klipper; every sibling module is found in the checkout.

Klipper imports `extras/openace.py` through the installer's symlink. The extra must resolve that link,
so a pull that adds or renames a sibling module (an adapter, a printer target) needs no new link, and
the `openace` package is found next to the checkout without a `klippy/openace` link.
"""
import importlib.util
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
EXTRAS = os.path.join(ROOT, "klipper", "extras")


def _load_through_link(tmp_path):
    vendor_extras = tmp_path / "klippy" / "extras"
    vendor_extras.mkdir(parents=True)
    link = vendor_extras / "openace.py"
    os.symlink(os.path.join(EXTRAS, "openace.py"), str(link))
    spec = importlib.util.spec_from_file_location("openace_linked_extra", str(link))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod, vendor_extras


def test_the_extra_resolves_its_own_link_to_the_checkout(tmp_path):
    mod, vendor_extras = _load_through_link(tmp_path)
    assert mod._HERE == os.path.realpath(EXTRAS)
    assert mod._ROOT == os.path.realpath(ROOT)
    assert [n for n in os.listdir(str(vendor_extras)) if n.endswith(".py")] == ["openace.py"]   # nothing else linked


def test_adapters_are_discovered_in_the_checkout_not_beside_the_link(tmp_path):
    mod, _ = _load_through_link(tmp_path)
    assert "zr_ultra" in mod._discover_adapters()


def test_a_sibling_module_loads_from_the_checkout_through_the_single_link(tmp_path):
    mod, _ = _load_through_link(tmp_path)
    runtime = mod._load_sibling("openace_runtime")
    assert os.path.realpath(runtime.__file__) == os.path.realpath(os.path.join(EXTRAS, "openace_runtime.py"))


def test_the_package_resolves_inside_the_checkout_without_a_package_link(tmp_path):
    _load_through_link(tmp_path)
    import openace
    assert os.path.realpath(openace.__file__).startswith(os.path.realpath(ROOT) + os.sep)
