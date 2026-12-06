"""ZR-Ultra Printer adapter: vendor macros, preserved selection, non-blocking heating, sensor polling."""
import pytest

from openace.interfaces.types import EventKind
from openace.model.topology import Head, Topology, Unit
from openace.interfaces.printer import PrinterHead, PrinterHeads
from tests.klipper.fake_klippy import FakeFilamentSwitchSensor, FakeHall, make_printer
from tests.klipper.loader import load_extra

ALL_ACTIONS = ("change_tool", "park", "unload_prep", "purge", "wipe", "purge_units",
               "toolhead_sensor:h0", "toolhead_sensor:h1", "heat_while_docked") + tuple(
    "tip_shape:%s:%s" % (head, cls) for head in ("h0", "h1")
    for cls in ("pla", "petg", "abs", "soft"))

CONFIG = """
[save_variables]
filename: {sv}

[openace]
printer_adapter: zr_ultra

[gcode_macro _CHANGE_TOOL]
gcode: RESPOND MSG="vendor change tool"

[gcode_macro _OPENACE_VENDOR_T0]
gcode: RESPOND MSG="vendor select 0"

[gcode_macro _OPENACE_VENDOR_T1]
gcode: RESPOND MSG="vendor select 1"

# Vendor contracts. Full MATERIAL detection/temperature behavior is rendered from the captured
# fixture in test_zr_ultra_macros; this rig uses minimal callback stubs.
[gcode_macro PARK_CURRENT_TOOL]
gcode: RESPOND MSG="unlocked into the dock"

[gcode_macro WIPE_NOZZLE]
gcode: RESPOND MSG="wiped"

[gcode_macro _TIP_SHAPE_RETRACT]
variable_result: ''
gcode: RESPOND MSG="tip shaped (detection wrapper)"

[gcode_macro _TIP_SHAPE_MOVES]
gcode: RESPOND MSG="tip shaped"

# openACE's own macros, as config/openace-zr_ultra.cfg installs them (bodies are not rendered by the
# fake; tests that need a body drive it through `on_call`).
[gcode_macro _OPENACE_ZRU_PARK]
variable_park_x: -13
variable_park_y: 285
gcode: RESPOND MSG="parked"

[gcode_macro _OPENACE_ZRU_EXTRUDE]
gcode: RESPOND MSG="extruded"

[gcode_macro _OPENACE_ZRU_RETRACT]
gcode: RESPOND MSG="retracted"

[gcode_macro _OPENACE_ZRU_PURGE]
variable_load_mm: 100
gcode: RESPOND MSG="purged"

[gcode_macro RESPOND]
gcode:

[extruder]
min_extrude_temp: 175
max_extrude_only_distance: 1000
max_extrude_only_velocity: 120
max_temp: 300

[extruder1]
min_extrude_temp: 175
max_extrude_only_distance: 1000
max_extrude_only_velocity: 120
max_temp: 300
"""


class Ownership:
    def __init__(self, handlers):
        self.own = True
        self.vendor_handlers = handlers


class Primitive:
    def __init__(self, printer):
        self.printer = printer
        self.calls = []

    def heat_physical(self, index, temp, wait):
        self.calls.append((index, temp, wait))
        name = "extruder" if index == 0 else "extruder%d" % index
        self.printer.lookup_object("heaters").set_temperature(name, temp, wait)


class Store:
    def __init__(self, topology):
        self.topology = topology


class Host:
    """The slice of `OpenACE` the printer adapter is allowed to see (its documented host contract)."""

    def __init__(self, printer, topology, handlers):
        self.printer = printer
        self.gcode = printer.lookup_object("gcode")
        self.reactor = printer.get_reactor()
        self.store = Store(topology)
        self.ownership = Ownership(handlers)
        self.heater_primitive = Primitive(printer)
        self.heater_routing = "routed"
        self.heater_routing_reason = "verified"

    def head_nozzle(self, head_id):
        return 0.4


def build_rig(tmp_path, notify=True, verified=ALL_ACTIONS, docked=(False, False), fallback_poll_hz=0.0,
              hall=4000, capture_mm=None, hot=True, capture_step_mm=None):
    """`docked` is the ZR-Ultra's own polarity (D3): True = the tool is IN ITS DOCK. Both heads start
    on the carriage as far as their switches say, the hall reads inside the vendor's band, and the
    hotend is at temperature so the actions that check it can run."""
    printer, _config = make_printer(CONFIG.format(sv=tmp_path / "vars.cfg"),
                                    extruders=("extruder", "extruder1"))
    topology = Topology({"h0": Head("h0", "extruder", "filament_switch_sensor filament0"),
                         "h1": Head("h1", "extruder1", "filament_switch_sensor filament1")},
                        {"ace0": Unit("ace0", "ace2", "usb_serial:SN1")})
    printer.add_object("filament_switch_sensor filament0", FakeFilamentSwitchSensor(False, notify))
    printer.add_object("filament_switch_sensor filament1", FakeFilamentSwitchSensor(False, notify))
    printer.add_object("filament_switch_sensor docked0", FakeFilamentSwitchSensor(docked[0]))
    printer.add_object("filament_switch_sensor docked1", FakeFilamentSwitchSensor(docked[1]))
    if hall is not None:
        printer.add_object("custom_hall", FakeHall(hall))
    if hot:
        heaters = printer.lookup_object("heaters")
        for name in ("extruder", "extruder1"):
            heaters.set_temperature(name, 210.0, False)
        heaters._advance_temperatures(10.0)
    host = Host(printer, topology, {0: "_OPENACE_VENDOR_T0", 1: "_OPENACE_VENDOR_T1"})
    module = load_extra("openace_printer_zr_ultra")
    heads = PrinterHeads(PrinterHead(h.id, h.extruder, h.extruder_index, h.toolhead_sensor)
                         for h in topology.heads.values())
    adapter = module.make_printer(host, fallback_poll_hz=fallback_poll_hz,
                                  heads=heads,
                                  dock_sensors={"h0": "filament_switch_sensor docked0",
                                                "h1": "filament_switch_sensor docked1"},
                                  capture_mm={"h0": 23, "h1": 23} if capture_mm is None else capture_mm,
                                  capture_step_mm=capture_step_mm)
    events = []
    adapter.subscribe(events.append)
    adapter.start()
    return dict(printer=printer, host=host, adapter=adapter, events=events,
                reactor=printer.get_reactor(), module=module)


@pytest.fixture
def rig_factory(tmp_path):
    made = []

    def build(**kwargs):
        rig = build_rig(tmp_path, **kwargs)
        made.append(rig)
        return rig
    yield build
    for rig in made:
        rig["adapter"].stop()


@pytest.fixture
def rig(rig_factory):
    return rig_factory()


def kinds(events, kind):
    return [e for e in events if e.kind == kind]


def test_selection_calls_change_tool_with_the_physical_index_exactly_once(rig):
    """R2: the vendor T<n> macro maps through box_modify_t, so the primitive is `_CHANGE_TOOL T=<phys>`."""
    printer, adapter = rig["printer"], rig["adapter"]
    change = printer.lookup_object("gcode_macro _CHANGE_TOOL")
    vendor_t1 = printer.lookup_object("gcode_macro _OPENACE_VENDOR_T1")
    printer.lookup_object("toolhead").set_extruder("extruder1")
    assert adapter.select_head("h1", "op-1").ok
    assert len(change.calls) == 1 and change.calls[0].get("T") == "1"   # the PHYSICAL index
    assert vendor_t1.calls == []                                        # the mapping macro is not used
    selected = kinds(rig["events"], EventKind.HEAD_SELECTED)
    assert len(selected) == 1 and selected[0].data["head"] == "h1"


def test_selection_does_not_touch_box_modify_t(rig_factory):
    """R2-narrowed: `_CHANGE_TOOL` updates vendor state by design; `box_modify_t*` is not part of it."""
    rig = rig_factory()
    sv = rig["printer"].lookup_object("save_variables")
    rig["printer"].lookup_object("gcode").run("SAVE_VARIABLE VARIABLE=box_modify_t0 VALUE=3")
    rig["printer"].lookup_object("gcode").run("SAVE_VARIABLE VARIABLE=box_modify_t1 VALUE=0")
    saved = dict(sv.allVariables)      # a NON-identity vendor map, held in the REAL save_variables
    rig["printer"].lookup_object("toolhead").set_extruder("extruder1")
    assert rig["adapter"].select_head("h1", "op-1").ok
    assert sv.allVariables == saved


def test_selection_fails_when_the_dock_sensor_does_not_agree(rig_factory):
    """R3: the extruder being active is not evidence that the head is latched. D3: `docked1` True
    means h1 is still IN ITS DOCK."""
    rig = rig_factory(docked=(False, True))
    rig["printer"].lookup_object("toolhead").set_extruder("extruder1")
    assert rig["adapter"].select_head("h1", "op-1").ok
    failed = kinds(rig["events"], EventKind.ACTION_FAILED)
    assert failed and "docked1' reads True: tool is in its dock" in failed[0].data["reason"]
    assert not kinds(rig["events"], EventKind.HEAD_SELECTED)


def test_selection_fails_when_the_printer_does_not_end_up_on_that_head(rig):
    """The vendor macro ran, but `_CHANGE_TOOL` left another extruder active: that is a failure."""
    adapter = rig["adapter"]
    assert adapter.select_head("h1", "op-1").ok               # issued
    failed = kinds(rig["events"], EventKind.ACTION_FAILED)
    assert failed and "reports h0 active" in failed[0].data["reason"]
    assert not kinds(rig["events"], EventKind.HEAD_SELECTED)


def test_an_action_waits_for_the_moves_the_macro_only_queued(rig):
    """R3: a macro returns when its moves are QUEUED, so `wait_moves()` is the barrier before DONE."""
    toolhead = rig["printer"].lookup_object("toolhead")
    order = []
    original = toolhead.wait_moves
    toolhead.wait_moves = lambda: (order.append("wait"), original())[1]
    rig["printer"].lookup_object("gcode_macro _OPENACE_ZRU_PARK").on_call = \
        lambda gcmd: order.append("macro")
    assert rig["adapter"].park("h0", "op-1:park").ok
    assert order == ["macro", "wait"]                        # the barrier came after the script
    assert kinds(rig["events"], EventKind.ACTION_DONE)


def test_a_shutdown_before_the_moves_finish_is_a_failure_not_a_completion(rig):
    """R3: never DONE when the machine stopped part-way through."""
    printer = rig["printer"]
    toolhead = printer.lookup_object("toolhead")
    toolhead.wait_moves = lambda: printer.invoke_shutdown("heater fault mid-move")
    assert rig["adapter"].park("h0", "op-1:park").ok
    assert not kinds(rig["events"], EventKind.ACTION_DONE)
    failed = kinds(rig["events"], EventKind.ACTION_FAILED)
    assert failed and "shut down before the move completed" in failed[0].data["reason"]


def test_an_abort_raised_after_wait_moves_returns_is_a_failure_not_a_completion(rig):
    """I3, Global Constraint 18: the abort flag is checked immediately after `wait_moves()` returns,
    before any further action is issued -- so the check has to run there and nowhere else. Deleting
    the post-`wait_moves()` check in `_run_script` must fail this test."""
    printer, adapter = rig["printer"], rig["adapter"]
    toolhead = printer.lookup_object("toolhead")
    original = toolhead.wait_moves

    def wait_then_abort():
        original()
        adapter.abort_check = lambda: "stop requested mid-park"

    toolhead.wait_moves = wait_then_abort
    assert adapter.park("h0", "op-1:park").ok
    assert not kinds(rig["events"], EventKind.ACTION_DONE)
    failed = kinds(rig["events"], EventKind.ACTION_FAILED)
    assert failed and "aborted after the moves completed" in failed[0].data["reason"]


def test_heating_does_not_block_and_readiness_arrives_from_the_poll(rig):
    adapter, reactor = rig["adapter"], rig["reactor"]
    assert adapter.set_temp("h0", 210.0, "op-1:heat").ok
    assert rig["host"].heater_primitive.calls == [(0, 210.0, False)]   # never the waiting form
    assert not kinds(rig["events"], EventKind.HEATER_READY)            # nothing pretended to be ready
    heaters = rig["printer"].lookup_object("heaters")
    heaters._advance_temperatures(10.0)                                # the heater reaches target
    reactor.advance(0.5)
    ready = kinds(rig["events"], EventKind.HEATER_READY)
    assert ready and ready[0].op_id == "op-1:heat" and ready[0].data["target"] == 210.0


def test_configured_ready_band_reaches_the_adapter(rig_factory):
    """I1: a band tighter than the hard-wired default must not make the heat stage report ready
    early against a real coordinator band -- so the value has to actually reach the adapter."""
    rig = rig_factory()
    assert rig["adapter"].ready_band_c == 2.0                # default, when nothing overrides it
    module = rig["module"]
    tight = module.make_printer(rig["host"], ready_band_c=0.25, heads=rig["adapter"].heads)
    assert tight.ready_band_c == 0.25


def test_end_operation_drops_the_heat_watch_it_never_resolved(rig):
    """I2: an unreachable target (an aborted or failed change whose cancel policy cools the head)
    must not leave the 5 Hz poll timer armed for the life of the session (Global Constraint 10)."""
    adapter, reactor = rig["adapter"], rig["reactor"]
    adapter.begin_operation(5.0)
    assert adapter.set_temp("h0", 210.0, "op-1:heat").ok
    heaters = rig["printer"].lookup_object("heaters")
    heaters.set_temperature("extruder", 0.0, False)          # the cancel policy cools the head instead
    adapter.end_operation()
    assert adapter._heat_watch == {}
    assert adapter._poll_timer["wake"] == reactor.NEVER


def test_filament_arrival_reaches_openace_on_the_klipper_callback_not_on_a_tick(rig):
    """Sensor-guided feeding stops on this observation, so it may not wait for a sampling tick.

    The reactor is never advanced in this test: if the event only arrived on a poll, nothing would be
    emitted at all.
    """
    adapter = rig["adapter"]
    assert adapter.sensor_modes() == {"h0": "event", "h1": "event"}
    assert adapter.snapshot().sensors["h0"] is False
    rig["printer"].lookup_object("filament_switch_sensor filament0").set(True)
    changed = kinds(rig["events"], EventKind.SENSOR_CHANGED)
    assert changed and changed[-1].data == {"head": "h0", "present": True, "source": "event"}
    assert adapter.snapshot().sensors["h0"] is True


def test_chaining_leaves_the_vendor_callback_working_and_restores_it_on_stop(rig):
    """Additive: the vendor's own runout logic still runs, and stop() puts its object back."""
    sensor = rig["printer"].lookup_object("filament_switch_sensor filament0")
    original = type(sensor.runout_helper).note_filament_present
    sensor.set(True)
    assert sensor.runout_helper.notes == [True]            # the vendor callback ran first
    assert sensor.runout_helper.filament_present is True
    rig["adapter"].stop()
    assert sensor.runout_helper.note_filament_present.__func__ is original
    before = len(kinds(rig["events"], EventKind.SENSOR_CHANGED))
    sensor.set(False)
    assert len(kinds(rig["events"], EventKind.SENSOR_CHANGED)) == before   # unsubscribed


def test_a_sensor_with_no_callback_falls_back_to_sampling_only_when_it_is_configured(rig_factory):
    """R12: sampling is an opt-in fallback bounded to an operation, not something that just happens."""
    rig = rig_factory(notify=False, fallback_poll_hz=5.0)
    adapter, reactor = rig["adapter"], rig["reactor"]
    assert adapter.sensor_modes()["h0"] == "sampled"
    rig["printer"].lookup_object("filament_switch_sensor filament0").set(True)
    assert not kinds(rig["events"], EventKind.SENSOR_CHANGED)      # no hook, and nothing is in flight
    adapter.begin_operation(5.0)
    reactor.advance(1.0)
    changed = kinds(rig["events"], EventKind.SENSOR_CHANGED)
    assert changed and changed[-1].data["source"] == "sampled"
    adapter.end_operation()
    assert adapter._poll_timer["wake"] == reactor.NEVER


def test_the_fallback_rate_is_capped_at_10_hz(rig_factory):
    """Global Constraints, R12: sampling is capped at 10 Hz regardless of what is configured."""
    rig = rig_factory(notify=False, fallback_poll_hz=1000.0)
    assert rig["adapter"].fallback_poll_s == pytest.approx(1.0 / 10.0)


def test_sampling_never_runs_outside_an_operation_even_with_the_poll_timer_armed(rig_factory):
    """R12: a preheat arms the poll timer for HEATER_READY alone; that must not make presence
    sampling run too, because no operation -- and so no bounded lifetime -- is in flight."""
    rig = rig_factory(notify=False, fallback_poll_hz=5.0)
    adapter, reactor = rig["adapter"], rig["reactor"]
    assert adapter.set_temp("h0", 210.0, "op-1:heat").ok       # arms the timer; no begin_operation
    rig["printer"].lookup_object("filament_switch_sensor filament0").set(True)
    reactor.advance(1.0)
    assert not kinds(rig["events"], EventKind.SENSOR_CHANGED)


def test_an_unconfigured_fallback_never_samples_a_sensor(rig_factory):
    rig = rig_factory(notify=False)                                # no fallback rate configured
    rig["adapter"].begin_operation(5.0)
    rig["printer"].lookup_object("filament_switch_sensor filament0").set(True)
    rig["reactor"].advance(1.0)
    assert not kinds(rig["events"], EventKind.SENSOR_CHANGED)
    # It is still visible on demand: a fresh read, not a cached one (R12).
    assert rig["adapter"].snapshot().sensors["h0"] is True


def test_an_idle_printer_runs_no_openace_timer(rig):
    """R12: no idle sensor timer at all. The reactor has nothing armed until an operation starts."""
    adapter, reactor = rig["adapter"], rig["reactor"]
    assert adapter._poll_timer["wake"] == reactor.NEVER
    adapter.begin_operation(5.0)
    assert adapter._poll_timer["wake"] != reactor.NEVER
    nxt = adapter._poll(reactor.monotonic())
    assert nxt - reactor.monotonic() == pytest.approx(rig["module"].ACTIVE_POLL_S)
    adapter._fast_until = 0.0
    assert adapter._poll(reactor.monotonic()) == reactor.NEVER     # nothing in flight: arm nothing


def test_a_sensor_is_never_hooked_twice(rig):
    """R12: `start()` is idempotent; chaining the same callback twice would double every observation."""
    helper = rig["printer"].lookup_object("filament_switch_sensor filament0").runout_helper
    once = helper.note_filament_present
    rig["adapter"].start()
    rig["adapter"].start()
    assert helper.note_filament_present is once
    helper.note_filament_present(0.0, True)
    assert len(kinds(rig["events"], EventKind.SENSOR_CHANGED)) == 1


def test_park_and_finish_load_call_the_configured_macros(rig):
    printer, adapter = rig["printer"], rig["adapter"]
    assert adapter.park("h0", "op-1:park").ok
    assert adapter.finish_load("h0", 42.0, "op-1:finish_load").ok
    assert printer.lookup_object("gcode_macro _OPENACE_ZRU_PARK").calls
    assert not printer.lookup_object("gcode_macro PARK_CURRENT_TOOL").calls   # D5: never the unlock
    assert not printer.lookup_object("gcode_macro _TIP_SHAPE_RETRACT").calls  # TIP-01: never the vendor's
    purge = printer.lookup_object("gcode_macro _OPENACE_ZRU_PURGE").calls[0]
    assert purge.get("PURGE") == "42.0"
    assert printer.lookup_object("gcode_macro WIPE_NOZZLE").calls
    done = [e.data["op"] for e in kinds(rig["events"], EventKind.ACTION_DONE)]
    assert done == ["park", "finish_load"]
    assert kinds(rig["events"], EventKind.ACTION_DONE)[-1].data["extrusion"] == {
        "extruded_mm": None, "complete": True, "source": "unsupported"}


def test_finish_load_reports_macro_extrusion_and_excludes_wipe(rig):
    macro = rig["printer"].lookup_object("gcode_macro _OPENACE_ZRU_PURGE")
    macro.variables["openace_extruded_mm"] = -1
    macro.on_call = lambda _gcmd: macro.variables.__setitem__("openace_extruded_mm", 117.5)
    wipe = rig["printer"].lookup_object("gcode_macro WIPE_NOZZLE")
    wipe.on_call = lambda _gcmd: None
    assert rig["adapter"].finish_load("h0", 42.0, "op-report").ok
    done = kinds(rig["events"], EventKind.ACTION_DONE)[-1].data
    assert done["extrusion"] == {"extruded_mm": 117.5, "complete": True,
                                  "source": "purge_macro"}


def test_finish_load_failure_keeps_partial_extrusion_report(rig):
    macro = rig["printer"].lookup_object("gcode_macro _OPENACE_ZRU_PURGE")
    macro.variables["openace_extruded_mm"] = -1
    def partial(_gcmd):
        macro.variables["openace_extruded_mm"] = 100
        raise RuntimeError("purge failed after load push")
    macro.on_call = partial
    # An unknown Python exception reaches the host's internal-error policy after
    # the barrier/modal cleanup. The published partial-extrusion evidence survives.
    with pytest.raises(RuntimeError, match="purge failed after load push"):
        rig["adapter"].finish_load("h0", 42.0, "op-partial")
    failed = kinds(rig["events"], EventKind.ACTION_FAILED)[-1].data
    assert failed["extrusion"] == {"extruded_mm": 100.0, "complete": False,
                                    "source": "purge_macro"}


def test_a_missing_vendor_macro_is_a_named_refusal_not_a_silent_skip(rig):
    adapter = rig["adapter"]
    adapter.macros["park"] = "NO_SUCH_MACRO"
    result = adapter.park("h0", "op-1:park")
    assert not result.ok and "NO_SUCH_MACRO" in result.reason and "park_macro" in result.reason
    assert not kinds(rig["events"], EventKind.ACTION_DONE)


def test_finish_load_refuses_rather_than_loading_without_a_purge(rig):
    adapter = rig["adapter"]
    adapter.macros["wipe"] = "NO_SUCH_MACRO"
    result = adapter.finish_load("h0", 10.0, "op-1:finish_load")
    assert not result.ok and "wipe" in result.reason
    assert not rig["printer"].lookup_object("gcode_macro _OPENACE_ZRU_PURGE").calls   # nothing ran


def test_preflight_names_everything_missing_before_a_change_begins(rig_factory):
    """R13: nothing unavailable may be discovered mid-change, with filament in a hot nozzle."""
    rig = rig_factory()
    assert rig["adapter"].preflight() == []
    rig["adapter"].macros["park"] = "NO_SUCH_MACRO"
    assert any("NO_SUCH_MACRO" in p for p in rig["adapter"].preflight())


def test_capabilities_are_live_facts(rig_factory):
    """Operator 2026-09-22: capabilities come from what is configured and present, never from tokens.
    `heat_while_docked` is the ZR-Ultra target's own fact, gated only by a working heater primitive."""
    rig = rig_factory()
    caps = rig["adapter"].capabilities()
    assert caps.heads["h0"].toolhead_sensor and caps.heads["h0"].tip_shaping
    assert caps.heads["h0"].heat_while_docked
    rig["adapter"].macros["unload_prep"] = "NO_SUCH_MACRO"        # TIP-01: no macro is involved any more
    assert rig["adapter"].capabilities().heads["h0"].tip_shaping
    rig["host"].heater_primitive = None
    assert rig["adapter"].capabilities().heads["h0"].heat_while_docked is False


def test_the_sensor_hook_is_restored_only_when_ours_is_still_on_top(rig):
    """R24: restoring blindly would discard an add-on that wrapped the same callback after openACE."""
    helper = rig["printer"].lookup_object("filament_switch_sensor filament0").runout_helper
    ours = helper.note_filament_present
    later = []

    def someone_elses(*args):
        later.append(args)
        return ours(*args)

    helper.note_filament_present = someone_elses          # another add-on chains on top of openACE
    rig["adapter"].stop()
    assert helper.note_filament_present is someone_elses  # left alone; not silently unhooked
    helper.note_filament_present(0.0, True)
    assert later                                          # and it still works


# ------------------------------------------------- final-review fixes (I1, I2, M3)


def test_an_abort_landing_mid_macro_still_runs_the_motion_barrier(rig):
    """I1, Global Constraint 18: the barrier runs before the abort is acted on.

    `run_script_from_command` returns as soon as the vendor macro's moves are QUEUED. Returning on the
    abort at that point declares the action aborted -- and runs openACE's abort bookkeeping, ACE stop
    confirmation included -- while the toolhead is still moving. Deleting `wait_moves()` from
    `_run_script`, or returning before it when the flag is set, must fail this test.
    """
    printer, adapter = rig["printer"], rig["adapter"]
    toolhead = printer.lookup_object("toolhead")
    order = []
    original = toolhead.wait_moves
    toolhead.wait_moves = lambda: (order.append("wait_moves"), original())[1]
    park = printer.lookup_object("gcode_macro _OPENACE_ZRU_PARK")
    park.on_call = lambda gcmd: (order.append("macro"),
                                 setattr(adapter, "abort_check", lambda: "stop requested mid-macro"))
    assert adapter.park("h0", "op-1:park").ok
    assert order == ["macro", "wait_moves"], "the abort skipped the motion barrier"
    assert not kinds(rig["events"], EventKind.ACTION_DONE)
    failed = kinds(rig["events"], EventKind.ACTION_FAILED)
    assert failed and "aborted while park was running" in failed[0].data["reason"]


def test_stopping_the_adapter_unregisters_its_poll_timer(rig):
    """M3: `UnitPoller.stop` states the rule -- a parked timer is still a registered timer."""
    reactor, adapter = rig["reactor"], rig["adapter"]
    timer = adapter._poll_timer
    assert timer is not None
    unregistered, parked = [], []
    reactor.unregister_timer = lambda t: unregistered.append(t)
    reactor.update_timer = lambda t, wake: parked.append((t, wake))
    adapter.stop()
    assert unregistered == [timer], "the timer was parked, not unregistered"
    assert parked == []
    assert adapter._poll_timer is None               # so a restart registers one, not a second


def test_every_head_sensor_change_is_logged_with_the_head_reading_and_source(rig, caplog):
    """TIP-02 §6 step 1: one INFO line per head-sensor change, the head as a person names it."""
    import logging
    caplog.set_level(logging.INFO)
    sensor = rig["printer"].lookup_object("filament_switch_sensor filament1")
    sensor.set(True)
    sensor.set(True)                                  # no change: no line
    sensor.set(False)
    lines = [r.getMessage() for r in caplog.records
             if r.levelno == logging.INFO and "head sensor" in r.getMessage()]
    assert len(lines) == 2, lines
    assert "Head 2 (h1)" in lines[0] and "filament" in lines[0] and "source event" in lines[0]
    assert "Head 2 (h1)" in lines[1] and "clear" in lines[1]


def test_the_extruder_position_comes_from_motion_report_for_the_active_head_only(rig):
    """TIP-02 §6 step 1: the inlet-edge stop log reads the live extruder position; None when the head
    is not the active one or Klipper has no motion report."""
    adapter = rig["adapter"]
    assert adapter.extruder_position("h0") is None           # no motion_report object

    class Report:
        def get_status(self, eventtime):
            return {"live_position": [1.0, 2.0, 3.0, -41.5]}
    rig["printer"].add_object("motion_report", Report())
    active = adapter.snapshot().active_head
    other = "h1" if active == "h0" else "h0"
    assert adapter.extruder_position(active) == -41.5
    assert adapter.extruder_position(other) is None
