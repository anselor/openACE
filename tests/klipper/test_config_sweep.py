"""REL-02 (owner, 2026-12-02): a stale or unknown setting never stops Klipper.

openACE reads every option of every `openace*` section, so Klipper's own start-up check passes; an
option this version does not use is ignored (its value is never parsed) and raises one screen
attention naming it, in labels. Only an EMPTY `openace_*` section still stops Klipper: it has no
option to read, so Klipper never counts it as valid.
"""
import pytest

from tests.klipper import test_full_extra as full
from tests.klipper.fake_klippy import FakeConfigError, check_unused_options
from tests.klipper.test_full_extra import rig  # noqa: F401


def openace_sections(r):
    settings = r.printer.lookup_object("configfile").get_status(0)["settings"]
    return {name: options for name, options in settings.items() if name.startswith("openace")}


def with_stale_options(monkeypatch, extra_sections=""):
    text = full.CFG.replace("capture_mm: 10\n", "capture_mm: 10\nhead_future: 2\n", 1)
    text = text.replace("usb_serial: {serial}\n", "usb_serial: {serial}\nunit_future: [x\n", 1)
    monkeypatch.setattr(full, "CFG", text + extra_sections)


STALE_PATH = """
[openace_path ace0:0]
path_clear_mm: 75
path_future: 1

[openace_future x]
whatever: [not, parsable
"""


def test_unknown_options_in_every_openace_section_pass_klippers_check(rig, monkeypatch):
    with_stale_options(monkeypatch, STALE_PATH)
    r = rig(extra="main_future: {broken\n")
    check_unused_options(r.printer, openace_sections(r))          # raises as klippy would
    ignored = sorted(r.obj._ignored_options)
    assert ignored == [("openace", "main_future"), ("openace_future x", "whatever"),
                       ("openace_head h0", "head_future"), ("openace_path ace0:0", "path_future"),
                       ("openace_unit ace0", "unit_future")]


def test_without_the_sweep_klipper_would_refuse_the_same_config(rig, monkeypatch):
    with_stale_options(monkeypatch)
    r = rig(extra="main_future: 1\n")
    r.printer.config_access -= {("openace", "main_future")}
    with pytest.raises(FakeConfigError, match="Option 'main_future' is not valid in section 'openace'"):
        check_unused_options(r.printer, openace_sections(r))


def test_known_keys_raise_no_notice(rig):
    r = rig()
    check_unused_options(r.printer, openace_sections(r))
    assert r.obj._ignored_options == []
    assert not any(n["kind"] == "ignored_option" for n in r.obj._config_notices)
    assert r.obj._ui_content()["config_notice"] is None


def test_ignored_options_raise_one_attention_in_labels(rig, monkeypatch):
    with_stale_options(monkeypatch)
    r = rig(extra="main_future: 1\n")
    content = r.obj._ui_content()
    attention = content["attention"]
    assert attention["code"] == "config_notice" and attention["resume"] is False
    assert attention["head"] is None and attention == content["config_notice"]
    # One short line for the screen; every item in full in `detail`.
    assert attention["message"] == "3 openACE config items to check; see the details."
    detail = attention["detail"]
    assert "Head 1 setting head_future" in detail
    assert "openACE setting main_future" in detail
    assert "not used by this version" in detail
    for text in (attention["message"], detail):
        assert "h0" not in text and "ace0" not in text                # labels, never ids


def test_a_single_notice_is_its_own_short_line(rig):
    r = rig(extra="main_future: 1\n")
    attention = r.obj._ui_content()["attention"]
    assert attention["message"] == "openACE setting main_future was ignored: not used by this version."
    assert "\n" not in attention["message"] and len(attention["message"]) <= 100


def test_each_ignored_option_is_logged_once(rig, monkeypatch, caplog):
    with_stale_options(monkeypatch)
    import logging
    with caplog.at_level(logging.WARNING):
        r = rig(extra="main_future: 1\n")
    lines = [rec.getMessage() for rec in caplog.records if "not used by this version" in rec.getMessage()]
    assert sum("[openace] main_future" in l for l in lines) == 1
    assert sum("[openace_head h0] head_future" in l for l in lines) == 1
    r.obj._ui_content()
    r.obj._ui_content()
    lines2 = [rec.getMessage() for rec in caplog.records if "not used by this version" in rec.getMessage()]
    assert lines2 == lines


def test_a_real_problem_outranks_the_config_notice(rig, monkeypatch):
    with_stale_options(monkeypatch)
    r = rig(extra="main_future: 1\n")
    r.obj.coordinator.paused = {"stage": "feed", "tool": 0, "head": "h0", "reason": "it stopped"}
    content = r.obj._ui_content()
    assert content["attention"]["code"] == "feed_failed"
    assert content["config_notice"]["code"] == "config_notice"          # still published, on its own


@pytest.mark.parametrize("state", ["printing", "paused"])
def test_the_notice_is_never_the_attention_while_a_print_runs_or_is_paused(rig, state):
    """WM+ DC-10: a screen reads a paused state plus an attention code as openACE's pause reason and
    may send RESUME. While printing or paused the notice lives only in openace_ui.config_notice."""
    r = rig(extra="main_future: 1\n")
    r.printer.lookup_object("print_stats").state = state
    content = r.obj._ui_content()
    assert content["attention"] is None
    assert content["config_notice"]["message"].startswith("openACE setting main_future")


def test_the_notice_is_never_the_attention_while_the_printer_or_a_hold_is_paused(rig):
    r = rig(extra="main_future: 1\n")

    class PauseResume:
        is_paused = True
    r.printer.add_object("pause_resume", PauseResume())
    assert r.obj._ui_content()["attention"] is None
    r.printer.objects.pop("pause_resume")
    r.obj._hold = object()                     # openACE's start-up hold
    try:
        assert r.obj._ui_content()["attention"] is None
    finally:
        r.obj._hold = None
    assert r.obj._ui_content()["attention"]["code"] == "config_notice"


def test_an_empty_openace_section_is_the_one_case_that_still_stops_klipper(rig, monkeypatch):
    """configfile.py:302-308: a section with no option read and no loaded object is not valid."""
    monkeypatch.setattr(full, "CFG", full.CFG + "\n[openace_empty]\n")
    r = rig()
    with pytest.raises(FakeConfigError, match="Section 'openace_empty' is not a valid config section"):
        check_unused_options(r.printer, openace_sections(r))


def test_a_pause_never_takes_the_config_notice_as_its_progress_text(rig, monkeypatch):
    """Review of REL-02: _progress_result copies the attention message into a paused operation's row.
    A pause with no attention of its own, while a config notice is active, keeps its own words."""
    with_stale_options(monkeypatch)
    r = rig(extra="main_future: 1\n")
    notice = r.obj._config_notice()
    assert notice["code"] == "config_notice"
    # Even if a notice ever reached the attention slot during a pause, it is not the pause's text.
    monkeypatch.setattr(r.obj, "_ui_content", lambda: {"attention": dict(notice), "config_notice": notice})
    r.obj.coordinator.paused = {"stage": "feed", "tool": 0, "head": "h0", "reason": "the slot stopped feeding"}
    r.obj.progress.begin("select", head="h0", tool=0)
    r.obj._progress_result(False)
    row = r.obj.progress.content()["operation"]
    assert row["result"] == "paused"
    assert "not used by this version" not in row["message"]
    assert "stopped feeding" in row["message"]
    # And through the real content: during openACE's own pause the notice is not the attention at all.
    monkeypatch.undo()
    content = r.obj._ui_content()
    assert content["attention"]["code"] == "feed_failed" and content["config_notice"] is not None
