"""Track 1 I9 (M16): an assist-off stop that stays unconfirmed puts one top-severity alert in printer
status, logged once, whatever print_stats says (review F9). The ACE 2 feeds without bound
when nothing pulls (2026-09-19 incident), so the alert tells the operator to power the unit off."""
from tests.klipper.klipper_helpers import remembered
import json

import pytest

from tests.klipper.fake_klippy import FakeCommandError
from tests.klipper.test_full_extra import rig  # noqa: F401


def test_an_alert_is_listed_at_once_but_said_only_after_it_has_stood_a_while(rig, monkeypatch):
    """Owner, 2026-11-27: every stop is "unconfirmed" for a second or two, and the console filled with
    "could not confirm ... stopped" and "unplug it now" for stops that confirmed moments later."""
    r = assisted(rig)
    r.obj.ALERT_SAY_AFTER_S = (20.0, 6.0)
    unconfirmed_assist_off(r)
    assert len(r.obj.get_status(0)['alerts']) == 1 and alert_lines(r) == []
    r.printer.get_reactor().advance(8)                       # the alert timer says it once it has stood
    assert len(r.obj.get_status(0)['alerts']) == 1 and len(alert_lines(r)) == 1
    r.obj.get_status(0)
    announce(r)
    assert len(alert_lines(r)) == 1


def assisted(rig):
    r = rig()
    r.setup_map()
    r.obj.coordinator.config.print_active = lambda: True   # loaded assist exists only while a print is active
    r.run('OPENACE_SELECT TOOL=0')
    assert r.obj.coordinator.buffer_owners['h0']['state'] == 'enabled'
    # These tests are about what is said; the wait has its own test. Set after the selection: the
    # alert timer (REL-04 F3) runs while a selection pumps the reactor, and the selection's own
    # momentarily unconfirmed stops are exactly what the wait exists to keep off the console.
    r.obj.ALERT_SAY_AFTER_S = (0.0, 0.0)
    return r


def announce(r):
    """REL-04 F3: alerts are said by their own 1 s timer, never by a status read."""
    r.printer.get_reactor().advance(r.obj.ALERT_TICK_S + 0.1)


def alert_lines(r):
    return [m for m in r.printer.lookup_object('gcode').responses if 'Power the unit off' in m]


def unconfirmed_assist_off(r):
    c = r.obj.coordinator
    c._confirmed_stop = lambda *a, **k: False                # the unit never confirms the assist off
    with pytest.raises(FakeCommandError, match='try again'):
        r.run('OPENACE_ASSIST_OFF HEAD=h0')
    del c._confirmed_stop
    assert c.buffer_owners['h0']['state'] == 'uncertain'


def test_an_unconfirmed_assist_stop_outside_a_print_is_one_critical_alert_logged_once(rig):
    r = assisted(rig)
    assert r.obj.get_status(0)['alerts'] == []
    unconfirmed_assist_off(r)
    status = json.loads(json.dumps(r.obj.get_status(0)))
    r.obj.get_status(0)
    r.obj.get_status(0)
    announce(r)
    announce(r)
    alerts = status['alerts']
    assert len(alerts) == 1
    alert = alerts[0]
    assert alert['severity'] == 'critical' and alert['kind'] == 'assist_stop_unconfirmed'
    assert alert['unit'] == 'ace0' and alert['slot'] == 0 and alert['head'] == 'h0'
    assert 'cannot stop' in alert['message'] and 'unplug' in alert['message']
    assert len(alert_lines(r)) == 1                          # on the transition, not on every poll


def test_the_alert_shows_while_printing_and_while_paused(rig):
    """Review F9: "printing" in print_stats is not evidence the hazard is over (a native suspension or
    a failed pause can leave it there), so the alert never depends on it; still said once."""
    r = assisted(rig)
    unconfirmed_assist_off(r)
    ps = r.printer.lookup_object('print_stats')
    ps.note_start()
    assert len(r.obj.get_status(0)['alerts']) == 1
    announce(r)
    ps.note_pause()
    assert len(r.obj.get_status(0)['alerts']) == 1
    announce(r)
    assert len(alert_lines(r)) == 1


def test_an_ownerless_driver_stop_obligation_is_a_warning_that_does_not_claim_assist(rig):
    """Review F9: a driver stop obligation no assist owner explains is surfaced too, as a warning that
    says only what is known (a stop openACE could not confirm), whatever the print state; logged once
    on its transition and cleared with the obligation."""
    r = assisted(rig)
    unit = r.obj.coordinator.units['ace0']
    obligations = [2]
    unit.stop_obligations = lambda: tuple(obligations)
    r.printer.lookup_object('print_stats').note_start()
    status = json.loads(json.dumps(r.obj.get_status(0)))
    announce(r)
    announce(r)
    assert len(status['alerts']) == 1, status['alerts']
    alert = status['alerts'][0]
    assert alert['severity'] == 'warning' and alert['kind'] == 'stop_unconfirmed'
    assert alert['unit'] == 'ace0' and alert['slot'] == 2
    assert alert['message'] == 'openACE could not confirm A3 stopped; check it, then try again'
    assert 'assist' not in alert['message'].lower()
    lines = [m for m in r.printer.lookup_object('gcode').responses if 'could not confirm A3' in m]
    assert lines == ['openace: WARNING: ' + alert['message']]
    obligations.clear()
    assert r.obj.get_status(0)['alerts'] == []


def test_an_uncertain_assist_owner_and_its_own_obligation_are_one_critical_alert(rig):
    r = assisted(rig)
    unconfirmed_assist_off(r)
    r.obj.coordinator.units['ace0'].stop_obligations = lambda: (0,)
    alerts = r.obj.get_status(0)['alerts']
    assert [(a['severity'], a['kind'], a['slot']) for a in alerts] == [
        ('critical', 'assist_stop_unconfirmed', 0)]


def test_a_confirmed_stop_clears_the_alert(rig):
    r = assisted(rig)
    unconfirmed_assist_off(r)
    assert len(r.obj.get_status(0)['alerts']) == 1
    announce(r)
    remembered(r.obj, 'h0', 'ace0', 0)
    r.run('OPENACE_RECOVER HEAD=h0')
    assert 'h0' not in r.obj.coordinator.buffer_owners
    assert r.obj.get_status(0)['alerts'] == []
    announce(r)
    assert len(alert_lines(r)) == 1


def test_no_alert_when_the_assist_off_confirms(rig):
    r = assisted(rig)
    r.run('OPENACE_ASSIST_OFF HEAD=h0')
    assert not r.obj.coordinator.buffer_owners
    assert r.obj.get_status(0)['alerts'] == []
    announce(r)
    assert alert_lines(r) == []
