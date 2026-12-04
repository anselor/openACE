"""REL-04 F3: alerts are said on the console by their own 1 s timer, never by a status read."""
import logging

from tests.klipper.test_full_extra import rig  # noqa: F401  (fixture)

ALERT = {"kind": "stop_unconfirmed", "unit": "ace0", "slot": 1, "head": None, "severity": "warning",
         "message": "openACE could not confirm ace0:1 stopped; check it, then try again"}


def staged(rig, alerts):
    r = rig()
    r.obj.coordinator.assist_alerts = lambda: list(alerts)
    return r


def said(r):
    return [m for m in r.printer.lookup_object("gcode").responses if "could not confirm" in m]


def advance(r, seconds):
    r.printer.get_reactor().advance(seconds)


def test_an_alert_is_said_after_its_grace_with_no_status_read_and_reads_never_say_it(rig):
    alerts = []
    r = staged(rig, alerts)
    builds = r.obj.cost_report.counters.read("status_builds.openace")
    alerts.append(dict(ALERT))
    advance(r, r.obj.ALERT_SAY_AFTER_S[0] - 2)
    assert said(r) == []                                                 # still inside its grace
    advance(r, 4)
    assert said(r) == ["openace: WARNING: openACE could not confirm A2 stopped; check it, then try again"]
    assert r.obj.cost_report.counters.read("status_builds.openace") == builds   # nobody read status
    for _ in range(3):
        r.obj._status_cache = None
        assert r.obj.get_status(0.0)["alerts"][0]["message"].startswith("openACE could not confirm A2")
    advance(r, 5)
    assert len(said(r)) == 1                                             # said once


def test_a_critical_alert_waits_its_own_grace_and_alerts_are_said_in_listed_order(rig):
    alerts = []
    r = staged(rig, alerts)
    critical = dict(ALERT, kind="assist_stop_unconfirmed", slot=0, severity="critical",
                    message="openACE could not confirm ace0:0 stopped and cannot stop it")
    alerts.extend([critical, dict(ALERT, slot=2, message="openACE could not confirm ace0:2 stopped")])
    advance(r, 8)
    assert said(r) == ["openace: CRITICAL: openACE could not confirm A1 stopped and cannot stop it"]
    advance(r, 14)
    assert said(r)[1] == "openace: WARNING: openACE could not confirm A3 stopped"


def test_an_alert_that_clears_and_returns_is_said_again(rig):
    alerts = [dict(ALERT)]
    r = staged(rig, alerts)
    advance(r, 22)
    assert len(said(r)) == 1
    del alerts[:]
    advance(r, 2)
    alerts.append(dict(ALERT))
    advance(r, 22)
    assert len(said(r)) == 2


def test_the_timer_keeps_saying_alerts_after_a_shutdown(rig):
    alerts = []
    r = staged(rig, alerts)
    r.printer.send_event("klippy:shutdown")
    alerts.append(dict(ALERT))
    advance(r, 22)
    assert len(said(r)) == 1


def test_the_timer_is_cancelled_at_disconnect(rig):
    alerts = []
    r = staged(rig, alerts)
    r.printer.send_event("klippy:disconnect")
    assert r.obj.__dict__.get("_alert_timer") is None
    alerts.append(dict(ALERT))
    advance(r, 22)
    assert said(r) == []


def test_with_no_coordinator_the_timer_is_harmless(rig):
    r = rig()
    r.obj.coordinator = None
    advance(r, 3)
    assert r.obj.__dict__.get("_alert_timer") is not None
    assert said(r) == []


def test_a_raising_assist_alerts_is_logged_and_the_timer_keeps_running(rig, caplog):
    state = {"raise": True}

    def alerts():
        if state["raise"]:
            raise RuntimeError("boom")
        return [dict(ALERT)]
    r = rig()
    r.obj.coordinator.assist_alerts = alerts
    caplog.set_level(logging.ERROR)
    advance(r, 3)
    assert any("assist alerts could not be built" in rec.getMessage() for rec in caplog.records)
    state["raise"] = False
    advance(r, 22)
    assert len(said(r)) == 1


def test_a_raising_announcement_is_logged_and_the_timer_re_arms(rig, caplog):
    r = rig()
    calls = []

    def broken():
        calls.append(1)
        raise RuntimeError("boom")
    r.obj._announce_alerts_once = broken
    caplog.set_level(logging.ERROR)
    advance(r, 3.5)
    assert len(calls) >= 3
    assert any("announcing alerts failed" in rec.getMessage() for rec in caplog.records)
