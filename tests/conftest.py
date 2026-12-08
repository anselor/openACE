from openace.interfaces.types import ASSIST_BOUNDED, AssistCaps
import pytest
from openace.interfaces.types import HeadCapabilities, PrinterCapabilities, UnitCapabilities
from openace.model.topology import Head, Unit, Destination, Topology
from openace.model.maps import DefaultToolMap
from openace.model.loaded import Evidence, FilamentIdentity, HeadLoad, LoadedRegistry
from openace.model.expectations import ExpectationSet
from openace.coordinator.select import Coordinator, CoordinatorConfig
from tests.emulator.clock import FakeClock
from tests.emulator.unit_sim import UnitSim
from tests.emulator.printer_sim import PrinterSim

UCAPS = UnitCapabilities(rfid=True, dryer=True, max_feed_mm=3000, max_feed_s=120.0,
                         concurrent_slots=False, stop_survives_disconnect=False,
                         assist=AssistCaps(kind=ASSIST_BOUNDED, bounded=True))


def build_rig(second_unit=False):
    """h0<-ace0:0,1; h1<-ace0:2,3 (plus ace1:0 when second_unit); h2 direct. Heads start VERIFIED EMPTY."""
    clock = FakeClock()
    units = {"ace0": Unit("ace0", "ace2", "usb_serial:X")}
    if second_unit:
        units["ace1"] = Unit("ace1", "ace", "usb_path:1-1.4")
    topo = Topology({"h0": Head("h0", "extruder", "s0"), "h1": Head("h1", "extruder1", "s1"),
                     "h2": Head("h2", "extruder2", "s2")}, units)
    # 2026-09-24: a tool IS the route. There is no separate wiring step; declaring each tool declares
    # which head its slot reaches, and the routes are derived from the tools. Same numbering as before:
    # T0,T1 = h0 <- ace0:0,1; T2,T3 = h1 <- ace0:2,3; [T4 = h1 <- ace1:0]; last = h2 by hand.
    tools = [Destination("h0", "ace0", 0), Destination("h0", "ace0", 1),
             Destination("h1", "ace0", 2), Destination("h1", "ace0", 3)]
    if second_unit:
        tools.append(Destination("h1", "ace1", 0))
    tools.append(Destination("h2"))
    default = DefaultToolMap()
    for tool, d in enumerate(tools):
        default.assign(tool, d, topo)
    identities = {"ace0:%d" % i: FilamentIdentity("PLA", "#%02X0000" % (40 * i), 210, 60) for i in range(4)}
    if second_unit:
        identities["ace1:0"] = FilamentIdentity("PETG", "#00FF00", 240, 80)
    identities["h2"] = FilamentIdentity("ABS", "#101010", 250, 100)
    loaded = LoadedRegistry(["h0", "h1", "h2"])
    loaded.set("h0", HeadLoad.empty(Evidence.TOOLHEAD_SENSOR))
    loaded.set("h1", HeadLoad.empty(Evidence.TOOLHEAD_SENSOR))
    # Capture (D6): every sensor-guided ACE load takes the filament from the inlet switch to the gear
    # nip in alternating whole-millimetre steps, so the rig measures 23 mm, steps 5 and has the
    # `capture:<head>:5` qualification recorded -- 5,5,5,5,3 on every first load.
    pcaps = PrinterCapabilities({h: HeadCapabilities(True, True, True, 0.4, capture_mm=23, capture_step_mm=5) for h in ("h0", "h1", "h2")})
    printer = PrinterSim(clock, pcaps, ["h0", "h1", "h2"], heat_rate_c_s=100.0, select_s=2.0)
    printer.set_sensor("h2", True)                      # direct head has filament
    sims = {}
    for uid, u in units.items():
        sim = UnitSim(uid, clock, UCAPS, feed_rate_mm_s=100.0)
        for slot in range(u.slots):
            key = "%s:%d" % (uid, slot)
            if key in identities:
                sim.insert(slot, identities[key])
                sim.filament_reaches_head_at_mm[slot] = 300
        sims[uid] = sim
    sims["ace0"].link_printer(printer, {0: "h0", 1: "h0", 2: "h1", 3: "h1"})
    if second_unit:
        sims["ace1"].link_printer(printer, {0: "h1"})
    cfg = CoordinatorConfig(load_attempts=1, pump=lambda: clock.advance(0.05),   # one attempt: retries have their own tests
                           
                            path_clear_mm={"%s:%d" % (u, i): 50 for u in units for i in range(4)})
    coord = Coordinator(topo, default, loaded, identities, sims, printer, clock, cfg)
    coord.set_job(None, ExpectationSet())
    return dict(clock=clock, topo=topo, default=default, identities=identities, loaded=loaded,
                printer=printer, unit=sims["ace0"], units=sims, coord=coord)


@pytest.fixture
def rig():
    return build_rig()


@pytest.fixture
def rig2():
    return build_rig(second_unit=True)



@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    """Each phase's report on the item (`rep_setup`, `rep_call`, `rep_teardown`): a fixture's teardown can tell
    whether its test failed (the runtime rig dumps its trace then)."""
    outcome = yield
    report = outcome.get_result()
    setattr(item, "rep_" + report.when, report)
