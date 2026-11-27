"""Critical assist alerts must not depend on print_stats completing its pause transition."""
import pytest
from tests.klipper.test_full_extra import rig  # noqa: F401
from tests.klipper.test_runaway_assist_alarm import assisted, unconfirmed_assist_off


def test_stuck_assist_alert_is_visible_while_print_stats_still_printing(rig):
    r = assisted(rig)
    unconfirmed_assist_off(r)
    r.printer.lookup_object('print_stats').note_start()
    # Native SD suspension can precede note_pause, or its verification can fail.
    assert r.obj.coordinator.buffer_owners['h0'].state == 'uncertain'
    assert r.obj.get_status(0)['alerts'], 'critical stop failure hidden by printing label'
