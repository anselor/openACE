"""Review of raw command accounting in the new anomaly reports, track1 d0eddd5."""
from dataclasses import replace
import pytest
from openace.model.topology import Destination
from tests.coordinator.test_edge_feed_slip import setup as edge_setup


@pytest.mark.parametrize('anomaly', ['slot_empty', 'device_fault'])
def test_mid_command_anomaly_counts_the_command_already_submitted(rig, anomaly):
    c, u, p = edge_setup(rig)
    c.config.feed_to_sensor_mm, c.config.feed_retry_mm = 200, 0
    actual = []
    real_feed, real_snapshot = u.feed, u.snapshot

    def feed(slot, mm, *args, **kwargs):
        reply = real_feed(slot, mm, *args, **kwargs)
        if reply.ok:
            actual.append(mm)
        return reply

    def snapshot():
        snap = real_snapshot()
        if len(actual) < 2:
            return snap
        if anomaly == 'device_fault':
            return replace(snap, fault='ACE status 3: motor overload')
        slots = list(snap.slots)
        slots[0] = replace(slots[0], present=False)
        return replace(snap, slots=slots)

    u.feed, u.snapshot = feed, snapshot
    out = c._edge_feed(Destination('h0', 'ace0', 0), 'edge-slip')
    assert not out.ok
    assert actual == [50, 50], actual
    assert '100 mm commanded' in out.reason, out.reason
    # Completion/encoder accounting must stay separate: the second command was
    # issued but not completed; never claim its full distance was physically travelled.
