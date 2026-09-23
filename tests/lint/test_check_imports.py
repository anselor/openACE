"""The import gate must judge imports, not prose: the real `openace/` tree mentions the forbidden names
in docstrings and comments on purpose, and a grep-based gate rejected it."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
from check_imports import main  # noqa: E402


def test_the_real_openace_package_passes():
    # The one allowance phase 3 adds, spelled exactly as `make lint` spells it: `import serial` belongs
    # to the single transport module and nowhere else under openace/.
    assert main([str(ROOT / "openace"), "--allow-in",
                 "serial=%s" % (ROOT / "openace" / "transport" / "serial_port.py")]) == 0


def test_prose_mentioning_the_forbidden_names_is_not_a_failure(tmp_path):
    f = tmp_path / "m.py"
    f.write_text('"""Klipper imports (`klippy` objects) are not allowed here; no `import serial` either."""\n'
                 "# configfile settings are read by the extra, not by this module\n"
                 "SERIAL_NOTE = 'import serial'\n")
    assert main([str(tmp_path)]) == 0


def test_a_real_forbidden_import_fails(tmp_path, capsys):
    f = tmp_path / "m.py"
    f.write_text("import serial\n")
    assert main([str(tmp_path)]) == 1
    assert "imports 'serial'" in capsys.readouterr().err


def test_submodules_and_from_imports_are_caught(tmp_path, capsys):
    (tmp_path / "a.py").write_text("import serial.tools.list_ports\n")
    (tmp_path / "b.py").write_text("from klippy import gcode\n")
    (tmp_path / "c.py").write_text("from extras.openace import thing\n")
    assert main([str(tmp_path)]) == 1
    err = capsys.readouterr().err
    assert "serial.tools.list_ports" in err and "klippy" in err and "extras.openace" in err
    assert "3 forbidden import(s)" in err


def test_relative_imports_are_never_forbidden(tmp_path):
    (tmp_path / "d.py").write_text("from ..model.topology import Topology\nfrom . import serial\n")
    assert main([str(tmp_path)]) == 0


def test_the_forbidden_list_is_configurable(tmp_path):
    (tmp_path / "e.py").write_text("import json\n")
    assert main([str(tmp_path)]) == 0
    assert main([str(tmp_path), "--forbid", "json"]) == 1


def test_serial_is_allowed_only_in_the_one_transport_module(tmp_path):
    """Phase 3's lint rule: `import serial` belongs to openace/transport/serial_port.py and nowhere else.

    Without the allowance the real tree fails, which is what proves the rule is being enforced rather
    than quietly satisfied by an allowance that matches everything.
    """
    import os
    import subprocess
    import sys

    root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

    def run(*args):
        return subprocess.run([sys.executable, os.path.join(root, "scripts", "check_imports.py"),
                               "openace"] + list(args), cwd=root, capture_output=True, text=True)

    strict = run()
    assert strict.returncode == 1 and "serial_port.py" in strict.stderr
    allowed = run("--allow-in", "serial=openace/transport/serial_port.py")
    assert allowed.returncode == 0, allowed.stderr
    elsewhere = run("--allow-in", "serial=openace/coordinator")
    assert elsewhere.returncode == 1                       # an allowance for another directory does not help


def test_the_plan_verifier_excludes_control_files_and_nothing_else():
    """R44: the exclusion list is short, explicit and checkable, not a rule to be inferred.

    A control file describes the work (the plan itself, the diagrams, the research memos, the
    acceptance checklists); everything else is the work and must be in the manifest.
    """
    import importlib.util
    import os

    root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    path = os.path.join(root, "scripts", "verify_plan_correspondence.py")
    spec = importlib.util.spec_from_file_location("verify_plan_correspondence", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    assert module.is_control_file("docs/superpowers/plans/2026-09-16-openace-phase3-drivers.md")
    assert module.is_control_file("docs/diagrams/openace-status.html")
    assert module.is_control_file("docs/research/phase3-source-selection.md")
    assert module.is_control_file("docs/testing/phase3-acceptance.md")
    # The SDD workspace (task briefs, reports, reviews, review diffs) and vendored third-party code are
    # also control: the workspace describes the work, and vendored code is pinned by commit in
    # THIRD_PARTY.md rather than embedded verbatim (task 9 re-sync).
    assert module.is_control_file(".superpowers/sdd/2026-09-16-openace-phase3-drivers/task-9-brief.md")
    assert module.is_control_file("third_party/aceresearch/emulator/main.py")
    assert module.is_control_file("THIRD_PARTY.md")
    for covered in ("openace/transport/session.py", "klipper/extras/openace.py", "Makefile",
                    "tests/klipper/fake_klippy.py", "scripts/check_imports.py",
                    "install/install.sh", "config/openace-zr_ultra.cfg", "pyproject.toml"):
        assert not module.is_control_file(covered), covered


def test_a_fixture_under_tests_can_never_be_excluded_from_the_manifest():
    """R45-R48 drafting flag: prose may be excluded, executable evidence may not.

    Research memos and acceptance checklists are prose the plan's tasks write. A fixture under `tests/`
    is part of what the suite runs, and excluding one would let the plan drift from the tree in exactly
    the place the manifest exists to pin.
    """
    import importlib.util
    import os

    root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    path = os.path.join(root, "scripts", "verify_plan_correspondence.py")
    spec = importlib.util.spec_from_file_location("verify_plan_correspondence", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    for fixture in ("tests/fixtures/v1/aceresearch_get_status.json",
                    "tests/emulator/ace2_device.py", "tests/klipper/fake_klippy.py",
                    "tests/klipper/test_review_r5.py"):
        assert not module.is_control_file(fixture), fixture
    assert not any(prefix.startswith("tests") for prefix in module.CONTROL_PREFIXES)
