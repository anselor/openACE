"""Shutdown must issue its safety stop even when another stop is already awaiting evidence."""
from tests.klipper.test_full_extra import rig  # noqa: F401


def test_shutdown_does_not_refuse_its_stop_behind_an_existing_stop(rig):
    r = rig()
    r.setup_map()
    driver = r.obj.units['ace0'].driver
    first = driver.stop(0, 'prior-stop')
    assert first.ok and 0 in driver._stops
    stops = []
    original = driver.stop
    def stop(slot, op):
        stops.append((slot, op))
        return original(slot, op)
    driver.stop = stop
    r.obj._on_shutdown_abort('review shutdown with pending stop')
    assert (0, 'ace0:shutdown_stop:0') in stops
    assert r.obj.shutdown_stop_delivery['ace0']['ace0:shutdown_stop:0'] != 'failed'
    assert r.obj.coordinator.stop_pending['ace0']


def test_zero_shutdown_budget_does_not_start_followup_work(rig):
    r = rig()
    r.setup_map()
    runtime = r.obj.units['ace0']
    driver = runtime.driver
    result = driver.stop(0, 'bounded-stop')
    assert result.ok
    calls = []
    original = driver.service_stops
    driver.service_stops = lambda: calls.append('followup service')
    r.obj.config.shutdown_stop_deadline = 0.0
    try:
        r.obj._await_shutdown_delivery([('ace0', 0, runtime.session, result)], 'zero budget')
        assert not calls
        # The follow-up was still due, so the stop's delivery is incomplete: timed out, not written.
        assert r.obj.shutdown_stop_delivery['ace0']['bounded-stop'] == 'timed out'
    finally:
        driver.service_stops = original


def test_stop_admission_wakes_idle_poller_without_exceeding_active_cadence():
    from tests.klipper.fake_klippy import FakeReactor
    from tests.klipper.loader import load_extra
    reactor = FakeReactor()
    calls = []
    class Driver:
        def poll(self):
            calls.append(reactor.monotonic())
        def next_poll_interval(self):
            return 2.0
        def set_activity_listener(self, listener):
            self.activity_callback = listener
    driver = Driver()
    poller = load_extra('openace_runtime').UnitPoller(reactor, driver)
    poller.start()
    reactor.advance(.1)
    assert len(calls) == 1
    for _ in range(10):
        driver.activity_callback()
    reactor.advance(.21)
    assert len(calls) == 2
    assert calls[1] - calls[0] >= .2
    poller.stop()
    driver.activity_callback()
    reactor.advance(3)
    assert len(calls) == 2
