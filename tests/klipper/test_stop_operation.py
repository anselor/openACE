"""Stop by operation id: only the operation the caller means (contract v1)."""
import pytest

from tests.klipper.test_full_extra import rig  # noqa: F401
from tests.klipper.fake_klippy import FakeCommandError


def booted(rig):
    r = rig()
    r.setup_map()
    return r


def test_stop_is_refused_when_idle_or_for_another_operation(rig):
    r = booted(rig)
    assert r.obj.stop_operation("anything") == {"accepted": False, "reason": "no openACE operation is running"}


def test_stop_by_id_ends_the_running_select_as_stopped(rig):
    r = booted(rig)
    toolhead = r.printer.lookup_object("toolhead")
    original = toolhead.wait_moves
    answers = []

    def wait_then_stop():
        original()
        if not answers:
            answers.append(r.obj.stop_operation("wrong-id"))
            answers.append(r.obj.stop_operation("my-load-1"))
    toolhead.wait_moves = wait_then_stop
    with pytest.raises(FakeCommandError):
        r.run("OPENACE_SELECT TOOL=0 ID=my-load-1")
    assert answers[0]["accepted"] is False and "not the one running" in answers[0]["reason"]
    assert answers[1] == {"accepted": True, "reason": "", "deferred": False}
    row = r.obj.progress.content()["operation"]
    assert row["id"] == "my-load-1" and row["result"] == "stopped"
    assert r.obj.get_status(0)["operation"] is None
    # Outside a print the stop leaves no pause behind (live 2026-11-27: the next command was refused
    # as "paused after a failed unload" until CLEAR_PAUSE).
    assert not getattr(r.obj.coordinator, "paused", None)


def test_select_reports_progress_and_completes(rig):
    r = booted(rig)
    r.run("OPENACE_SELECT TOOL=0 ID=load-7")
    row = r.obj.progress.content()["operation"]
    assert row["id"] == "load-7" and row["kind"] == "select" and row["result"] == "complete"
    assert [p["key"] for p in row["phases"]][:1] == ["position"]
    assert all(p["state"] == "done" for p in row["phases"])
    with pytest.raises(FakeCommandError, match="ID must be"):
        r.run("OPENACE_SELECT TOOL=0 ID=bad.id")
