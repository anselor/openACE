"""The phase-1 coordinator driving a REAL ACE 2 driver over a real pty, through a Klipper reactor.

This is the integration the roadmap's step 5 asks for: device events are marshalled into the reactor,
the coordinator waits by pausing the reactor rather than sleeping, and nothing mutates coordinator state
from a transport thread.
"""
import logging
import os
import tempfile
import threading
import time

import pytest

from openace.coordinator.select import Coordinator, CoordinatorConfig
from openace.drivers.ace2 import Ace2Config, Ace2Driver
from openace.interfaces.types import HeadCapabilities, PrinterCapabilities
from openace.model.loaded import Evidence, FilamentIdentity, HeadLoad, LoadedRegistry
from openace.model.maps import DefaultToolMap
from openace.model.topology import Destination, Head, Topology, Unit
from openace.protocol.v2 import V2Framing
from openace.protocol import v2
from openace.transport.serial_port import open_port
from openace.transport.session import SerialSession
from tests.emulator.ace2_device import Ace2Device
from tests.emulator.printer_sim import PrinterSim
from tests.emulator.pty_link import PtyLink
from tests.klipper.fake_klippy import FakeReactor
from tests.klipper.loader import load_extra


class _RigTrace(logging.Handler):
    """Everything the rig did, for a failure that is not reproducible in isolation (int-18 gates 1 and 2): each log
    record and each wire request/response with wall time, fake-reactor time and thread."""

    def __init__(self):
        super().__init__(logging.DEBUG)
        self.lines = []
        self.reactor = None
        self.t0 = time.monotonic()

    def note(self, text):
        fake = self.reactor.monotonic() if self.reactor is not None else float("nan")
        self.lines.append("%9.4f wall  %9.4f fake  %-12s %s" % (time.monotonic() - self.t0, fake,
                                                                  threading.current_thread().name[:12], text))

    def emit(self, record):
        try:
            self.note("%s %s" % (record.levelname[0], record.getMessage()))
        except Exception:
            pass


@pytest.fixture
def runtime_rig(request):
    made = {}
    trace = _RigTrace()
    root = logging.getLogger()
    old_level = root.level
    root.addHandler(trace)
    root.setLevel(logging.DEBUG)

    def build(sensor=True, motion_speed_scale=40.0, firmware=None):
        runtime = load_extra("openace_runtime")
        reactor = FakeReactor()
        bridge = runtime.ReactorBridge(reactor, tick_s=0.01)
        clock = runtime.ReactorClock(reactor)
        device = Ace2Device(speed_scale=motion_speed_scale)
        if firmware is not None:
            device.FIRMWARE = firmware
        link = PtyLink(device)
        session = SerialSession("ace0", V2Framing(), lambda: open_port(link.path, "ace2"),
                                bridge.marshal, tick_s=0.01)
        driver = Ace2Driver("ace0", session, Ace2Config(assist_mode="buffer"), usb_serial="SN1")
        # Production gives transport, driver and coordinator the same reactor monotonic clock.
        # Keep that attribution contract in the fake-reactor integration too.
        session._now = clock.now
        driver._now = clock.now
        session._on_connection = driver.on_connection
        topology = Topology({"h0": Head("h0", "extruder",
                                        "filament_switch_sensor filament0" if sensor else None)},
                            {"ace0": Unit("ace0", "ace2", "usb_serial:SN1")})
        # 2026-09-24: a tool IS the route. Both slots reach h0 through the hub, so both get a tool --
        # the old rig wired slot 1 without one, and it still took part in hub arbitration.
        default_map = DefaultToolMap(32)
        default_map.assign(0, Destination("h0", "ace0", 0), topology)
        default_map.assign(1, Destination("h0", "ace0", 1), topology)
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
                         bridge=bridge, trace=trace))
        trace.reactor = reactor
        on_bytes = device.on_bytes

        def traced(data):
            out = on_bytes(data)
            seen = len(device.requests)
            for seq, cmd in device.requests[traced.seen:seen]:
                trace.note("device <- seq %s cmd %r; slots %s" % (seq, cmd, [sl.state for sl in device.slots]))
            traced.seen = seen
            trace.note("device -> %d response(s)" % len(out))
            return out
        traced.seen = 0
        device.on_bytes = traced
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
            if any(slot.state == "feeding" for slot in device.slots):
                state["reactor"].register_timer(
                    lambda et: (printer.set_sensor("h0", True), state["reactor"].NEVER)[1],
                    state["reactor"].monotonic() + 0.05)
            return out
        device._start_move = start

    try:
        yield build
    finally:
        root.removeHandler(trace)
        root.setLevel(old_level)
        failed = getattr(getattr(request.node, "rep_call", None), "failed", False)
        if failed:
            # self-explaining on the next occurrence: the whole trace, to a file and to the report
            folder = os.environ.get("OPENACE_RIG_TRACE_DIR") or tempfile.gettempdir()
            name = os.path.join(folder, "runtime-rig-%s-%d.trace" % (
                request.node.name.replace("/", "_")[:80], os.getpid()))
            try:
                with open(name, "w") as handle:
                    handle.write("\n".join(trace.lines) + "\n")
                    if made:
                        handle.write("device moves %r\n" % (made["device"].moves,))
                        handle.write("adaptive_status %r\n" % (made["coordinator"].adaptive_status,))
            except Exception:
                name = "(not written)"
            print("runtime_rig trace (%d lines) written to %s; the last 200:" % (len(trace.lines), name))
            print("\n".join(trace.lines[-200:]))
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
    assert rig["coordinator"].buffer_owners["h0"].state == "enabled"


def test_new_firmware_keeps_finite_travel_and_loads_through_feed_probe(runtime_rig):
    rig = runtime_rig(firmware="V1.1.32-style")
    coordinator, driver = rig["coordinator"], rig["driver"]
    coordinator.config.adaptive_probe_mode = "assist"
    assert driver.capabilities().measures_travel is True
    assert driver.capabilities().assist_probe_travel is False
    assert not coordinator.config.path_clear_mm
    outcome = coordinator.select_tool(0)
    assert outcome.ok, outcome
    assert rig["loaded"].get("h0").destination == Destination("h0", "ace0", 0)
    # The completed load starts regulated buffer assist; the probe itself used finite feed.
    modes = [move[2] for move in rig["device"].moves]
    assert v2.FEED_MODE_FEED in modes and modes[-1] == v2.FEED_MODE_ASSIST


def test_new_firmware_swaps_from_a_loaded_head_with_finite_discovery(runtime_rig):
    rig = runtime_rig(firmware="V1.1.32-style")
    coordinator, driver, device, printer = (rig["coordinator"], rig["driver"],
                                             rig["device"], rig["printer"])
    coordinator.config.adaptive_probe_mode = "assist"
    coordinator.identities["ace0:1"] = FilamentIdentity("PLA", "#00AAFF", 210, 60)
    device.insert(1)
    assert coordinator.select_tool(0).ok
    original_retract = printer.retract
    def retract(head, mm, op_id):
        rig["reactor"].register_timer(
            lambda et: (printer.set_sensor("h0", False), rig["reactor"].NEVER)[1],
            rig["reactor"].monotonic() + 0.02)
        return original_retract(head, mm, op_id)
    printer.retract = retract
    outcome = coordinator.select_tool(1)
    assert outcome.ok, outcome
    assert rig["loaded"].get("h0").destination == Destination("h0", "ace0", 1)
    assert driver.capabilities().measures_travel and not driver.capabilities().assist_probe_travel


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

        def set_activity_listener(self, listener):
            pass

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

        def set_activity_listener(self, listener):
            pass

    for _ in range(3):
        poller = runtime.UnitPoller(reactor, _StubDriver())
        poller.start()
        armed_timer_id = id(poller.timer)
        calls.clear()
        poller.stop()
        assert calls == [("unregister", armed_timer_id)]     # unregistered, never just parked
        assert poller.timer is None                # so the next open() registers a fresh one, not this one


def _fault_on_driver(rig, op_id, timeout=5.0):
    """Drive the real driver directly and pump until its MOTION_FAULT for `op_id` arrives."""
    from openace.interfaces.types import EventKind
    events = []
    rig["driver"].subscribe(lambda ev: events.append(ev)
                            if ev.kind == EventKind.MOTION_FAULT and ev.op_id == op_id else None)
    pump = rig["coordinator"].config.pump
    deadline = time.time() + timeout
    return events, pump, deadline


def test_a_possibly_executed_fault_refuses_selection_until_recovery_confirms_a_stop(runtime_rig):
    """Track 1, I1/I2 (U5, coordinator half): an unacknowledged move leaves a driver obligation that
    the coordinator's admission sees; OPENACE_RECOVER's confirmed stop is what clears it."""
    from openace.interfaces.types import FailureClass
    rig = runtime_rig()
    driver, device, coordinator = rig["driver"], rig["device"], rig["coordinator"]
    events, pump, deadline = _fault_on_driver(rig, "probe:feed")
    driver.config.request_timeout_s = 0.3
    device.silent_moves = 1                        # written and run, never acknowledged
    assert driver.feed(0, 20, 5.0, "probe:feed").ok
    while not events and time.time() < deadline:
        pump()
    assert events and events[0].data["failure_class"] == FailureClass.POSSIBLY_EXECUTED
    driver.config.request_timeout_s = 3.0
    rig["printer"].set_sensor("h0", False)         # the rig trips the sensor on any feed; undo it
    assert driver.stop_obligations() == (0,)
    assert "unresolved stop" in coordinator._unit_stop_refusal("ace0")
    # The next press confirms the stop itself (as OPENACE_RECOVER would) before admitting motion.
    assert coordinator.select_tool(0).ok
    assert driver.stop_obligations() == ()
    assert coordinator._unit_stop_refusal("ace0") == ""


def test_an_explicit_unit_rejection_does_not_block_selection(runtime_rig):
    from openace.interfaces.types import FailureClass
    rig = runtime_rig()
    driver, coordinator = rig["driver"], rig["coordinator"]
    events, pump, deadline = _fault_on_driver(rig, "probe:feed")
    driver._present[1] = True                      # the device has no filament in slot 1: it refuses
    assert driver.feed(1, 20, 5.0, "probe:feed").ok
    while not events and time.time() < deadline:
        pump()
    assert events and events[0].data["failure_class"] == FailureClass.NOT_SUBMITTED
    assert driver.stop_obligations() == ()
    assert coordinator._unit_stop_refusal("ace0") == ""
