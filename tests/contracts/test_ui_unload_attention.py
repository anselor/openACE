"""Hardware 2026-12-07: an Unload that failed with no print running left a hold, and `openace_ui` showed the
generic "Head 2 could not unload the filament from A4: it is still at the head ... then press Resume" while
Head 2's sensor read clear. Outside a print the attention offers no Resume, and with the head's sensor clear the
message is the failure's own evidence (in labels), never "still at the head"."""
from tests.contracts.test_ui_status_fixtures import G, GREEN, T, scene

EVIDENCE = ("head h1 could not be unloaded. ace0:1 met resistance 3 times at about 214-251 mm from where it "
            "started, while ace0:0 was pulled back 1296 mm from head h1's sensor. Possible causes: ace0:0's "
            "filament still in the shared tube; something in ace0:1's path about 214-251 mm from where it "
            "started. Check where ace0:0 and ace0:1 join the hub, then try again")


def unload_failed(rig, job_active, sensor):
    rig["store"].loaded.mark_in_transit("h1", G, GREEN, outgoing=True)
    return scene(rig, job_active=job_active, job_tools={2: T} if job_active else None,
                 sensors={"h0": True, "h1": sensor},
                 paused={"tool": 2 if job_active else None, "stage": "unload", "head": "h1", "reason": EVIDENCE})


def test_idle_unload_failure_with_the_sensor_clear_shows_the_evidence(ui_rig):
    attention = unload_failed(ui_rig, job_active=False, sensor=False)["attention"]
    assert attention["code"] == "unload_stuck"
    assert attention["resume"] is False
    m = attention["message"]
    assert "still at the head" not in m and "Resume" not in m, m
    assert m.startswith("Head 2 could not be unloaded. A2 met resistance"), m
    assert m.endswith("then try again."), m
    assert "ace0" not in m and "h1" not in m, m


def test_idle_unload_failure_with_filament_at_the_sensor(ui_rig):
    attention = unload_failed(ui_rig, job_active=False, sensor=True)["attention"]
    assert attention["code"] == "unload_stuck"
    assert attention["resume"] is False
    m = attention["message"]
    assert "Resume" not in m, m
    assert m.endswith("try again."), m


def test_paused_print_unload_failure_is_unchanged(ui_rig):
    attention = unload_failed(ui_rig, job_active=True, sensor=True)["attention"]
    assert attention["code"] == "unload_stuck"
    assert attention["resume"] is True
    assert attention["message"] == ("Head 2 could not unload the filament from A1: it is still at the head. Check "
                                    "that its spool can turn and take the filament back, then press Resume.")


import pytest


@pytest.mark.parametrize("stage, reason", [
    ("held", "head h1 held its filament; nothing was pushed forward. Check head h1's tube, then press Resume"),
    ("sensor_unreadable", "head h1's filament sensor cannot be read. Check it, then press Resume"),
    ("retained", "head h1 still reads filament after pulling ace0:1 back and purging 100 mm. Check them, then press "
                 "Resume (what openACE saw: inlet sensor still reads present after 50 mm)"),
])
def test_idle_unload_alerts_never_say_resume(ui_rig, stage, reason):
    """Code review N4: outside a print the alert offers no Resume, so its words do not either."""
    ui_rig["store"].loaded.mark_in_transit("h1", G, GREEN, outgoing=True)
    attention = scene(ui_rig, paused={"tool": None, "stage": stage, "head": "h1", "reason": reason})["attention"]
    assert attention["code"] == "unload_stuck" and attention["resume"] is False
    assert "Resume" not in attention["message"], attention["message"]
    assert attention["message"].endswith("try again."), attention["message"]
    inside = scene(ui_rig, job_active=True, job_tools={2: T},
                   paused={"tool": 2, "stage": stage, "head": "h1", "reason": reason})["attention"]
    assert inside["resume"] is True and inside["message"].endswith("press Resume."), inside["message"]
