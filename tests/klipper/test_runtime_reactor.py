"""The phase-1 coordinator driving a REAL ACE 2 driver over a real pty, through a Klipper reactor.

This is the integration the roadmap's step 5 asks for: device events are marshalled into the reactor,
the coordinator waits by pausing the reactor rather than sleeping, and nothing mutates coordinator state
from a transport thread.
"""
import time

import pytest

from openace.coordinator.select import Coordinator, CoordinatorConfig
from openace.drivers.ace2 import Ace2Config, Ace2Driver
from openace.interfaces.types import HeadCapabilities, PrinterCapabilities
from openace.model.loaded import Evidence, FilamentIdentity, HeadLoad, LoadedRegistry
from openace.model.maps import DefaultToolMap
from openace.model.topology import Destination, Head, Topology, Unit
from openace.protocol.v2 import V2Framing
from openace.transport.serial_port import open_port
from openace.transport.session import SerialSession
from tests.emulator.ace2_device import Ace2Device
from tests.emulator.printer_sim import PrinterSim
from tests.emulator.pty_link import PtyLink
from tests.klipper.fake_klippy import FakeReactor
from tests.klipper.loader import load_extra


@pytest.fixture
def runtime_rig():
    made = {}

    def build(sensor=True, motion_speed_scale=40.0):
        runtime = load_extra("openace_runtime")
        reactor = FakeReactor()
        bridge = runtime.ReactorBridge(reactor, tick_s=0.01)
        clock = runtime.ReactorClock(reactor)
        device = Ace2Device(speed_scale=motion_speed_scale)
        link = PtyLink(device)
        session = SerialSession("ace0", V2Framing(), lambda: open_port(link.path, "ace2"),
                                bridge.marshal, tick_s=0.01)
        driver = Ace2Driver("ace0", session, Ace2Config(assist_mode="buffer"), usb_serial="SN1")
        # Production gives transport, driver and coordinator the same reactor monotonic clock.
        # Keep that attribution contract in the fake-reactor integration too.
        session._now = clock.now
        driver._now = clock.now
        session._on_connection = driver.on_connection
        topology = Topology({"h0": Head("h0", "extruder", "ace",
                                        "filament_switch_sensor filament0" if sensor else None)},
                            {"ace0": Unit("ace0", "ace2", "usb_serial:SN1")})
        topology.wire("h0", "ace0", [0, 1])
        default_map = DefaultToolMap(32)
        default_map.assign(0, Destination("h0", "ace0", 0), topology)
        # Capture (D6): 23 mm in qualified 5 mm steps -> 5,5,5,5,3 on the wire after the edge stop.
        caps = PrinterCapabilities({"h0": HeadCapabilities(sensor, True, True, 0.4, capture_mm=23,
                                                           capture_step_mm=5)})
        printer = PrinterSim(clock, caps, ["h0"], heat_rate_c_s=1000.0, select_s=0.01)
        printer._active = "h0"
        loaded = LoadedRegistry(["h0"])
        loaded.set("h0", HeadLoad.empty(Evidence.TOOLHEAD_SENSOR))
        identities = {"ace0:0": FilamentIdentity("PLA", "#FF6600", 210, 60)}
        device.insert(0)

        def pump():
            # A real reactor advances wall time; the fake one advances only when paused, so the test
            # pump spends the same 10 ms in both clocks. Without that the coordinator's deadlines
            # (fake time) would race the device's simulated motion (wall time).
            time.sleep(0.01)
            driver.poll()
            bridge.pump()

        config = CoordinatorConfig(feed_to_sensor_mm=600, feed_timeout_s=8.0, retract_mm=600,
                                   retract_timeout_s=8.0, stop_confirm_s=4.0, heat_timeout_s=20.0,
                                   action_timeout_s=20.0, select_timeout_s=20.0, ready_band_c=2.0,
                                   pump=pump)
        coordinator = Coordinator(topology, default_map, loaded, identities, {"ace0": driver},
                                  printer, clock, config)
        config.adaptive_probe_mode = "feed"   # the emulated ACE does not simulate auto-advance travel
        made.update(dict(reactor=reactor, driver=driver, device=device, link=link, printer=printer,
                         coordinator=coordinator, session=session, loaded=loaded, runtime=runtime,
                         bridge=bridge))
        reports = []
        driver.open(reports.append)
        deadline = time.time() + 5
        while not reports and time.time() < deadline:
            pump()
        assert reports and reports[0].ok, reports
        # The toolhead sensor trips shortly after a feed starts, as the real one does when filament
        # arrives. It is the PRINTER that reports it, not the unit -- two independent interfaces.
        link_sensor(made)
        return made

    def link_sensor(state):
        device, printer = state["device"], state["printer"]
        original = device._start_move

        def start(fields):
            out = original(fields)
            if device.slots[0].state == "feeding":
                state["reactor"].register_timer(
                    lambda et: (printer.set_sensor("h0", True), state["reactor"].NEVER)[1],
                    state["reactor"].monotonic() + 0.05)
            return out
        device._start_move = start

    yield build
    if made:
        made["driver"].close()
        made["link"].close()


def test_a_selection_feeds_to_the_sensor_and_records_both_kinds_of_evidence(runtime_rig):
    rig = runtime_rig()
    outcome = rig["coordinator"].select_tool(0)
    assert outcome.ok, outcome
    load = rig["loaded"].get("h0")
    assert load.state == "loaded" and load.destination == Destination("h0", "ace0", 0)
    assert load.evidence == Evidence.BOTH                  # sensor observation + a confirmed stop
    assert ("finish_load", "h0") in [(c[0], c[1]) for c in rig["printer"].calls]
    assert rig["driver"].snapshot().slots[0].motion == "assisting"  # loaded ACE2 keeps buffer assist
    assert rig["coordinator"].buffer_owners["h0"]["state"] == "enabled"


def test_a_feed_that_never_reaches_the_sensor_fails_and_leaves_the_head_unknown(runtime_rig):
    rig = runtime_rig()
    rig["device"]._start_move = lambda fields: _stall(rig["device"], fields)
    outcome = rig["coordinator"].select_tool(0)
    assert not outcome.ok and outcome.stage == "feed"
    assert rig["loaded"].get("h0").state == "unknown"


def _stall(device, fields):
    """Accept the move, never move, never trip the sensor: the unit says yes and nothing happens."""
    index = int(fields.get(1, [(0, 0)])[0][1])
    device.slots[index].stall = True
    device.slots[index].state = "feeding"
    device.slots[index].busy_until = float("inf")
    return b""


def test_the_reactor_clock_fires_one_shot_timers_and_unregisters_them(runtime_rig):
    rig = runtime_rig()
    reactor = rig["reactor"]
    clock = rig["runtime"].ReactorClock(reactor)
    fired = []
    # M7: `len(fired) == 1` alone is guaranteed by `fire()`'s own `return self.reactor.NEVER` -- the
    # fake reactor parks an expired timer at NEVER on that return regardless of whether `fire()` also
    # calls `unregister_timer`, so that assertion alone survives deleting the call. Spy on the call
    # itself to pin the CONTRACT ("unregisters them", the test's own name), not just its side effect.
    calls = []
    real_unregister = reactor.unregister_timer
    reactor.unregister_timer = lambda t: (calls.append(id(t)), real_unregister(t))[-1]
    clock.schedule(reactor.monotonic() + 0.5, lambda: fired.append(reactor.monotonic()))
    reactor.advance(1.0)
    reactor.advance(1.0)
    assert len(fired) == 1                                  # one-shot: it does not rearm itself
    assert len(calls) == 1                                  # and unregisters itself when it fires


def test_nothing_reaches_the_coordinator_off_the_reactor_thread(runtime_rig):
    """Every driver callback arrives through `register_async_callback`, so it runs where timers run."""
    rig = runtime_rig()
    seen = []
    rig["driver"].subscribe(lambda event: seen.append(__import__("threading").current_thread().name))
    rig["device"].insert(2)
    deadline = time.time() + 3
    while not seen and time.time() < deadline:
        time.sleep(0.01)
        rig["driver"].poll()
        rig["bridge"].pump()
    assert seen and set(seen) == {"MainThread"}


def test_the_unit_poller_follows_the_cadence_the_driver_asks_for(runtime_rig):
    """The timer honours the driver's rate rather than deciding one of its own."""
    rig = runtime_rig()
    runtime, reactor = rig["runtime"], rig["reactor"]

    class Driver:
        def __init__(self):
            self.polls = 0
            self.interval = 2.0

        def poll(self):
            self.polls += 1

        def next_poll_interval(self):
            return self.interval

    driver = Driver()
    poller = runtime.UnitPoller(reactor, driver)
    poller.start()
    reactor.advance(2.5)
    assert driver.polls == 2                       # one at start, then the 0.5 Hz background heartbeat
    driver.interval = 0.2
    reactor.advance(2.5)
    assert driver.polls >= 6                       # 5 Hz once the driver says an operation is in flight
    poller.stop()
    before = driver.polls
    reactor.advance(5.0)
    assert driver.polls == before


def test_unit_poller_stop_unregisters_its_timer_so_reopen_does_not_leak():
    """I3: `UnitRuntime.open` builds a NEW `UnitPoller` on every open -- OPENACE_UNIT_ACCEPT, a
    renewal, and a re-identify after a replacement is accepted all do this in production. `stop()`
    must retire the OLD one's timer through `unregister_timer` rather than merely parking it with
    `update_timer(timer, NEVER)`, or every close/re-open cycle leaves one more permanently-registered
    timer sitting in the REAL reactor's timer list (upstream `unregister_timer` actually removes the
    entry; `update_timer` does not, it only reschedules it far out) -- the "one owner per timer"
    constraint, and Global Constraint 10's one-reader/one-writer-thread memory budget.

    `FakeReactor.unregister_timer` and `update_timer(timer, NEVER)` happen to leave the SAME state in
    the fake's own timer heap, so a leak is not observable by counting entries there -- this pins the
    CALL instead, exactly one `unregister_timer` per `stop()`, and zero `update_timer` calls from
    `stop()` (a mutation back to the old parking behaviour makes this fail, even though the fake's own
    bookkeeping cannot tell the two apart).
    """
    runtime = load_extra("openace_runtime")
    reactor = FakeReactor()
    calls = []
    real_unregister, real_update = reactor.unregister_timer, reactor.update_timer
    reactor.unregister_timer = lambda t: (calls.append(("unregister", id(t))), real_unregister(t))[-1]
    reactor.update_timer = lambda t, w: (calls.append(("update", id(t), w)), real_update(t, w))[-1]

    class _StubDriver:
        def poll(self):
            pass

        def next_poll_interval(self):
            return 2.0

    for _ in range(3):
        poller = runtime.UnitPoller(reactor, _StubDriver())
        poller.start()
        armed_timer_id = id(poller.timer)
        calls.clear()
        poller.stop()
        assert calls == [("unregister", armed_timer_id)]     # unregistered, never just parked
        assert poller.timer is None                # so the next open() registers a fresh one, not this one
