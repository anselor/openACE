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
    return root / "home/t13dp/klipper/klippy/openace"


def test_dry_run_changes_nothing(tmp_path):
    root = fixture_root(tmp_path)
    r = run(["--dry-run"], root)
    assert r.returncode == 0, r.stderr
    assert not (root / "home/t13dp/klipper/klippy/extras/openace.py").exists()
    assert "[include openace.cfg]" not in (cfgdir(root) / "printer.cfg").read_text()
    assert not (cfgdir(root) / "openace-install.manifest").exists()
    assert not package_link(root).exists()


def test_install_is_additive_and_idempotent(tmp_path):
    root = fixture_root(tmp_path)
    r = run([], root)
    assert r.returncode == 0, r.stderr + r.stdout
    extras = root / "home/t13dp/klipper/klippy/extras"
    assert (extras / "openace.py").is_symlink() and (extras / "openace_adapter_zr_ultra.py").is_symlink()
    text = (cfgdir(root) / "printer.cfg").read_text()
    assert text.count("[include openace.cfg]") == 1 and text.count("[save_variables]") == 1
    assert "[include macros.cfg]" in text
    assert (cfgdir(root) / "openace.cfg").exists() and list(cfgdir(root).glob("printer.cfg.openace-backup-*"))
    assert package_link(root).is_symlink() and os.readlink(str(package_link(root))) == str(ROOT / "openace")
    manifest = (cfgdir(root) / "openace-install.manifest").read_text()
    for kind in ("package", "symlink", "backup", "append", "template"):
        assert kind in manifest
    assert all(len(line.split("\t")) == 4 for line in manifest.strip().splitlines())
    r2 = run([], root)
    assert r2.returncode == 0, r2.stderr
    assert (cfgdir(root) / "printer.cfg").read_text().count("[include openace.cfg]") == 1
    assert len(list(cfgdir(root).glob("printer.cfg.openace-backup-*"))) == 1


def test_the_template_ships_automatic_tool_ownership(tmp_path):
    """X5 (2026-09-23): this asserted `own_tool_commands: false` and a phase-3 acceptance note long after
    the template moved to `auto` and that note was deleted. It failed undetected because the routine gate
    runs four test directories and this is not one of them. The assertion now states the shipped default
    and why it is safe: takeover is conditional on recognising the vendor's macros, and whether an action
    is usable is decided live rather than from a hand-maintained list."""
    root = fixture_root(tmp_path)
    assert run([], root).returncode == 0
    text = (cfgdir(root) / "openace.cfg").read_text()
    assert "own_tool_commands: auto" in text
    assert "decided live" in text


def test_uninstall_reverses_the_manifest_and_keeps_later_edits(tmp_path):
    root = fixture_root(tmp_path)
    assert run([], root).returncode == 0
    pcfg = cfgdir(root) / "printer.cfg"
    pcfg.write_text(pcfg.read_text() + "\n[gcode_macro ADDED_LATER]\ngcode:\n  M117 later\n")
    (cfgdir(root) / "openace.cfg").write_text("# user edited\n")
    r = run([], root, script="uninstall.sh")
    assert r.returncode == 0, r.stderr
    assert not (root / "home/t13dp/klipper/klippy/extras/openace.py").exists()
    assert not package_link(root).exists()
    text = pcfg.read_text()
    assert "[include openace.cfg]" not in text and "[save_variables]" not in text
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
    broken_source = tmp_path / "broken_source"
    shutil.copytree(ROOT / "openace", broken_source / "openace")
    (broken_source / "openace" / "__init__.py").write_text("raise ImportError('broken on purpose')\n")
    (broken_source / "config").mkdir()
    shutil.copy(str(ROOT / "config" / "openace-zr_ultra.cfg"),
                str(broken_source / "config" / "openace-zr_ultra.cfg"))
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


def test_a_foreign_package_link_is_refused_before_anything_is_written(tmp_path):
    root = fixture_root(tmp_path)
    os.symlink("/somewhere/else", str(package_link(root)))
    r = run([], root)
    assert r.returncode != 0 and "not to this checkout" in (r.stderr + r.stdout)
    assert os.readlink(str(package_link(root))) == "/somewhere/else"
    assert not (root / "home/t13dp/klipper/klippy/extras/openace.py").exists()
    package_link(root).unlink()
    package_link(root).write_text("# a real directory entry, not a link\n")
    r = run([], root)
    assert r.returncode != 0 and "not a symlink" in (r.stderr + r.stdout)


def test_the_package_is_importable_by_the_klipper_interpreter(tmp_path):
    """The whole point of the link: `import openace` must resolve from klippy.py's own directory, with no
    site-packages involved, because the U1 has no venv to put anything in."""
    root = fixture_root(tmp_path)
    r = run([], root)
    assert r.returncode == 0, r.stderr + r.stdout
    assert "verified:" in r.stdout and "imports openace from" in r.stdout
    klippy = root / "home/t13dp/klipper/klippy"
    env = dict(os.environ)
    env.pop("PYTHONPATH", None)
    proof = subprocess.run([str(root / "home/t13dp/klippy-env/bin/python"), "-c",
                            "import openace, os; print(os.path.realpath(openace.__file__))"],
                           cwd=str(klippy), capture_output=True, text=True, env=env)
    assert proof.returncode == 0, proof.stderr
    assert proof.stdout.strip() == str((ROOT / "openace" / "__init__.py").resolve())


def test_the_u1_profile_installs_without_a_venv(tmp_path):
    """Moonraker reports python_path /usr/bin/python3 on the U1: no klippy-env exists to write into."""
    root = u1_fixture_root(tmp_path)
    r = run([], root, printer="u1")
    assert r.returncode == 0, r.stderr + r.stdout
    assert "not verified on hardware" in (r.stdout + r.stderr)      # the profile says so out loud
    link = root / "home/lava/klipper/klippy/openace"
    assert link.is_symlink() and os.readlink(str(link)) == str(ROOT / "openace")
    cfg = root / "home/lava/printer_data/config"
    text = (cfg / "printer.cfg").read_text()
    assert text.count("[save_variables]") == 1                       # the U1 has none: openACE adds it
    assert "[include openace.cfg]" in text and "[include fluidd.cfg]" in text
    # D3 (2026-09-23): the template now leads with UNSUPPORTED, which is stronger than unverified --
    # openACE refuses this target at startup, and the file says so before anything else.
    installed = (cfg / "openace.cfg").read_text()
    assert installed.startswith("# UNSUPPORTED") and "UNVERIFIED on hardware" in installed
    assert "printer_adapter: u1" in (cfg / "openace.cfg").read_text()
    r2 = subprocess.run(["bash", str(ROOT / "install/uninstall.sh"), "--printer", "u1", "--root", str(root)],
                        capture_output=True, text=True)
    assert r2.returncode == 0, r2.stderr
    assert not link.exists() and "[save_variables]" not in (cfg / "printer.cfg").read_text()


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
