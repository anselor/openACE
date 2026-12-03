"""REL-02: openACE notices an outdated, shadowed or edited copy of a macro it ships.

Every shipped macro declares `variable_openace_rev`; the printer target declares, per macro, the
revision, the sha256 of the committed `gcode` body (as Klipper's config reader returns it) and the
variables it declares. At ready the target compares them with what Klipper loaded. A mismatch is a
screen notice, never a halt and never a refused load.
"""
import hashlib
import os

import pytest

from tests.klipper.loader import load_extra
from tests.klipper.macro_harness import load_macros

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SHIPPED_CFG = os.path.join(ROOT, "config", "openace-zr_ultra.cfg")


@pytest.fixture(scope="module")
def target():
    return load_extra("openace_printer_zr_ultra")


@pytest.fixture(scope="module")
def base():
    """The printer-agnostic comparison (GEN-04: no hashing in target or adapter files)."""
    from openace.binding import shipped_macros
    return shipped_macros


def shipped_settings():
    """What Klipper's configfile status reports for the shipped macros, unchanged."""
    settings = {}
    for name, macro in load_macros(SHIPPED_CFG).items():
        section = {"gcode": macro["gcode"]}
        section.update({"variable_" + k: repr(v) for k, v in macro["variables"].items()})
        settings["gcode_macro " + name.lower()] = section
    return settings


# ------------------------------------------------------------------ lint: the committed table
def test_every_shipped_macro_has_a_revision_and_matches_the_committed_hash(target):
    macros = load_macros(SHIPPED_CFG)
    shipped = {n for n in macros if n.startswith("_OPENACE_")}
    assert shipped == set(target.SHIPPED_MACROS), "the table must list exactly the shipped macros"
    for name in sorted(shipped):
        rev, digest, variables = target.SHIPPED_MACROS[name]
        assert macros[name]["variables"].get("openace_rev") == rev, (
            "%s: variable_openace_rev must equal the table's revision" % name)
        assert hashlib.sha256(macros[name]["gcode"].encode("utf-8")).hexdigest() == digest, (
            "%s: the body changed: bump variable_openace_rev and update SHIPPED_MACROS "
            "(revision and hash) in openace_printer_zr_ultra.py" % name)
        assert set(macros[name]["variables"]) == set(variables), "%s: variable list" % name


def test_every_shipped_macro_has_a_label(target):
    assert set(target.MACRO_LABELS) == set(target.SHIPPED_MACROS)


def test_home_calls_the_pre_home_hook_only_behind_its_guard():
    body = load_macros(SHIPPED_CFG)["_OPENACE_ZRU_HOME"]["gcode"]
    guard = "{% if 'gcode_macro _OPENACE_PRE_HOME' in printer %}"
    assert guard in body and body.index(guard) < body.index("_OPENACE_PRE_HOME AXIS=")


# ------------------------------------------------------------------ runtime comparison
def test_the_shipped_macros_raise_nothing(target, base):
    assert base.shipped_macro_problems(shipped_settings(), target.SHIPPED_MACROS, target.MACRO_LABELS) == []


@pytest.mark.parametrize("rev,word", [("0", "older"), ("99", "newer")])
def test_a_different_revision_is_named_with_both_numbers(target, base, rev, word):
    settings = shipped_settings()
    settings["gcode_macro _openace_zru_park"]["variable_openace_rev"] = rev
    problems = base.shipped_macro_problems(settings, target.SHIPPED_MACROS, target.MACRO_LABELS)
    assert len(problems) == 1
    expected = target.SHIPPED_MACROS["_OPENACE_ZRU_PARK"][0]
    assert ("The park macro in your config is %s than this openACE (revision %s, expected %d)"
            % (word, rev, expected)) in problems[0]


def test_a_missing_revision_is_an_old_copy(target, base):
    settings = shipped_settings()
    del settings["gcode_macro _openace_zru_purge"]["variable_openace_rev"]
    problems = base.shipped_macro_problems(settings, target.SHIPPED_MACROS, target.MACRO_LABELS)
    assert len(problems) == 1 and "The purge macro in your config has no revision" in problems[0]


def test_an_edited_body_at_the_right_revision_is_noticed(target, base):
    settings = shipped_settings()
    settings["gcode_macro _openace_zru_park"]["gcode"] += "\nG0 X0"
    problems = base.shipped_macro_problems(settings, target.SHIPPED_MACROS, target.MACRO_LABELS)
    assert problems == ["The park macro in your config differs from the one this openACE ships; "
                        "it may have been edited."]


def test_an_unexpected_variable_is_noticed(target, base):
    settings = shipped_settings()
    settings["gcode_macro _openace_zru_purge"]["variable_purge_speed"] = "5"
    problems = base.shipped_macro_problems(settings, target.SHIPPED_MACROS, target.MACRO_LABELS)
    assert problems == ["The purge macro setting purge_speed in your config is not used by this version."]


def test_an_overridden_variable_value_is_fine(target, base):
    settings = shipped_settings()
    settings["gcode_macro _openace_zru_purge"]["variable_load_mm"] = "95"
    assert base.shipped_macro_problems(settings, target.SHIPPED_MACROS, target.MACRO_LABELS) == []


def test_only_openace_owned_macros_are_ever_compared(base):
    """Never a fingerprint of another package's macros, even if a table named one."""
    settings = {"gcode_macro resume": {"gcode": "anything"}}
    assert base.shipped_macro_problems(settings, {"RESUME": (1, "0" * 64, ())}, {}) == []


def test_a_missing_macro_is_left_to_the_load_preflight(target, base):
    settings = shipped_settings()
    del settings["gcode_macro _openace_zru_home"]
    assert base.shipped_macro_problems(settings, target.SHIPPED_MACROS, target.MACRO_LABELS) == []


# ------------------------------------------------------------------ through the booted extra
def test_old_macro_copies_raise_a_notice_at_ready_and_never_stop_openace(tmp_path):
    """The rig's macros are stubs with no revision: exactly an old copy. The rig normally switches
    this check off; here it is on."""
    from tests.klipper import test_full_extra as full
    rig = full.Rig(tmp_path, check_shipped_macros=True)
    try:
        notices = [n for n in rig.obj._config_notices if n["kind"] == "shipped_macro"]
        assert any("The park macro in your config has no revision" in n["message"] for n in notices)
        attention = rig.obj._ui_content()["attention"]
        assert attention["code"] == "config_notice" and attention["resume"] is False
        assert "park macro" in attention["detail"] and "\n" not in attention["message"]
        assert rig.obj.printer_actions is not None          # devices still started
    finally:
        rig.close()
