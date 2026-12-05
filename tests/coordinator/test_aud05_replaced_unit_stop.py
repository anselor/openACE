"""Review of AUD-05 A1: a stop the previous ACE never confirmed is not confirmed by the ACE that
replaced it. Stop obligations are keyed by unit id, so the new device would otherwise answer for the
old one, which may still be feeding. The obligation and a critical alert stay."""
from openace.model.topology import Destination


def test_a_replaced_units_unconfirmed_stop_is_not_settled_by_the_new_device(rig):
    c = rig['coord']
    c._mark_stop_pending('ace0', 'feed:1', 0)
    assert c.stop_pending['ace0']
    c.hold_stops_of_replaced_unit('ace0', 'uid:old')
    report = c.recover()                           # the first press: the alert, nothing confirmed
    assert not report.ok
    assert c.stop_pending['ace0'], 'the new device confirmed the old one\'s stop'
    assert any('may still be feeding' in line for line in report.waiting), report.waiting
    alerts = [a for a in c.assist_alerts() if a['unit'] == 'ace0']
    assert alerts and alerts[0]['severity'] == 'critical', alerts
    assert 'may still be feeding' in alerts[0]['message']


def test_the_next_press_is_the_persons_word_that_the_previous_ace_is_off(rig):
    """Like the lost strand: the first press says it, the next one releases the hold and goes on."""
    c = rig['coord']
    c._mark_stop_pending('ace0', 'feed:1', 0)
    c.hold_stops_of_replaced_unit('ace0', 'uid:old')
    assert not c.recover().ok
    assert [a for a in c.assist_alerts() if a['unit'] == 'ace0'], 'the alert stays until the release'
    report = c.recover()
    assert report.ok, report.waiting
    assert not c.stop_pending['ace0']
    assert not c.replaced_unit_stops()
    assert not [a for a in c.assist_alerts() if a['unit'] == 'ace0']


def test_the_previous_ace_coming_back_lets_its_stop_be_confirmed(rig):
    c = rig['coord']
    c._mark_stop_pending('ace0', 'feed:1', 0)
    c.hold_stops_of_replaced_unit('ace0', 'uid:old')
    c.release_stops_of_replaced_unit('ace0')
    report = c.recover()
    assert report.ok, report.waiting
    assert not c.stop_pending['ace0']
    assert not [a for a in c.assist_alerts() if a['unit'] == 'ace0']


def test_an_automatic_resume_never_counts_as_the_persons_press(rig):
    """The runout's automatic RESUME is not a person: it neither shows the alert nor releases."""
    c = rig['coord']
    c._mark_stop_pending('ace0', 'feed:1', 0)
    c.hold_stops_of_replaced_unit('ace0', 'uid:old')
    c.automatic_press = True
    try:
        for _ in range(3):
            assert not c.recover().ok
    finally:
        c.automatic_press = False
    assert c.stop_pending['ace0'] and c.replaced_unit_stops()
    assert not c.recover().ok, 'the first press by a person only shows the alert'
    assert c.recover().ok
    assert not c.stop_pending['ace0']


def test_a_selection_refused_by_the_hold_says_why_in_the_holds_words(rig):
    c = rig['coord']
    c._mark_stop_pending('ace0', 'feed:1', 0)
    c.hold_stops_of_replaced_unit('ace0', 'uid:old')
    out = c.select_tool(0)
    assert not out.ok
    assert 'may still be feeding' in out.reason and 'power it off or unplug it, then press Resume' in out.reason
    assert 'unresolved stop' not in out.reason, out.reason
    assert c.stop_pending['ace0'], 'the first press only shows it'
