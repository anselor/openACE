"""Installer tests.

The two printers are shaped differently and both are exercised:

  * the ZR-Ultra profile has a klippy-env, so its fixture builds a REAL virtualenv and points
    `KLIPPER_PYTHON` at it;
  * the U1 profile has no venv at all - Moonraker reports `python_path /usr/bin/python3` - so its fixture
    provides a plain interpreter at that path inside the fixture root.

The installer accepts Klipper on Python 3.8-3.11, so these tests only run under an interpreter it accepts;
the Makefile gate runs them under 3.8, 3.9 and 3.11 (the ZR-Ultra runs 3.9.2; Moonraker reports 3.11.8 on
the U1, with Klipper's own interpreter version pending SSH).
"""
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SUPPORTED = (3, 8) <= sys.version_info[:2] <= (3, 11)

pytestmark = pytest.mark.skipif(
    not SUPPORTED,
    reason="install.sh accepts klippy-env Python 3.8-3.11; this interpreter is %d.%d, so the fixture venv "
           "would be refused. Run `make test` (3.8 and 3.9) for installer coverage."
           % sys.version_info[:2])


def fixture_root(tmp_path, name="root"):
    """A fake ZR-Ultra root: a REAL venv for klippy-env, which is what KLIPPER_PYTHON points at."""
    root = tmp_path / name
    (root / "home/t13dp/klipper/klippy/extras").mkdir(parents=True)
    (root / "home/t13dp/klipper/klippy/extras/save_variables.py").write_text("# stub\n")
    (root / "home/t13dp/klipper/klippy/klippy.py").write_text("# stub\n")
    subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(root / "home/t13dp/klippy-env")], check=True)
    cfg = root / "home/t13dp/printer_data/config"
    cfg.mkdir(parents=True)
    (cfg / "printer.cfg").write_text("[include macros.cfg]\n[virtual_sdcard]\npath: /tmp\n")
    (cfg / "macros.cfg").write_text("[gcode_macro HELLO]\ngcode:\n  M117 hi\n")
    return root


def u1_fixture_root(tmp_path, name="u1root"):
    """A fake U1 root: no venv anywhere, a plain interpreter at the path Moonraker reported."""
    root = tmp_path / name
    (root / "home/lava/klipper/klippy/extras").mkdir(parents=True)
    (root / "home/lava/klipper/klippy/extras/save_variables.py").write_text("# stub\n")
    (root / "home/lava/klipper/klippy/klippy.py").write_text("# stub\n")
    (root / "usr/bin").mkdir(parents=True)
    os.symlink(sys.executable, str(root / "usr/bin/python3"))
    cfg = root / "home/lava/printer_data/config"
    cfg.mkdir(parents=True)
    (cfg / "printer.cfg").write_text("[include fluidd.cfg]\n[virtual_sdcard]\npath: /home/lava/printer_data/gcodes\npower_loss_check: True\n")
    (cfg / "fluidd.cfg").write_text("[gcode_macro T4]\ngcode:\n  SWITCH_OF_EXTENDED_EXTRUDER INDEX=4\n")
    return root


def run(args, root, script="install.sh", printer="zr_ultra"):
    cmd = ["bash", str(ROOT / "install" / script), "--printer", printer, "--root", str(root)]
    if script == "install.sh":
        cmd += ["--source", str(ROOT)]
    return subprocess.run(cmd + args, capture_output=True, text=True)


def cfgdir(root):
    return root / "home/t13dp/printer_data/config"


def package_link(root):
    """Where an older install linked the package. REL-02: no longer created."""
    return root / "home/t13dp/klipper/klippy/openace"


def extras(root):
    return root / "home/t13dp/klipper/klippy/extras"


def target_link(root):
    return cfgdir(root) / "openace-target.cfg"


INCLUDE_BLOCK = "[include openace-target.cfg]\n[include openace.cfg]\n"


def test_dry_run_changes_nothing(tmp_path):
    root = fixture_root(tmp_path)
    r = run(["--dry-run"], root)
    assert r.returncode == 0, r.stderr
    assert not (root / "home/t13dp/klipper/klippy/extras/openace.py").exists()
    assert "[include openace.cfg]" not in (cfgdir(root) / "printer.cfg").read_text()
    assert not (cfgdir(root) / "openace-install.manifest").exists()
    assert not package_link(root).exists() and not target_link(root).exists()
    assert "(dry-run) link %s" % target_link(root) in r.stdout
    assert "nothing was written" in r.stdout


def test_install_is_additive_and_idempotent(tmp_path):
    root = fixture_root(tmp_path)
    r = run([], root)
    assert r.returncode == 0, r.stderr + r.stdout
    text = (cfgdir(root) / "printer.cfg").read_text()
    assert text.count("[include openace.cfg]") == 1 and text.count("[save_variables]") == 1
    assert "[include macros.cfg]" in text
    assert (cfgdir(root) / "openace.cfg").exists() and list(cfgdir(root).glob("printer.cfg.openace-backup-*"))
    manifest = (cfgdir(root) / "openace-install.manifest").read_text()
    for kind in ("symlink", "target", "backup", "append", "template"):
        assert kind in manifest
    assert "package" not in manifest
    assert all(len(line.split("\t")) == 4 for line in manifest.strip().splitlines())
    before = {p.name: p.read_bytes() for p in cfgdir(root).iterdir() if p.is_file() and not p.is_symlink()}
    r2 = run([], root)
    assert r2.returncode == 0, r2.stderr
    assert "nothing to do" in r2.stdout
    after = {p.name: p.read_bytes() for p in cfgdir(root).iterdir() if p.is_file() and not p.is_symlink()}
    assert after == before                                      # files and manifest byte-identical
    assert len(list(cfgdir(root).glob("printer.cfg.openace-backup-*"))) == 1


def test_a_fresh_install_has_the_two_file_layout_and_one_extras_link(tmp_path):
    """REL-02: openACE's shipped file is LINKED (a pull updates it); the user's openace.cfg starts with
    no settings; printer.cfg includes the target first, then the user's file; only openace.py is linked
    into Klipper and there is no package link."""
    root = fixture_root(tmp_path)
    r = run([], root)
    assert r.returncode == 0, r.stderr + r.stdout
    assert target_link(root).is_symlink()
    assert os.readlink(str(target_link(root))) == str(ROOT / "config" / "openace-zr_ultra.cfg")
    linked = sorted(p.name for p in extras(root).iterdir() if p.name.startswith("openace"))
    assert linked == ["openace.py"]
    assert os.readlink(str(extras(root) / "openace.py")) == str(ROOT / "klipper" / "extras" / "openace.py")
    assert not package_link(root).exists()
    user = (cfgdir(root) / "openace.cfg").read_text()
    assert user == (ROOT / "config" / "openace-user.cfg").read_text()
    assert not [l for l in user.splitlines() if l.strip() and not l.lstrip().startswith("#")]   # no settings
    text = (cfgdir(root) / "printer.cfg").read_text()
    block = text[text.index("# >>> openACE include >>>"):text.index("# <<< openACE include <<<")]
    assert block.split("\n", 1)[1] == INCLUDE_BLOCK
    assert "verified:" in r.stdout


def test_no_shipped_target_file_restates_a_core_default():
    """REL-02: covers every linked target file, the unsupported U1 one included. A value a target
    really changes (the U1 declines automatic T<n> takeover) may stay; a copy of a core default may not,
    because a copy would freeze it."""
    import dataclasses
    sys.path.insert(0, str(ROOT / "install"))
    import openace_install_helper as helper
    from openace.binding.config_model import OpenACEConfig
    defaults = {f.name: f.default for f in dataclasses.fields(OpenACEConfig)
                if f.default is not dataclasses.MISSING}
    targets = sorted(p for p in (ROOT / "config").glob("openace-*.cfg") if p.name != "openace-user.cfg")
    assert {p.name for p in targets} >= {"openace-zr_ultra.cfg", "openace-u1.cfg"}
    for path in targets:
        sections = {n: o for n, _l, o in helper.parse_cfg(str(path))}
        for key, (value, line) in sections["openace"].items():
            if key not in defaults:
                continue
            default = defaults[key]
            try:
                same = float(value) == float(default) if isinstance(default, (int, float)) else value == str(default)
            except ValueError:
                same = False
            assert not same, "%s:%d restates the core default of %s" % (path.name, line, key)


def test_the_shipped_file_sets_no_openace_option_but_the_adapter():
    """REL-02: core defaults are never restated in the shipped file (a copy would freeze them)."""
    sys.path.insert(0, str(ROOT / "install"))
    import openace_install_helper as helper
    sections = {name: options for name, _l, options in helper.parse_cfg(str(ROOT / "config" / "openace-zr_ultra.cfg"))}
    assert set(sections["openace"]) == {"printer_adapter"}
    assert "DO NOT EDIT" in (ROOT / "config" / "openace-zr_ultra.cfg").read_text().splitlines()[0]


def test_uninstall_reverses_the_manifest_and_keeps_later_edits(tmp_path):
    root = fixture_root(tmp_path)
    assert run([], root).returncode == 0
    pcfg = cfgdir(root) / "printer.cfg"
    pcfg.write_text(pcfg.read_text() + "\n[gcode_macro ADDED_LATER]\ngcode:\n  M117 later\n")
    (cfgdir(root) / "openace.cfg").write_text("# user edited\n")
    r = run([], root, script="uninstall.sh")
    assert r.returncode == 0, r.stderr
    assert not (root / "home/t13dp/klipper/klippy/extras/openace.py").exists()
    assert not package_link(root).exists() and not target_link(root).exists()
    assert (ROOT / "config" / "openace-zr_ultra.cfg").exists()          # the link went, never the source
    text = pcfg.read_text()
    assert "[include openace.cfg]" not in text and "[save_variables]" not in text
    assert "[include openace-target.cfg]" not in text
    assert "[include macros.cfg]" in text and "ADDED_LATER" in text     # the later edit survived
    assert (cfgdir(root) / "openace.cfg").read_text() == "# user edited\n"
    assert not (cfgdir(root) / "openace-install.manifest").exists()


def test_uninstall_keeps_anything_edited_since_install(tmp_path):
    root = fixture_root(tmp_path)
    assert run([], root).returncode == 0
    pcfg = cfgdir(root) / "printer.cfg"
    pcfg.write_text(pcfg.read_text().replace("[include openace.cfg]", "[include openace.cfg]\n# my note"))
    extras = root / "home/t13dp/klipper/klippy/extras"
    os.unlink(str(extras / "openace.py"))
    os.symlink("/dev/null", str(extras / "openace.py"))
    r = run([], root, script="uninstall.sh")
    assert r.returncode == 0, r.stderr
    assert "my note" in pcfg.read_text() and "[include openace.cfg]" in pcfg.read_text()
    assert os.readlink(str(extras / "openace.py")) == "/dev/null"
    assert "kept" in r.stderr


def test_rollback_after_a_later_step_fails(tmp_path):
    root = fixture_root(tmp_path)
    before = (cfgdir(root) / "printer.cfg").read_text()
    r = run(["--fail-after", "include"], root)
    assert r.returncode != 0 and "rolling back" in r.stderr
    assert (cfgdir(root) / "printer.cfg").read_text() == before
    assert not (root / "home/t13dp/klipper/klippy/extras/openace.py").exists()
    assert not package_link(root).exists()
    assert not list(cfgdir(root).glob("printer.cfg.openace-backup-*"))
    # No manifest existed before this run, so rollback removes it rather than leaving a zero-byte
    # manifest behind (a zero-byte manifest reads to uninstall.sh as "install exists, nothing to undo").
    assert not (cfgdir(root) / "openace-install.manifest").exists()
    assert run([], root).returncode == 0                 # a clean install still works afterwards


def test_a_failure_inside_a_shell_function_still_rolls_back(tmp_path):
    """A failure raised by the helper INSIDE a shell function (e.g. append_block's `helper append-block`
    call, which install.sh reaches while appending the [include openace.cfg] block) must still reach the
    ERR-trap rollback, not just exit 1 and leave the symlinks and any already-appended blocks behind. This
    requires `set -Eeuo pipefail` (errtrace) so the ERR trap is inherited by functions and command
    substitutions; without -E, bash does not fire the ERR trap for a failure that originates inside a
    called function's command substitution. OPENACE_INSTALL_TEST_FAIL=append-include is a test-only hook
    in openace_install_helper.py that makes exactly that helper invocation fail."""
    root = fixture_root(tmp_path)
    before = (cfgdir(root) / "printer.cfg").read_text()
    env = dict(os.environ)
    env["OPENACE_INSTALL_TEST_FAIL"] = "append-include"
    r = subprocess.run(["bash", str(ROOT / "install" / "install.sh"), "--printer", "zr_ultra",
                         "--root", str(root), "--source", str(ROOT)],
                        capture_output=True, text=True, env=env)
    assert r.returncode != 0
    assert "rolling back" in r.stderr, r.stderr + r.stdout
    assert (cfgdir(root) / "printer.cfg").read_text() == before
    assert "[include openace.cfg]" not in (cfgdir(root) / "printer.cfg").read_text()
    assert "[save_variables]" not in (cfgdir(root) / "printer.cfg").read_text()
    assert not package_link(root).exists()
    assert not (root / "home/t13dp/klipper/klippy/extras/openace.py").exists()
    assert not (cfgdir(root) / "openace-install.manifest").exists()
    assert not list(cfgdir(root).glob("printer.cfg.openace-backup-*"))
    assert not list(cfgdir(root).glob("openace-save-variables-backup-*"))
    # a single rollback only: rolling back must not be reported twice (guard against a double rollback)
    assert r.stderr.count("rolling back this run") == 1
    assert run([], root).returncode == 0                 # a clean install still works afterwards


def test_a_failed_import_verification_rolls_back(tmp_path):
    """The post-journal import check must go through the same rollback path as every earlier checkpoint:
    a verification failure must not leave the symlinks or the appended printer.cfg blocks in place."""
    root = fixture_root(tmp_path)
    before = (cfgdir(root) / "printer.cfg").read_text()
    broken_source = source_copy(tmp_path, "broken_source")
    # Broken for Klipper's import only: the installer's own preflight (which reads the key lists from
    # the package) still works, so the failure comes from the post-journal check, as this test wants.
    (broken_source / "openace" / "__init__.py").write_text(
        "import sys\nif not sys.argv[0].endswith('openace_install_helper.py'):\n"
        "    raise ImportError('broken on purpose')\n")
    r = subprocess.run(["bash", str(ROOT / "install" / "install.sh"), "--printer", "zr_ultra",
                         "--root", str(root), "--source", str(broken_source)],
                        capture_output=True, text=True)
    assert r.returncode != 0 and "not importable" in (r.stderr + r.stdout)
    assert "rolling back" in r.stderr
    assert (cfgdir(root) / "printer.cfg").read_text() == before
    assert "[include openace.cfg]" not in (cfgdir(root) / "printer.cfg").read_text()
    assert not package_link(root).exists()
    assert not (root / "home/t13dp/klipper/klippy/extras/openace.py").exists()
    assert not (cfgdir(root) / "openace.cfg").exists()
    assert not (cfgdir(root) / "openace-install.manifest").exists()
    assert not list(cfgdir(root).glob("printer.cfg.openace-backup-*"))
    assert run([], root).returncode == 0                  # a clean install still works afterwards


def test_preconditions_fail_cleanly(tmp_path):
    root = fixture_root(tmp_path)
    os.unlink(str(root / "home/t13dp/klipper/klippy/extras/save_variables.py"))
    r = run([], root)
    assert r.returncode != 0 and "save_variables" in (r.stderr + r.stdout)
    assert not (root / "home/t13dp/klipper/klippy/extras/openace.py").exists()


def test_a_foreign_extras_file_is_refused_before_anything_is_written(tmp_path):
    root = fixture_root(tmp_path)
    extras = root / "home/t13dp/klipper/klippy/extras"
    (extras / "openace.py").write_text("# somebody else's copy\n")
    r = run([], root)
    assert r.returncode != 0 and "not a symlink" in (r.stderr + r.stdout)
    assert (extras / "openace.py").read_text() == "# somebody else's copy\n"
    assert not package_link(root).exists()
    (extras / "openace.py").unlink()
    os.symlink("/dev/null", str(extras / "openace.py"))
    r = run([], root)
    assert r.returncode != 0 and "not to this checkout" in (r.stderr + r.stdout)


def test_links_from_an_older_install_are_reported_and_left_alone(tmp_path):
    """REL-02: the package link and per-file extras links are no longer made. One left by an older
    install is harmless; the installer names it (the one-time hand conversion removes it)."""
    root = fixture_root(tmp_path)
    os.symlink(str(ROOT / "openace"), str(package_link(root)))
    os.symlink(str(ROOT / "klipper/extras/openace_runtime.py"), str(extras(root) / "openace_runtime.py"))
    r = run([], root)
    assert r.returncode == 0, r.stderr + r.stdout
    assert "older openACE install" in r.stdout and str(package_link(root)) in r.stdout
    assert package_link(root).is_symlink() and (extras(root) / "openace_runtime.py").is_symlink()


def test_the_package_is_importable_by_the_klipper_interpreter(tmp_path):
    """`import openace` must resolve the way extras/openace.py does it - through its own link, loading
    the package by location - with no site-packages and no package link, because the U1 has no venv."""
    root = fixture_root(tmp_path)
    r = run([], root)
    assert r.returncode == 0, r.stderr + r.stdout
    assert "verified:" in r.stdout and "imports openace from" in r.stdout
    env = dict(os.environ)
    env.pop("PYTHONPATH", None)
    proof = subprocess.run([str(root / "home/t13dp/klippy-env/bin/python"), "-c",
                            # extras/openace.py's own way (the bare venv has no pyserial to run all of it)
                            "import importlib.util, os, sys; link = sys.argv[1]; "
                            "pkg = os.path.join(os.path.realpath(os.path.join(os.path.dirname(os.path.realpath(link)), '..', '..')), 'openace'); "
                            "spec = importlib.util.spec_from_file_location('openace', os.path.join(pkg, '__init__.py'), submodule_search_locations=[pkg]); "
                            "mod = importlib.util.module_from_spec(spec); sys.modules['openace'] = mod; spec.loader.exec_module(mod); "
                            "import openace.binding.config_model; print(os.path.realpath(openace.__file__))",
                            str(extras(root) / "openace.py")],
                           cwd=str(tmp_path), capture_output=True, text=True, env=env)
    assert proof.returncode == 0, proof.stderr
    assert proof.stdout.strip() == str((ROOT / "openace" / "__init__.py").resolve())


def test_the_u1_profile_installs_without_a_venv(tmp_path):
    """Moonraker reports python_path /usr/bin/python3 on the U1: no klippy-env exists to write into."""
    root = u1_fixture_root(tmp_path)
    r = run([], root, printer="u1")
    assert r.returncode == 0, r.stderr + r.stdout
    assert "not verified on hardware" in (r.stdout + r.stderr)      # the profile says so out loud
    link = root / "home/lava/klipper/klippy/extras/openace.py"
    assert link.is_symlink() and os.readlink(str(link)) == str(ROOT / "klipper/extras/openace.py")
    assert not (root / "home/lava/klipper/klippy/openace").exists()
    cfg = root / "home/lava/printer_data/config"
    text = (cfg / "printer.cfg").read_text()
    assert text.count("[save_variables]") == 1                       # the U1 has none: openACE adds it
    assert "[include openace.cfg]" in text and "[include fluidd.cfg]" in text
    # D3 (2026-09-23): the shipped file leads with UNSUPPORTED, which is stronger than unverified --
    # openACE refuses this target at startup, and the file says so before anything else.
    shipped = (cfg / "openace-target.cfg").read_text()
    assert shipped.startswith("# UNSUPPORTED") and "UNVERIFIED on hardware" in shipped
    assert "printer_adapter: u1" in shipped
    r2 = subprocess.run(["bash", str(ROOT / "install/uninstall.sh"), "--printer", "u1", "--root", str(root)],
                        capture_output=True, text=True)
    assert r2.returncode == 0, r2.stderr
    assert not link.exists() and not (cfg / "openace-target.cfg").exists()
    assert "[save_variables]" not in (cfg / "printer.cfg").read_text()


def test_an_unwritable_variables_directory_is_refused(tmp_path):
    root = zr_like_root(tmp_path)
    cfg = cfgdir(root)
    (cfg / "macros.cfg").write_text("[save_variables]\nfilename: /nonexistent/dir/saved_variables.cfg\n")
    r = run([], root)
    assert r.returncode != 0 and "is not writable" in (r.stderr + r.stdout)
    assert not package_link(root).exists()


def test_sections_in_included_files_are_found(tmp_path):
    """A [save_variables] living in an included file must not be duplicated in printer.cfg."""
    root = fixture_root(tmp_path)
    (cfgdir(root) / "macros.cfg").write_text(
        "[save_variables]\nfilename: /home/t13dp/printer_data/config/vendor_vars.cfg\n")
    assert run([], root).returncode == 0
    assert "[save_variables]" not in (cfgdir(root) / "printer.cfg").read_text()
    manifest = (cfgdir(root) / "openace-install.manifest").read_text()
    assert "save_variables" not in manifest


def test_an_existing_openace_section_elsewhere_aborts(tmp_path):
    root = fixture_root(tmp_path)
    (cfgdir(root) / "macros.cfg").write_text("[openace]\nprinter_adapter: zr_ultra\n")
    r = run([], root)
    assert r.returncode != 0 and "[openace] section already exists" in (r.stderr + r.stdout)
    assert not (cfgdir(root) / "openace-install.manifest").exists()


def test_paths_with_spaces_and_quotes_are_handled(tmp_path):
    """No path is interpolated into a command string, so shell metacharacters cannot become syntax."""
    root = fixture_root(tmp_path, name="a root's dir")
    r = run([], root)
    assert r.returncode == 0, r.stderr + r.stdout
    assert (root / "home/t13dp/klipper/klippy/extras/openace.py").is_symlink()
    assert "[include openace.cfg]" in (cfgdir(root) / "printer.cfg").read_text()
    assert run([], root, script="uninstall.sh").returncode == 0


def zr_like_root(tmp_path, name="root"):
    """A fixture shaped like the real ZR-Ultra: [save_variables] already configured, its file already
    holding vendor state (docs/research/target-environments.md, re-probed 2026-09-16)."""
    root = fixture_root(tmp_path, name)
    cfg = cfgdir(root)
    (cfg / "printer.cfg").write_text("[include macros.cfg]\n[virtual_sdcard]\npath: /tmp\n")
    (cfg / "macros.cfg").write_text("[save_variables]\nfilename: %s/saved_variables.cfg\n"
                                    % str(cfg).replace(str(root), ""))
    (cfg / "saved_variables.cfg").write_text("[Variables]\nbox_modify_t0 = 0\ncurrent_extruder = 'extruder'\n")
    return root


def test_the_shared_variables_file_is_copied_before_anything_is_written(tmp_path):
    root = zr_like_root(tmp_path)
    original = (cfgdir(root) / "saved_variables.cfg").read_text()
    r = run([], root)
    assert r.returncode == 0, r.stderr + r.stdout
    copies = sorted(cfgdir(root).glob("openace-save-variables-backup-*"))
    assert len(copies) == 1 and copies[0].read_text() == original
    line = [l for l in (cfgdir(root) / "openace-install.manifest").read_text().splitlines()
            if l.startswith("savevars\t")]
    assert len(line) == 1
    kind, path, sha, extra = line[0].split("\t")
    assert path.endswith("/saved_variables.cfg") and extra == str(copies[0])
    import hashlib
    assert sha == hashlib.sha256(copies[0].read_bytes()).hexdigest()
    assert "[save_variables]" not in (cfgdir(root) / "printer.cfg").read_text()   # the existing one is reused
    assert len(sorted(cfgdir(root).glob("openace-save-variables-backup-*"))) == 1
    assert run([], root).returncode == 0                       # idempotent: still one copy
    assert len(sorted(cfgdir(root).glob("openace-save-variables-backup-*"))) == 1


def test_the_variables_copy_is_taken_before_a_later_step_can_fail(tmp_path):
    root = zr_like_root(tmp_path)
    r = run(["--fail-after", "include"], root)
    assert r.returncode != 0 and "rolling back" in r.stderr
    # The rollback removes this run's copy too; what matters is that the file itself is untouched.
    assert (cfgdir(root) / "saved_variables.cfg").read_text().startswith("[Variables]")
    assert sorted(cfgdir(root).glob("openace-save-variables-backup-*")) == []


def test_uninstall_keeps_the_variables_copy(tmp_path):
    root = zr_like_root(tmp_path)
    assert run([], root).returncode == 0
    r = run([], root, script="uninstall.sh")
    assert r.returncode == 0, r.stderr
    assert len(sorted(cfgdir(root).glob("openace-save-variables-backup-*"))) == 1
    assert "left the pre-install copy" in r.stdout
    assert (cfgdir(root) / "saved_variables.cfg").exists()


def test_the_include_block_is_inserted_above_klippers_save_config_block(tmp_path):
    """Klipper keeps its autosave state in a `#*# <--- SAVE_CONFIG --->` block that must stay LAST in
    printer.cfg: klippy/configfile.py discards the whole autosave state ("modifications after header") if
    any non-`#*#` line follows it. Found on the ZR-Ultra on 2026-09-17, where the first install appended
    the include block below that header. The round trip must be byte-exact whatever whitespace precedes
    the header (partner review of 5fd757c)."""
    header = "#*# <---------------------- SAVE_CONFIG ---------------------->"
    for newlines in (1, 2, 3, 4):
        root = fixture_root(tmp_path, name="root%d" % newlines)
        pcfg = cfgdir(root) / "printer.cfg"
        original = pcfg.read_text().rstrip("\n") + "\n" * newlines + header + "\n#*# [bed_mesh default]\n#*# version = 1\n"
        pcfg.write_text(original)
        assert run([], root).returncode == 0
        text = pcfg.read_text()
        assert text.index("# >>> openACE include >>>") < text.index(header)
        after_header = text[text.index(header) + len(header):]
        assert all(line.startswith("#*#") for line in after_header.splitlines() if line.strip())
        assert run([], root, script="uninstall.sh").returncode == 0
        assert pcfg.read_bytes() == original.encode(), "round trip not byte-exact with %d preceding newlines" % newlines


# =========================================================================== REL-02: config upgrade
def source_copy(tmp_path, name="source"):
    """A copy of the parts of the checkout the installer reads, to change without touching the repo.
    It is not a git work tree, so the shipped-file edit check does not apply to it."""
    src = tmp_path / name
    for part in ("openace", "config", os.path.join("klipper", "extras")):
        shutil.copytree(str(ROOT / part), str(src / part),
                        ignore=shutil.ignore_patterns("__pycache__"))
    return src


def run_from(source, args, root):
    return subprocess.run(["bash", str(ROOT / "install" / "install.sh"), "--printer", "zr_ultra",
                           "--root", str(root), "--source", str(source)] + args,
                          capture_output=True, text=True)


def klipper_read(pcfg):
    """Klipper's own config read, for the result that matters: includes applied in order, later
    sections overriding single options (configfile.py:244-273, strict=False)."""
    import configparser
    import glob
    cp = configparser.RawConfigParser(strict=False, inline_comment_prefixes=(";", "#"))

    def parse(path, visited):
        buffer = []
        for line in open(path).read().split("\n"):
            pos = line.find("#")
            if pos >= 0:
                line = line[:pos]
            m = configparser.RawConfigParser.SECTCRE.match(line)
            header = m and m.group("header")
            if header and header.startswith("include "):
                cp.read_string("\n".join(buffer), source=path)
                buffer = []
                for inc in sorted(glob.glob(os.path.join(os.path.dirname(path), header[8:].strip()))):
                    parse(inc, visited)
            else:
                buffer.append(line)
        cp.read_string("\n".join(buffer), source=path)
    parse(str(pcfg), set())
    return cp


def test_an_upgrade_needs_no_install_run_and_the_new_value_is_live(tmp_path):
    """A pull that changes the shipped file and adds a module: re-running the installer writes nothing,
    and Klipper's read of the config shows the new value."""
    root = fixture_root(tmp_path)
    source = source_copy(tmp_path)
    assert run_from(source, [], root).returncode == 0
    shipped = source / "config" / "openace-zr_ultra.cfg"
    shipped.write_text(shipped.read_text().replace("variable_load_mm: 100", "variable_load_mm: 110"))
    (source / "klipper" / "extras" / "openace_new_module.py").write_text("VALUE = 1\n")
    manifest = (cfgdir(root) / "openace-install.manifest").read_text()
    r = run_from(source, [], root)
    assert r.returncode == 0, r.stderr + r.stdout
    assert "nothing to do" in r.stdout
    assert (cfgdir(root) / "openace-install.manifest").read_text() == manifest
    assert klipper_read(cfgdir(root) / "printer.cfg").get("gcode_macro _OPENACE_ZRU_PURGE", "variable_load_mm") == "110"
    assert not (extras(root) / "openace_new_module.py").exists()     # found through the one link instead


def test_overrides_survive_and_are_listed(tmp_path):
    root = fixture_root(tmp_path)
    assert run([], root).returncode == 0
    user = cfgdir(root) / "openace.cfg"
    user.write_text(user.read_text() + "\n[gcode_macro _OPENACE_ZRU_PURGE]\nvariable_load_mm: 95\n"
                    "\n[openace_head h0]\ncapture_mm: 42\n")
    edited = user.read_bytes()
    r = run(["--dry-run"], root)
    assert r.returncode == 0, r.stderr + r.stdout
    assert "it overrides 2 shipped setting(s)" in r.stdout
    assert "purge macro: load_mm = 95 (shipped 100)" in r.stdout
    assert "Head 1: capture_mm = 42 (shipped: not set)" in r.stdout
    r = run([], root)
    assert r.returncode == 0 and user.read_bytes() == edited
    read = klipper_read(cfgdir(root) / "printer.cfg")
    assert read.get("gcode_macro _OPENACE_ZRU_PURGE", "variable_load_mm") == "95"
    assert read.get("openace_head h0", "capture_mm") == "42"
    assert "G1 E{load_mm} F400" in read.get("gcode_macro _OPENACE_ZRU_PURGE", "gcode")   # shipped body stays


SHADOW = "\n[gcode_macro _OPENACE_ZRU_PARK]\nvariable_park_x: -13\ngcode:\n    G0 X1\n"


@pytest.mark.parametrize("where", ["openace.cfg", "macros.cfg"])
def test_a_copied_shipped_macro_is_refused_in_any_active_include(tmp_path, where):
    root = fixture_root(tmp_path)
    assert run([], root).returncode == 0
    target = cfgdir(root) / where
    target.write_text(target.read_text() + SHADOW)
    before = {p.name: p.read_bytes() for p in cfgdir(root).iterdir() if p.is_file() and not p.is_symlink()}
    for args in (["--dry-run"], []):
        r = run(args, root)
        assert r.returncode != 0
        assert "[gcode_macro _OPENACE_ZRU_PARK] redefines gcode:, so the shipped park would never run" in r.stderr
        assert "%s line" % where in r.stderr
    after = {p.name: p.read_bytes() for p in cfgdir(root).iterdir() if p.is_file() and not p.is_symlink()}
    assert after == before


def test_a_setting_the_shipped_macro_no_longer_has_is_refused(tmp_path):
    root = fixture_root(tmp_path)
    assert run([], root).returncode == 0
    user = cfgdir(root) / "openace.cfg"
    user.write_text(user.read_text() + "\n[gcode_macro _OPENACE_ZRU_PURGE]\nvariable_purge_speed: 5\n")
    r = run([], root)
    assert r.returncode != 0
    assert "openace.cfg line" in r.stderr and "the purge macro has no setting purge_speed any more" in r.stderr


def test_an_unknown_key_is_a_warning_and_the_install_completes(tmp_path):
    root = fixture_root(tmp_path)
    user = cfgdir(root) / "openace.cfg"
    user.write_text("[openace]\nfoo_gone: 1\nhold_resume_commands: WMP_RECOVERY_RETRY_TOOL\n"
                    "\n[openace_head h0]\nhead_gone: 2\n")
    r = run([], root)
    assert r.returncode == 0, r.stderr + r.stdout
    assert "openace.cfg line 2: warning: openACE setting foo_gone is not used by this version" in r.stdout
    assert "Head 1 setting head_gone is not used by this version" in r.stdout
    # A user may name a screen command in their own file (the lint covers shipped files only).
    assert "hold_resume_commands is not used" not in r.stdout
    assert "openACE: hold_resume_commands = WMP_RECOVERY_RETRY_TOOL (shipped: not set)" in r.stdout


def test_an_empty_openace_section_is_warned_about(tmp_path):
    root = fixture_root(tmp_path)
    (cfgdir(root) / "openace.cfg").write_text("[openace_head h9]\n")
    r = run([], root)
    assert "an empty [openace_head h9] section stops Klipper from starting" in r.stdout


def test_a_foreign_file_at_the_target_path_is_refused(tmp_path):
    root = fixture_root(tmp_path)
    target_link(root).write_text("# someone's copy\n")
    r = run([], root)
    assert r.returncode != 0 and "is not a symlink" in r.stderr
    assert target_link(root).read_text() == "# someone's copy\n"
    assert not (cfgdir(root) / "openace-install.manifest").exists()
    target_link(root).unlink()
    os.symlink("/dev/null", str(target_link(root)))
    r = run([], root)
    assert r.returncode != 0 and "not to this checkout" in r.stderr


def test_an_old_one_line_include_block_is_refused_with_the_exact_replacement(tmp_path):
    root = fixture_root(tmp_path)
    pcfg = cfgdir(root) / "printer.cfg"
    old = pcfg.read_text() + "\n# >>> openACE include >>>\n[include openace.cfg]\n# <<< openACE include <<<\n"
    pcfg.write_text(old)
    r = run([], root)
    assert r.returncode != 0
    assert "include block is not the current one" in r.stderr and INCLUDE_BLOCK in r.stderr
    assert pcfg.read_text() == old


def test_an_include_outside_the_block_is_refused(tmp_path):
    root = fixture_root(tmp_path)
    pcfg = cfgdir(root) / "printer.cfg"
    pcfg.write_text(pcfg.read_text() + "[include openace.cfg]\n")
    r = run([], root)
    assert r.returncode != 0 and "outside openACE's include block" in r.stderr


def test_a_locally_edited_shipped_file_is_refused(tmp_path):
    """A save from the web editor writes through the link into the checkout (Moonraker resolves the
    link and replaces the real file); the installer refuses until it is restored."""
    root = fixture_root(tmp_path)
    source = source_copy(tmp_path)
    git = ["git", "-C", str(source)]
    subprocess.run(git + ["init", "-q"], check=True)
    subprocess.run(git + ["add", "-A"], check=True)
    subprocess.run(git + ["-c", "user.email=t@example.invalid", "-c", "user.name=t", "commit", "-qm", "x"], check=True)
    shipped = source / "config" / "openace-zr_ultra.cfg"
    shipped.write_text(shipped.read_text() + "\n# my edit\n")
    r = run_from(source, [], root)
    assert r.returncode != 0 and "has local changes" in r.stderr and "openace.cfg" in r.stderr
    subprocess.run(git + ["checkout", "--", "config/openace-zr_ultra.cfg"], check=True)
    assert run_from(source, [], root).returncode == 0


def test_uninstall_treats_an_already_removed_link_as_done(tmp_path):
    """The one-time hand conversion removes an older install's links; their manifest lines are done."""
    root = fixture_root(tmp_path)
    assert run([], root).returncode == 0
    manifest = cfgdir(root) / "openace-install.manifest"
    gone = extras(root) / "openace_runtime.py"
    pkg = package_link(root)
    manifest.write_text(manifest.read_text() + "symlink\t%s\tabc\tabsent\npackage\t%s\tdef\tabsent\n" % (gone, pkg))
    r = run([], root, script="uninstall.sh")
    assert r.returncode == 0, r.stderr
    assert "%s was already removed" % gone in r.stdout and "%s was already removed" % pkg in r.stdout
    assert "kept" not in r.stderr
    assert "finished with items left in place" not in r.stdout


def test_install_writes_no_unit_section_and_leaves_the_variables_file_alone(tmp_path):
    import hashlib
    root = zr_like_root(tmp_path)
    variables = cfgdir(root) / "saved_variables.cfg"
    sha = hashlib.sha256(variables.read_bytes()).hexdigest()
    assert run([], root).returncode == 0
    for f in cfgdir(root).iterdir():
        if f.suffix == ".cfg" and f.exists():
            assert "[openace_unit" not in f.read_text().replace("# [openace_unit", "")
    assert hashlib.sha256(variables.read_bytes()).hexdigest() == sha


def test_the_helper_runs_under_klippers_interpreter_without_python3_on_path(tmp_path):
    root = fixture_root(tmp_path)
    tools = tmp_path / "bin"
    tools.mkdir()
    for d in ("/usr/bin", "/bin"):
        for name in os.listdir(d):
            if name.startswith("python") or (tools / name).exists():
                continue
            os.symlink(os.path.join(d, name), str(tools / name))
    env = {"PATH": str(tools), "HOME": str(tmp_path)}
    r = subprocess.run(["/bin/bash", str(ROOT / "install" / "install.sh"), "--printer", "zr_ultra",
                        "--root", str(root), "--source", str(ROOT)], capture_output=True, text=True, env=env)
    assert r.returncode == 0, r.stderr + r.stdout
    assert target_link(root).is_symlink()
