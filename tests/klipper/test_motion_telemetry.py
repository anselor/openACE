"""Native status exposes per-move observations through the composed runtime."""
from tests.klipper.test_full_extra import rig  # noqa: F401
from openace.interfaces.types import EventKind


def test_status_exposes_completed_read_only_observation(rig):
    r = rig()
    driver = r.obj.units['ace0'].driver
    events = []
    driver.subscribe(events.append)
    assert driver.feed(0, 5, 5, 'telemetry:test').ok
    assert r.wait(lambda: any(e.kind == EventKind.MOTION_DONE for e in events))
    slot = r.obj.get_status(0)['devices']['units']['ace0']['slots'][0]
    observation = slot['telemetry']
    assert observation['op_id'] == 'telemetry:test'
    assert observation['session'] == driver.session.session
    assert observation['decoder_mm'] == 5
    assert observation['classification'] == 'motion_observed'
    assert slot['present'] is True
