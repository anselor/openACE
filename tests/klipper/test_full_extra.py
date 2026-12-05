"""The whole extra, booted through `load_config` and `klippy:ready`, against emulated units (R1).

Nothing here reaches inside the extra to wire a coordinator by hand: the runtime is composed the way it
is on a printer, each unit gets the driver its configured generation calls for, and a selection travels
the real path -- `OPENACE_SELECT` resolves the destination once, hands it to the coordinator, and the
coordinator never looks a tool up again.
"""
from tests.klipper.klipper_helpers import remembered
import logging
import time

import pytest

from openace.model.loaded import Evidence, FilamentIdentity, HeadLoad
from openace.model.topology import Destination
from tests.binding.test_publisher import MemTransport
from tests.emulator.ace1_device import Ace1Device
from tests.emulator.ace2_device import Ace2Device
from tests.emulator.pty_link import PtyLink
from tests.klipper.tool_helpers import define_tools, heads_of
from tests.klipper.fake_klippy import FakeCommandError, FakeFilamentSwitchSensor, FakeHall, make_printer
from tests.klipper.loader import load_extra

CFG = """
[save_variables]
filename: {sv}

[gcode_macro _CHANGE_TOOL]
gcode:
    RESPOND MSG="change tool"
[gcode_macro _OPENACE_ZRU_PARK]
variable_park_x: -13
variable_park_y: 80
gcode:
    RESPOND MSG="park"
[gcode_macro _OPENACE_ZRU_PURGE]
variable_load_mm: 100
gcode:
    RESPOND MSG="purge"
[gcode_macro _OPENACE_ZRU_EXTRUDE]
gcode:
    RESPOND MSG="extrude"
[gcode_macro _OPENACE_ZRU_RETRACT]
gcode:
    RESPOND MSG="retract"
[gcode_macro WIPE_NOZZLE]
gcode:
    RESPOND MSG="wipe"
# The screen's own tip-shaping macro is registered here on purpose: openACE never calls it (TIP-01, T9).
[gcode_macro _TIP_SHAPE_RETRACT]
variable_result: 'pla'
gcode: RESPOND MSG="full tip shape"
[gcode_macro _TIP_SHAPE_MOVES]
gcode:
    RESPOND MSG="tip shape"

[extruder]
min_extrude_temp: 175
max_extrude_only_distance: 1000
max_temp: 300
[extruder1]
min_extrude_temp: 175
max_extrude_only_distance: 1000
max_temp: 300
[gcode_macro RESPOND]
gcode:

# A real printer has one (Fluidd's, typically); openACE wraps whatever is registered.
[gcode_macro CANCEL_PRINT]
gcode:
    RESPOND MSG="vendor cancel"

[gcode_macro M104]
rename_existing: M99104
gcode:
    M99104 {{{{ rawparams }}}}
[gcode_macro M109]
rename_existing: M99109
gcode:
    M99109 {{{{ rawparams }}}}

[openace]
printer_adapter: zr_ultra
max_virtual_tools: 8
own_tool_commands: false
{extra}

[openace_head h0]
extruder: extruder
toolhead_sensor: filament_switch_sensor filament0
dock_sensor: filament_switch_sensor docked0
capture_mm: 10

[openace_head h1]
extruder: extruder1
toolhead_sensor: filament_switch_sensor filament1
dock_sensor: filament_switch_sensor docked1
capture_mm: 10

[openace_unit {unit_id}]
generation: {generation}
assist_mode: {assist_mode}
usb_serial: {serial}
"""


class Rig:
    """One booted extra with one emulated unit on a real pty."""

    #: What a fully qualified install has recorded. A test that needs an UNqualified sensor -- the
    #: state the ZR-Ultra was actually in on the machine -- passes its own `verified` instead.
    #: RB-14: a test module that exercises the start-macro REPLAY path (the U1, a target whose
    #: policy is replay, or the ZR-U before the hold) sets this to {} through `replay_start_policy`.
    #: None keeps the target's own policy (the ZR-U holds inside START_PRINT).
    START_HOLD_POLICY = None

    VERIFIED = ("change_tool, park, unload_prep, purge, wipe, purge_units, toolhead_sensor:h0, "
                "toolhead_sensor:h1, heat_while_docked, capture:h0:5, capture:h1:5, "
                "assist_buffer:ace0:0, assist_buffer:ace0:1, assist_buffer:ace0:2, assist_buffer:ace0:3")

    def __init__(self, tmp_path, generation="ace2", motion="true", serial="SN1", extra="",
                 verified=None, assist_mode=None, check_shipped_macros=False):
        self.device = Ace2Device() if generation == "ace2" else Ace1Device()
        self.link = PtyLink(self.device)
        self.device.insert(0, material="PLA")
        effective_verified = self.VERIFIED if verified is None else verified
        if generation == "ace":
            effective_verified = ",".join(t for t in effective_verified.split(",") if not t.strip().startswith("assist_buffer:"))
        text = CFG.format(sv=tmp_path / "vars.cfg", motion=motion, generation=generation, assist_mode=assist_mode or ("buffer" if generation == "ace2" else "disabled"),
                          serial=serial, unit_id="ace0", extra=extra,
                          verified=effective_verified)
        self.printer, config = make_printer(text, extruders=("extruder", "extruder1"))
        self.printer.add_object("filament_switch_sensor filament0", FakeFilamentSwitchSensor(False))
        self.printer.add_object("filament_switch_sensor filament1", FakeFilamentSwitchSensor(False))
        # ZR-Ultra polarity (D3): `docked<n>` True = the tool is IN ITS DOCK. h0 is on the carriage
        # (its extruder is the active one), h1 is docked, and the hall reads inside the vendor's band.
        self.printer.add_object("filament_switch_sensor docked0", FakeFilamentSwitchSensor(False))
        self.printer.add_object("filament_switch_sensor docked1", FakeFilamentSwitchSensor(True))
        self.printer.add_object("custom_hall", FakeHall(4000))
        self.module = load_extra()
        # The fake reactor advances virtual time only when paused, while the emulated device runs on
        # wall time. Spending a little real time per pump keeps the coordinator's deadlines and the
        # device's motion on the same clock; on a printer both are wall time already.
        runtime = self.module.runtime
        original_pump = runtime.ReactorBridge.pump
        runtime.ReactorBridge.pump = lambda bridge: (time.sleep(0.005), original_pump(bridge))[1]
        transport = MemTransport()
        self.module.OpenACE._make_transport = lambda _self: transport
        self.module.OpenACE._make_runner = lambda _self: (lambda fn: fn())
        # The unit's port is the pty, and the coordinator pumps the reactor the way it does in klippy.
        self._patch_runtime(generation)
        if not check_shipped_macros:
            # The rig's macros are stubs, not the shipped bodies: the REL-02 comparison would report
            # every one. tests/klipper/test_shipped_macros.py turns it on.
            self.module.OpenACE._note_shipped_macro_problems = lambda _self: None
        self.obj = self.module.load_config(config)
        self.printer.add_object("openace", self.obj)
        self.printer.send_event("klippy:ready")
        self.wait(lambda: self.obj.units and self.obj.units["ace0"].status in ("ready", "failed",
                                                                              "replaced", "unbound"))
        # The emulated ACE does not simulate auto-advance travel: harness loads use the plain-feed
        # probe. Production defaults to the ACE's auto-advance (adaptive_probe_mode: assist).
        if getattr(self.obj, "coordinator", None) is not None:
            self.obj.coordinator.config.adaptive_probe_mode = "feed"
        if self.START_HOLD_POLICY is not None:
            self.obj.adapter.START_MACRO_FAULT_POLICY = dict(self.START_HOLD_POLICY)

    def _patch_runtime(self, generation):
        """Point the units at the pty. Restored by `close()`, so one test cannot leak into the next."""
        runtime, link = self.module.runtime, self.link
        original = runtime.UnitRuntime.open
        self._restore_runtime = [("open", runtime.UnitRuntime.__dict__.get("open")),
                                 ("bind", runtime.UnitRuntime.__dict__.get("bind"))]

        def open_with_pty(unit_self, on_done, marshal=None, port_factory=None, candidate=None):
            from openace.transport.serial_port import open_port
            return original(unit_self, on_done, marshal,
                            port_factory=lambda: open_port(link.path, generation),
                            candidate=candidate)
        runtime.UnitRuntime.open = open_with_pty
        runtime.UnitRuntime.bind = lambda unit_self, claimed=None, candidates=None: self._candidate(unit_self)

    def _candidate(self, unit_self):
        from openace.transport.discovery import PortCandidate
        unit_self.candidate = PortCandidate(self.link.path, "1a86", "55d3",
                                            "ace2" if unit_self.unit.generation == "ace2" else "ace",
                                            None, "/dev/serial/by-path/p1", "SN1")
        return unit_self.candidate

    def wait(self, predicate, timeout=6.0):
        deadline = time.time() + timeout
        while time.time() < deadline:
            self.printer.get_reactor().advance(0.02)
            if predicate():
                return True
            time.sleep(0.01)
        self.printer.get_reactor().advance(0.02)
        return predicate()

    def run(self, line):
        return self.printer.lookup_object("gcode").run(line)

    def setup_map(self):
        # 2026-09-24: a tool IS the route. Same tools the removed WIRE + MAP_DEFAULT pair produced:
        # T0, T1 = h0 <- ace0:0, 1; T2 = h1 by hand.
        define_tools(self.printer.lookup_object("gcode"), heads_of(self.obj),
                     {"h0": [("ace0", 0), ("ace0", 1)]})
        self.run("OPENACE_SET_FILAMENT HEAD=h0 UNIT=ace0 SLOT=0 MATERIAL=PLA TEMP=210")
        self.obj.store.loaded.set("h0", HeadLoad.empty(Evidence.TOOLHEAD_SENSOR))
        # The toolhead sensor trips shortly after feeding starts, as it does on the machine.
        sensor = self.printer.lookup_object("filament_switch_sensor filament0")
        device = self.device
        original = device._start_move

        def start(fields):
            out = original(fields)
            if device.slots[0].state == "feeding":
                sensor.set(True)
            return out
        device._start_move = start

    def close(self):
        self.printer.send_event("klippy:disconnect")
        for name, original in getattr(self, "_restore_runtime", []):
            if original is not None:
                setattr(self.module.runtime.UnitRuntime, name, original)
        self.link.close()


@pytest.fixture
def rig(tmp_path):
    made = []

    def build(**kwargs):
        rig = Rig(tmp_path, **kwargs)
        made.append(rig)
        return rig
    yield build
    for rig in made:
        rig.close()


def test_the_runtime_is_composed_at_ready_with_the_driver_the_generation_calls_for(rig):
    from openace.drivers.ace1 import Ace1Driver
    from openace.drivers.ace2 import Ace2Driver
    two = rig()
    assert two.obj.units["ace0"].status == "ready", two.obj.units["ace0"].error
    assert isinstance(two.obj.units["ace0"].driver, Ace2Driver)
    assert two.obj.coordinator is not None and two.obj.routing is not None
    one = rig(generation="ace")
    assert one.obj.units["ace0"].status == "ready", one.obj.units["ace0"].error
    assert isinstance(one.obj.units["ace0"].driver, Ace1Driver)


def test_a_mapped_selection_runs_end_to_end_through_the_command(rig):
    r = rig()
    r.setup_map()
    r.run("OPENACE_SELECT TOOL=0")
    load = r.obj.store.loaded.get("h0")
    assert load.state == "loaded" and load.destination == Destination("h0", "ace0", 0)
    assert r.obj._current_tool == 0


def test_selection_reads_the_active_head_fresh_not_from_a_stale_cache(rig):
    """C1: a vendor macro or manual ACTIVATE_EXTRUDER can move the head without going through
    openACE. If `snapshot()` published a cached `active_head`, the coordinator would believe it was
    already on the target head and skip the physical selection entirely."""
    r = rig()
    r.setup_map()
    toolhead = r.printer.lookup_object("toolhead")
    change = r.printer.lookup_object("gcode_macro _CHANGE_TOOL")
    change.on_call = lambda gcmd: toolhead.set_extruder(
        "extruder" if gcmd.get("T") == "0" else "extruder" + gcmd.get("T"))
    toolhead.set_extruder("extruder1")               # the vendor's own T1 moved it, behind openACE
    r.run("OPENACE_SELECT TOOL=0")
    assert len(change.calls) == 1 and change.calls[0].get("T") == "0"
    assert toolhead.get_extruder().get_name() == "extruder"


def test_configured_macro_names_reach_the_printer_adapter(rig):
    """I4: an operator whose vendor spells a macro differently corrects it in [openace], not the
    extra, and the refusal message then names an option that actually exists."""
    r = rig(extra="park_macro: PARK_TOOLHEAD")
    assert r.obj.printer_actions.macros["park"] == "PARK_TOOLHEAD"
    assert r.obj.printer_actions.macros["change_tool"] == "_CHANGE_TOOL"   # untouched default


def test_the_coordinator_never_re_resolves_routing(rig):
    """R1: the binding resolves once. If the coordinator resolved again it would use its own maps,
    which are not the job's frozen ones."""
    r = rig()
    r.setup_map()
    seen = []
    original = r.obj.coordinator.select_destination
    r.obj.coordinator.select_destination = lambda selection: (seen.append(selection),
                                                              original(selection))[1]
    r.obj.coordinator.select_tool = lambda tool: pytest.fail("the coordinator re-resolved routing")
    r.run("OPENACE_SELECT TOOL=0")
    assert len(seen) == 1
    assert seen[0].destination == Destination("h0", "ace0", 0) and seen[0].tool == 0


def test_expectations_reach_the_coordinator_through_the_one_seam(rig):
    r = rig()
    r.setup_map()
    from openace.model.expectations import ToolExpectation
    r.obj.expectations.exps.reset(declared=True)
    r.obj.expectations.exps.set(ToolExpectation(0, "PETG", "", 240, "", True, None, None, None))
    r.obj.routing.sync_job()
    assert r.obj.coordinator.expectations.get(0).material == "PETG"
    with pytest.raises(FakeCommandError) as excinfo:
        r.run("OPENACE_SELECT TOOL=0")                  # PLA is loaded, PETG was declared
    assert "material" in str(excinfo.value).lower()


def test_a_selection_is_refused_while_a_unit_reports_a_replacement(rig):
    r = rig()
    r.setup_map()
    r.obj.units["ace0"].replaced_reason = "unit ace0: firmware UID changed from A to B."
    with pytest.raises(FakeCommandError) as excinfo:
        r.run("OPENACE_SELECT TOOL=0")
    assert "firmware UID changed" in str(excinfo.value)
    with pytest.raises(FakeCommandError):
        r.run("OPENACE_UNIT_ACCEPT UNIT=nope")
    r.run("OPENACE_UNIT_ACCEPT UNIT=ace0")
    # RB-28 (Q6): the new unit's slots are at rest; an empty head stays empty.
    assert r.obj.store.loaded.get("h0").state == "empty"


def test_a_disconnect_during_a_selection_fails_it_and_leaves_the_head_unknown(rig):
    r = rig()
    r.setup_map()
    r.device.stall_next_move(0)
    r.printer.lookup_object("filament_switch_sensor filament0").set(False)
    def disconnect_on_feed(fields):
        # Disconnect DURING the operation, after its first feed submission. Closing the link before
        # SELECT races read-only/preflight callbacks and may correctly preserve verified-empty state.
        r.printer.get_reactor().register_async_callback(lambda et: r.link.disconnect())
        return b""  # accepted, no simulated movement or sensor edge
    r.device._start_move = disconnect_on_feed
    with pytest.raises(FakeCommandError):
        r.run("OPENACE_SELECT TOOL=0")
    assert r.obj.store.loaded.get("h0").state == "unknown"


def test_an_edit_is_refused_while_a_selection_is_in_flight(rig):
    """The editing guard and the operation guard are the same guard: one operation, one authority."""
    r = rig()
    r.setup_map()
    r.obj.operation = "select T0"
    with pytest.raises(FakeCommandError) as excinfo:
        r.run("OPENACE_RESET_STATE FORCE=1")
    assert "in progress" in str(excinfo.value)


# ------------------------------------------------- R3-amended: cancellation and shutdown, real paths


def _stall_the_feed(r):
    """The unit accepts the feed and never moves, and the sensor never trips.

    Deliberately bypasses `setup_map`'s sensor wiring by going back to the device's own method: with the
    sensor still tripping, the selection would simply succeed before the cancel could land.
    """
    device = r.device
    r.printer.lookup_object("filament_switch_sensor filament0").set(False)
    base = type(device)._start_move

    def start(fields):
        device.slots[0].stall = True
        return base(device, fields)
    device._start_move = start


def test_cancel_print_during_a_selection_aborts_it_through_the_real_command(rig, caplog):
    """R3-amended: driven through CANCEL_PRINT, not by calling an internal.

    The coordinator waits by pausing the reactor, which is exactly when another command can run on a
    printer -- so the cancel is issued from a reactor timer that fires inside that pause.
    """
    r = rig()
    r.setup_map()
    _stall_the_feed(r)
    reactor = r.printer.get_reactor()
    fired = []

    def cancel(eventtime):
        fired.append(eventtime)
        r.run("CANCEL_PRINT")
        return reactor.NEVER

    reactor.register_timer(cancel, reactor.monotonic() + 0.2)
    with caplog.at_level(logging.INFO), pytest.raises(FakeCommandError) as excinfo:
        r.run("OPENACE_SELECT TOOL=0")
    assert fired, "the cancel never ran inside the selection"
    # The cancel reached the operation, not just the job bookkeeping: the feed ended CANCELLED rather
    # than running to its deadline, which is the difference between stopping a tool change and merely
    # forgetting about one. Outside a print the person reads only that it stopped; the log says where.
    assert str(excinfo.value) == "openace: Stopped. Head 1 was not loaded."
    assert "(cancelled)" in caplog.text
    # Never claimed loaded after a cancel; RB-28 (R-e): nothing moved into the head, so its record stands.
    assert r.obj.store.loaded.get("h0").state == "empty"
    assert r.obj.job_active is False


def test_a_shutdown_during_a_selection_leaves_nothing_claiming_to_be_loaded(rig):
    """R3-amended: driven through klippy:shutdown while the selection is outstanding."""
    r = rig()
    r.setup_map()
    _stall_the_feed(r)
    reactor = r.printer.get_reactor()

    def shutdown(eventtime):
        r.printer.invoke_shutdown("simulated MCU shutdown")
        r.printer.send_event("klippy:shutdown")
        return reactor.NEVER

    reactor.register_timer(shutdown, reactor.monotonic() + 0.2)
    with pytest.raises(FakeCommandError):
        r.run("OPENACE_SELECT TOOL=0")
    assert r.obj.store.loaded.get("h0").state != "loaded"   # RB-28: an empty head stays empty
    assert r.printer.is_shutdown()


def test_cancel_during_wait_moves_stops_the_change_before_any_purge(rig):
    """R24: the vendor macro's moves are still running when the cancel lands, and nothing purges after.

    This is the case a barrier makes possible: `wait_moves()` is where a tool change spends its time, so
    it is where a cancel arrives, and a purge issued afterwards would push filament through a nozzle the
    operator has just told the printer to stop using.
    """
    r = rig()
    r.setup_map()
    printer = r.printer
    toolhead = printer.lookup_object("toolhead")
    original = toolhead.wait_moves
    fired = []

    def wait_moves_then_cancel():
        original()
        if not fired:                                  # cancel during the FIRST barrier of the change
            fired.append(True)
            r.run("CANCEL_PRINT")
    toolhead.wait_moves = wait_moves_then_cancel

    with pytest.raises(FakeCommandError):
        r.run("OPENACE_SELECT TOOL=0")
    assert fired, "the cancel never landed inside wait_moves()"
    assert printer.lookup_object("gcode_macro _OPENACE_ZRU_PURGE").calls == []
    assert printer.lookup_object("gcode_macro WIPE_NOZZLE").calls == []
    assert r.obj.store.loaded.get("h0").state == "empty"   # nothing moved filament: the record is kept


# ------------------------------------------------- R22: identity through a real runtime startup


def test_two_units_resolving_to_one_endpoint_refuse_both_at_startup(rig, monkeypatch):
    """R22: the endpoint-claims table is shared across units and checked inside the real `bind()`."""
    from openace.transport.discovery import AmbiguousBinding, PortCandidate

    r = rig()
    # A PRISTINE copy of the runtime module: the rig patches `UnitRuntime.open`/`bind` on the shared one
    # so its units talk to a pty, and this test is about the real `bind()`.
    runtime = load_extra("openace_runtime")
    candidate = PortCandidate("/dev/ttyACM0", "1a86", "55d3", "ace2", None,
                              "/dev/serial/by-path/p", "S")
    monkeypatch.setattr(runtime, "discover", lambda framings, root: [candidate])
    monkeypatch.setattr(runtime, "resolve_binding",
                        lambda unit_id, binding, cands, generation=None: candidate)

    unit = r.obj.units["ace0"].unit
    first, second = runtime.UnitRuntime(unit, r.obj.bridge), runtime.UnitRuntime(unit, r.obj.bridge)
    claims = {}
    assert first.bind(claims) is candidate
    claims[candidate.device] = "ace0"
    with pytest.raises(AmbiguousBinding) as excinfo:
        second.bind(claims)
    assert "refuses both rather than choosing one" in str(excinfo.value)


def test_accepting_a_replacement_persists_before_it_takes_effect(rig):
    """R22: a failed write must leave openACE still refusing the unit, not believing it accepted one."""
    r = rig()
    r.setup_map()
    unit = r.obj.units["ace0"]
    unit.replaced_reason = "unit ace0: firmware UID changed from A to B."
    unit.observed_record = r.module.runtime.IdentityRecord("p1", "SN1", "uid:B")
    saved = r.printer.lookup_object("save_variables")
    saved.fail_next = True
    with pytest.raises(FakeCommandError) as excinfo:
        r.run("OPENACE_UNIT_ACCEPT UNIT=ace0")
    assert "nothing was changed" in str(excinfo.value)
    assert unit.replaced_reason                                  # still refused
    assert r.obj.store.unit_identity("ace0").get("device") != "uid:B"
    r.run("OPENACE_UNIT_ACCEPT UNIT=ace0")                       # and it works once the write succeeds
    assert not unit.replaced_reason
    assert r.obj.store.unit_identity("ace0")["device"] == "uid:B"
    assert r.obj.store.loaded.get("h0").state == "empty"     # RB-28 (Q6): the new unit starts at rest


def test_accept_is_refused_while_a_job_or_an_operation_is_live(rig):
    """R9-amended: identity is not something to change under a running print."""
    r = rig()
    r.setup_map()
    unit = r.obj.units["ace0"]
    unit.replaced_reason = "unit ace0: firmware UID changed from A to B."
    r.obj.operation = "select T0"
    with pytest.raises(FakeCommandError) as excinfo:
        r.run("OPENACE_UNIT_ACCEPT UNIT=ace0")
    assert "in progress" in str(excinfo.value)
    r.obj.operation = None
    r.obj.coordinator._mark_stop_pending("ace0")
    # a stop the press cannot confirm (the next press tries to first; here it stays unconfirmed)
    r.obj.coordinator.settle_stops = lambda *units: "unconfirmed"
    with pytest.raises(FakeCommandError) as excinfo:
        r.run("OPENACE_UNIT_ACCEPT UNIT=ace0")
    assert "unresolved stop" in str(excinfo.value)


# ------------------------------------------------- round-3 rulings (R26, R27, R28, R33, R34)


def test_recover_reconciles_and_needs_a_destination_to_confirm(rig):
    """R26 / RB-28 T-R5: recovery is allowed while a stop is unresolved -- resolving one is what it is
    for -- and its removed declaration parameters are refused, never ignored."""
    r = rig()
    r.setup_map()
    r.obj.store.loaded.set("h0", HeadLoad.unknown())
    r.obj.coordinator._mark_stop_pending("ace0")
    # a stop the press cannot confirm (the next press tries to first; here it stays unconfirmed)
    r.obj.coordinator.settle_stops = lambda *units: "unconfirmed"
    for removed in ("CONFIRM=1 UNIT=ace0 SLOT=0", "FORGET=1", "EMPTY=1"):
        with pytest.raises(FakeCommandError) as excinfo:
            r.run("OPENACE_RECOVER HEAD=h0 " + removed)
        assert "recovery takes HEAD=, UNIT= and CLEAR_PAUSE=1 only" in str(excinfo.value)
    r.printer.lookup_object("filament_switch_sensor filament0").set(True)
    remembered(r.obj, 'h0', 'ace0', 0)
    r.run('OPENACE_RECOVER HEAD=h0')
    load = r.obj.store.loaded.get("h0")
    assert load.state == "loaded" and load.destination == Destination("h0", "ace0", 0)
    assert r.obj.coordinator.stop_pending.get("ace0") is False      # the stop was resolved


def test_a_second_job_does_not_inherit_the_first_jobs_purge_provenance(rig):
    """R27: a sliced tool id means something different in each job, so provenance resets with the job."""
    r = rig()
    r.setup_map()
    r.run("OPENACE_SELECT TOOL=0")
    assert r.obj.coordinator._head_tool.get("h0") == 0
    before = r.obj.routing.revision
    r.obj._clear_job("test: the print finished")
    assert r.obj.routing.revision > before                          # the seam was told
    assert r.obj.coordinator._head_tool == {}                       # and provenance is gone


def test_an_external_abort_reaches_a_change_that_holds_the_gcode_mutex(rig):
    """R28-amended: the webhooks endpoint is the ingress that does not queue behind the change."""
    r = rig()
    r.setup_map()
    gcode = r.printer.lookup_object("gcode")
    webhooks = r.printer.lookup_object("webhooks")
    assert "openace/abort" in webhooks.endpoints()
    # A stock CANCEL_PRINT submitted from outside QUEUES behind the change; the endpoint does not.
    toolhead = r.printer.lookup_object("toolhead")
    original = toolhead.wait_moves
    fired = []

    def wait_moves_then_abort():
        original()
        if not fired:
            fired.append(True)
            assert gcode.submit_external("CANCEL_PRINT") is None     # queued behind the mutex
            response = webhooks.call("openace/abort", {"reason": "operator pressed stop"})
            assert response["aborting"] is True
    toolhead.wait_moves = wait_moves_then_abort

    with pytest.raises(FakeCommandError) as excinfo:
        r.run("OPENACE_SELECT TOOL=0")
    assert fired
    # The change ended where it was when the abort landed, and nothing downstream of it ran.
    assert str(excinfo.value) == "openace: Stopped. Head 1 was not loaded."
    # The flag clears when the aborted operation reaches its terminal state (R37), so that the abort's
    # own stop confirmation -- and any later recovery -- can still wait for evidence.
    assert r.obj.coordinator.operation_manager.abort_reason() == ""
    assert r.obj.coordinator.operation_manager.aborting_operations() == ()
    assert r.obj.store.loaded.get("h0").state == "empty"   # nothing moved filament: the record is kept
    assert r.printer.lookup_object("gcode_macro _OPENACE_ZRU_PURGE").calls == []
    assert r.printer.lookup_object("gcode_macro WIPE_NOZZLE").calls == []


def test_a_shutdown_mid_change_stops_the_unit_and_requires_recovery(rig):
    """R28-amended (4): the stop goes out through the transport, never through G-code dispatch."""
    r = rig()
    r.setup_map()
    r.printer.send_event("klippy:shutdown")
    r.wait(lambda: True, timeout=0.5)
    assert r.obj.coordinator.stop_pending.get("ace0") is True
    assert "could not confirm them" in (r.obj.coordinator.last_error or "")
    # RB-28 (Invariant S): every motion records its source first, so nothing moved into the empty head.
    assert r.obj.store.loaded.get("h0").state == "empty"


def test_a_change_is_refused_before_any_movement_when_a_macro_is_missing(rig):
    """R34: preflight runs before the first motion, so nothing is discovered mid-change."""
    r = rig()
    r.setup_map()
    r.obj.printer_actions.macros["purge"] = "NO_SUCH_PURGE"
    with pytest.raises(FakeCommandError) as excinfo:
        r.run("OPENACE_SELECT TOOL=0")
    assert "purge" in str(excinfo.value) and "NO_SUCH_PURGE" in str(excinfo.value)
    assert r.printer.lookup_object("gcode_macro _CHANGE_TOOL").calls == []
    assert r.printer.lookup_object("gcode_macro _OPENACE_ZRU_PARK").calls == []


def test_an_abort_between_actions_stops_before_the_next_one_is_issued(rig):
    """R28, second detail: the flag is checked after `wait_moves()` returns, not only inside a wait.

    Aborting while the machine is between actions is the common case -- that is where a change spends
    its time -- and the next vendor macro must not be issued after it.
    """
    r = rig()
    r.setup_map()
    webhooks = r.printer.lookup_object("webhooks")
    toolhead = r.printer.lookup_object("toolhead")
    original = toolhead.wait_moves
    fired = []

    def abort_inside_the_barrier():
        original()
        if not fired:
            fired.append(True)
            webhooks.call("openace/abort", {"reason": "front end pressed stop"})
    toolhead.wait_moves = abort_inside_the_barrier

    with pytest.raises(FakeCommandError):
        r.run("OPENACE_SELECT TOOL=0")
    assert fired
    # `_CHANGE_TOOL` is the first action of the change; nothing after it ran.
    assert len(r.printer.lookup_object("gcode_macro _CHANGE_TOOL").calls) <= 1
    assert r.printer.lookup_object("gcode_macro _OPENACE_ZRU_PURGE").calls == []
    assert r.printer.lookup_object("gcode_macro WIPE_NOZZLE").calls == []


def test_an_abort_invalidates_motion_that_was_queued_but_not_yet_written(rig):
    """R28, second detail: a feed behind a blocked writer must not reach the unit after the abort."""
    r = rig()
    r.setup_map()
    coordinator = r.obj.coordinator
    driver = r.obj.units["ace0"].driver
    cancelled = []
    driver.cancel_pending = lambda op_id: (cancelled.append(op_id), 0)[1]
    coordinator.operation_manager.track_slot("op-under-test", "ace0", 0)
    r.printer.lookup_object("webhooks").call("openace/abort", {"reason": "stop now"})
    assert cancelled == ["op-under-test"]
    assert coordinator.operation_manager.abort_reason() == "stop now"


# ------------------------------------------------- round-4 rulings (R36, R39, R43)


def test_shutdown_reports_stop_delivery_in_three_states_and_never_calls_it_confirmed(rig):
    """R39: written / failed / timed out -- and `written` is not `stopped`."""
    r = rig()
    r.setup_map()
    r.printer.send_event("klippy:shutdown")
    r.wait(lambda: True, timeout=0.5)
    delivery = r.obj.shutdown_stop_delivery.get("ace0", {})
    assert delivery, "no delivery was recorded for the unit"
    assert set(delivery.values()) <= {"written", "failed", "timed out"}
    status = r.obj.get_status(0.0)
    assert status["devices"]["stop_pending"]["ace0"]["reason"].startswith("openACE could not confirm")
    assert "confirms the stop" in status["devices"]["stop_pending"]["ace0"]["reason"]


def test_status_says_what_is_wrong_and_what_to_do_about_it(rig):
    """R43: a diagnostic without an action leaves the reader guessing about a unit that may be moving."""
    r = rig()
    r.setup_map()
    devices = r.obj.get_status(0.0)["devices"]
    assert devices["units"]["ace0"]["connected"] is True
    assert devices["units"]["ace0"]["action"] == ""
    assert devices["units"]["ace0"]["id_space"] == "ok"
    assert devices["abort"]["endpoint"] == "openace/abort"

    r.obj.units["ace0"].replaced_reason = "unit ace0: firmware UID changed from A to B."
    assert "firmware UID changed" in r.obj.get_status(0.0)["devices"]["units"]["ace0"]["action"]

    r.obj.units["ace0"].replaced_reason = ""
    session = r.obj.units["ace0"].session
    session.ids._next = 0xFFFE
    assert r.obj.get_status(0.0)["devices"]["units"]["ace0"]["id_space"] == "ok"

    from openace.transport.session import IdAllocator
    original = session.ids
    try:
        session.ids = IdAllocator("ace0", max_id=5, stop_reserve=2,
                                  now=r.printer.get_reactor().monotonic)
        for _ in range(3):
            assert session.ids.allocate(owner=object()) is not None
        unavailable = r.obj.get_status(0.0)["devices"]["units"]["ace0"]
        assert unavailable["id_space"] == "unavailable"
        assert "Restart Klipper" not in unavailable["action"]
        assert "temporarily" in unavailable["action"]
        assert unavailable["id_pool"]["ordinary_available"] == 0
        assert unavailable["id_pool"]["stop_reserve_available"] == 2
        import json
        json.dumps(unavailable)
    finally:
        session.ids = original

    r.obj.units["ace0"].status = "failed"
    r.obj.units["ace0"].error = "the cable was unplugged"
    disconnected = r.obj.get_status(0.0)["devices"]["units"]["ace0"]
    assert "reopens" in disconnected["action"] and "OPENACE_" not in disconnected["action"]


# ------------------------------------------------- round-5 rulings (R47, R48)


def test_a_feed_on_another_slot_is_refused_while_a_stop_is_unresolved(rig):
    """R47: an unresolved stop is in-flight work, so nothing else on the unit may start moving."""
    r = rig()
    r.setup_map()
    driver = r.obj.units["ace0"].driver
    r.device.insert(1)
    r.device.stall_next_move(0)
    assert driver.feed(0, 400, 30.0, "op-1:feed").ok
    assert r.wait(lambda: driver.snapshot().slots[0].moving)
    assert driver.stop(0, "op-1:stop").ok
    from openace.drivers.ace2 import ACTIVE_POLL_S
    assert driver.next_poll_interval() == ACTIVE_POLL_S      # the confirmation arrives in a sample
    refused = driver.feed(1, 100, 10.0, "op-2:feed")
    assert not refused.ok and "unresolved stop" in refused.reason
    assert r.wait(lambda: not driver.has_active_operation())  # confirmed stop + bounded telemetry capture
    from openace.drivers.ace2 import IDLE_POLL_S
    assert driver.next_poll_interval() == IDLE_POLL_S
    assert driver.feed(1, 100, 10.0, "op-3:feed").ok


def test_shutdown_delivery_uses_only_the_three_terminal_states(rig):
    """R48: whatever happens, each stop ends in exactly one of written / failed / timed out.

    Which one it is depends on real thread scheduling, so the STATE is asserted here and the outcomes
    themselves are pinned in `tests/transport/test_session_pty.py`, where the writer, the port and the
    clock are all real.
    """
    r = rig()
    r.setup_map()
    r.printer.send_event("klippy:shutdown")
    r.wait(lambda: True, timeout=1.0)
    states = set(r.obj.shutdown_stop_delivery.get("ace0", {}).values())
    assert states and states <= {"written", "failed", "timed out"}


def test_a_stop_is_tracked_by_its_submission_handle_not_its_request_id(rig):
    """R48/R50: a REAL collision retry replaces the request id, and the shutdown must still find the stop.

    The collision is forced in the codec, so the reallocation happens in the transport's own `_encode`
    path. Two things are then asked, both through the ORIGINAL submission handle: the transport's
    delivery state, and the shutdown bookkeeping that looks the stop up while closing down.
    """
    from openace.protocol.v1 import CrcCollision
    r = rig()
    r.setup_map()
    unit = r.obj.units["ace0"]
    session, driver = unit.session, unit.driver
    real_encode = session.framing.encode
    attempted = []

    def colliding_once(request):
        attempted.append(request.id)
        if len(attempted) == 1 and request.method == "stop_feed_filament":
            raise CrcCollision("forced collision on %d" % request.id)
        return real_encode(request)

    session.framing.encode = colliding_once
    result = driver.stop(0, "op-1:stop")
    assert result.ok
    handle = driver.stop_request_ids["op-1:stop"]

    deadline = time.time() + 3
    while session.delivery_state(handle) != "written" and time.time() < deadline:
        time.sleep(0.02)
    assert session.delivery_state(handle) == "written"            # asked by the handle it was given
    assert len(attempted) >= 2 and attempted[0] != attempted[1]   # the id really was reallocated

    # The unit tracks the stop by that same handle (the unit contract's stop_status)...
    assert driver.stop_status(0, "op-1:stop").detail["immediate_handle"] == handle
    r.obj._await_shutdown_delivery([("ace0", 0, session, result)], "klippy:shutdown")
    # ...and reports ONE delivery per stop, covering every write its strategy intends. This ACE2 stop was
    # never acknowledged, so its follow-up never went out: the delivery is incomplete, not "written".
    assert r.obj.shutdown_stop_delivery["ace0"] == {"op-1:stop": "timed out"}


def test_a_failed_delivery_is_never_downgraded_to_timed_out(rig):
    """R51: `failed` is the transport's answer, and the bound expiring does not overwrite it.

    Deterministic by construction: the handle is marked failed before the wait starts and the deadline
    is zero, so the wait cannot depend on thread scheduling. `timed out` means openACE never learned
    anything, which is not what happened here.
    """
    r = rig()
    r.setup_map()
    unit = r.obj.units["ace0"]
    session, driver = unit.session, unit.driver
    result = driver.stop(0, "op-1:stop")
    assert result.ok
    handle = driver.stop_request_ids["op-1:stop"]
    with session._lock:
        session._delivery.records.pop(handle, None)
        session._delivery.failed(handle)
    r.obj.config.shutdown_stop_deadline = 0.0
    r.obj._await_shutdown_delivery([("ace0", 0, session, result)], "klippy:shutdown")
    assert r.obj.shutdown_stop_delivery["ace0"]["op-1:stop"] == "failed"


# ------------------------------------------------- final-review fixes (C1, I3, R35a)


def _accept_a_replacement(r):
    """Drive the documented replacement remedy: a detected swap, then OPENACE_UNIT_ACCEPT."""
    unit = r.obj.units["ace0"]
    unit.replaced_reason = "unit ace0: a different unit was detected on this binding."
    # The identity the operator is accepting is the one the attached unit actually reports, which is
    # what makes the reopen's re-identification succeed -- exactly as it does on the machine.
    unit.observed_record = r.module.runtime.IdentityRecord("p1", "SN1", unit.record.device)
    r.run("OPENACE_UNIT_ACCEPT UNIT=ace0")
    assert r.wait(lambda: unit.status in ("ready", "failed", "replaced")), "the unit never reopened"
    assert unit.status == "ready", unit.error
    return unit


def test_a_unit_can_be_selected_through_after_its_replacement_is_accepted(rig):
    """C1: `OPENACE_UNIT_ACCEPT` reopens the unit, and `UnitRuntime.open` builds a NEW driver.

    The coordinator's unit table is built once at startup. Left pointing at the old, closed driver it
    refuses every motion call through the unit for the life of the process while status reports the
    unit ready, and the new driver's events never reach the scheduler, so no waiter is ever satisfied.
    This is the operator's documented remedy path, so it has to end in a usable unit.
    """
    r = rig()
    before = r.obj.units["ace0"].driver
    unit = _accept_a_replacement(r)
    assert unit.driver is not before                      # the reopen really did build a new one
    assert r.obj.coordinator.units["ace0"] is unit.view
    assert unit.view.driver is unit.driver
    r.setup_map()
    r.obj.store.loaded.set("h0", HeadLoad.empty(Evidence.TOOLHEAD_SENSOR))
    r.run("OPENACE_SELECT TOOL=0")                        # refused outright before the fix
    load = r.obj.store.loaded.get("h0")
    assert load.state == "loaded" and load.destination == Destination("h0", "ace0", 0)


def test_initial_and_reopened_drivers_reach_the_coordinator_only_through_overlay(rig):
    r = rig()
    runtime = r.obj.units["ace0"]
    assert r.obj.coordinator.units["ace0"] is runtime.view
    assert runtime.view.driver is runtime.driver
    old_view = runtime.view
    _accept_a_replacement(r)
    assert runtime.view is not old_view
    assert r.obj.coordinator.units["ace0"] is runtime.view
    assert runtime.view.driver is runtime.driver


def test_the_id_allocator_survives_the_reopen_an_accept_performs(rig):
    """R35(a): one allocator per UNIT, handed to every session the unit ever opens.

    A reopen mints a new `SerialSession`; if the allocator were minted with it, a reply written before
    the reopen could be matched by an id issued after it.
    """
    r = rig()
    unit = r.obj.units["ace0"]
    ids, session_before = unit.ids, unit.session
    issued_before = ids.issued()
    _accept_a_replacement(r)
    assert unit.session is not session_before             # a new session
    assert unit.ids is ids and unit.session.ids is ids    # the same allocator, handed to it
    assert ids.issued() > issued_before                   # the reopen's own requests, none reused


def test_status_says_whether_arrival_is_event_driven_or_sampled(rig):
    """I3: `sampled` is materially weaker evidence than the sensor callback, so status says which."""
    r = rig()
    sensors = r.obj.get_status(0.0)["devices"]["sensors"]
    assert sensors["modes"] == {"h0": "event", "h1": "event"}
    assert sensors["action"] == ""
    r.obj.printer_actions._sensor_mode["h1"] = "sampled"
    sampled = r.obj.get_status(0.0)["devices"]["sensors"]
    assert sampled["modes"]["h1"] == "sampled"
    assert "h1" in sampled["action"] and "SAMPLED" in sampled["action"]


def test_d7_configured_identity_is_live_and_independent_of_rfid(rig):
    r = rig()
    r.device.set_filament_state(0, 1)
    driver = r.obj.units["ace0"].driver
    view = r.obj.units["ace0"].view
    assert r.wait(lambda: driver.snapshot().slots[0].filament_state == 1)
    assert not driver.snapshot().slots[0].has_identity
    r.setup_map()
    entry = view.snapshot().slots[0]
    assert entry.present is True and entry.has_identity and not entry.firmware_identified
    assert entry.identity.material == "PLA"
    r.run("OPENACE_SET_FILAMENT HEAD=h0 UNIT=ace0 SLOT=0 MATERIAL=PLA+ TEMP=220")
    assert view.snapshot().slots[0].identity.material == "PLA+"
    status = r.obj.get_status(0)["devices"]["units"]["ace0"]["slots"][0]
    assert status["present"] is True and status["has_identity"] is True
    assert status["firmware_identified"] is False and status["filament_state"] == 1
    # An unrecognized status is not an instruction to delete persisted material settings.
    r.device.set_filament_state(0, 7)
    assert r.wait(lambda: driver.snapshot().slots[0].present is None)
    assert view.snapshot().slots[0].has_identity
    assert r.obj.store.identities["ace0:0"].material == "PLA+"


def test_d7_omitted_empty_observation_preserves_configured_identity(rig):
    r = rig()
    r.setup_map()
    r.device.remove(0)
    r.device.set_filament_state(0, None)
    driver = r.obj.units['ace0'].driver
    view = r.obj.units['ace0'].view
    assert r.wait(lambda: driver.snapshot().slots[0].present is False)
    entry = view.snapshot().slots[0]
    assert entry.filament_state == 0 and entry.has_identity
    assert r.obj.store.identities['ace0:0'].material == 'PLA'
    assert driver.slot_report()[0]['filament'] == 'empty'


def test_lane_data_follows_a_spool_change_without_a_config_change(rig):
    """2026-09-24: `present` is no longer published (a slot that empties outside a print loses its
    identity, and the blank row says so). The row still republishes on a slot event with no config edit."""
    r = rig()
    r.setup_map()
    transport = r.module.OpenACE._make_transport(None)
    r.wait(lambda: transport.ns["lane_data"].get("openace_tool_0", {}).get("material") == "PLA")
    assert "present" not in transport.ns["lane_data"]["openace_tool_0"]
    revision = r.obj.store.config_revision
    r.device.remove(0)
    r.wait(lambda: transport.ns["lane_data"]["openace_tool_0"]["material"] == "")
    assert transport.ns["lane_data"]["openace_tool_0"]["unit"] == "ace0"


def test_a_unit_coming_up_republishes_lane_data_from_its_snapshot(rig):
    """Live 2026-09-22: presence events can precede the publication watcher, so `_unit_ready`
    publishes once from the connected snapshot instead of waiting for a config edit."""
    r = rig()
    r.setup_map()
    transport = r.module.OpenACE._make_transport(None)
    r.wait(lambda: "openace_tool_0" in transport.ns["lane_data"])
    transport.ns["lane_data"]["openace_tool_0"]["material"] = "stale"  # a stale row, as after a boot
    seq = r.obj._publish_seq
    r.obj._unit_ready("ace0", True, "")
    assert r.obj._publish_seq == seq + 1
    r.wait(lambda: transport.ns["lane_data"]["openace_tool_0"]["material"] == "PLA")


def _hand_loaded_h0(r):
    r.setup_map()
    r.run("OPENACE_MAP_TOOL TOOL=5 HEAD=h0")
    r.obj.store.loaded.set("h0", HeadLoad.loaded(Destination("h0", None, None), FilamentIdentity(),
                                                 Evidence.TOOLHEAD_SENSOR))
    r.printer.lookup_object("filament_switch_sensor filament0").set(False)     # somebody pulled it


def test_a_hand_loaded_head_is_cleared_by_recover_once_the_sensor_agrees(rig):
    """Operator, 2026-09-24: a hand-loaded head is out of swaps until it is emptied. openACE cannot pull
    hand-loaded filament, so unload refuses and says what to do; RECOVER is what reads the sensor and
    puts the head back into service."""
    r = rig()
    _hand_loaded_h0(r)
    sensor = r.printer.lookup_object("filament_switch_sensor filament0")
    sensor.set(True)                                         # RB-28 P4: not pulled out yet
    with pytest.raises(FakeCommandError, match="Pull it out of Head 1"):
        r.run("OPENACE_UNLOAD HEAD=h0")
    assert r.obj.get_status(0.0)["blocked_tools"]
    sensor.set(False)                                        # the person pulled it out
    r.run("OPENACE_RECOVER HEAD=h0")
    assert r.obj.store.loaded.get("h0").state == "empty"
    assert r.obj.get_status(0.0)["blocked_tools"] == {}








def _head(st, head):
    return [h for h in st["heads"] if h["id"] == head][0]


def test_an_unrecorded_head_is_settled_from_its_sensor_after_start(rig):
    """Operator, 2026-09-24: "we should be able to read from the sensor whether it is loaded and unknown
    vs empty". A head with no record and a clear, qualified sensor is recorded empty shortly after start;
    one whose sensor sees filament stays unknown -- a sensor proves filament, never whose -- and status
    says which of the two it is."""
    r = rig()
    sensor = r.printer.lookup_object("filament_switch_sensor filament0")
    r.obj.store.loaded.set("h0", HeadLoad.unknown())
    sensor.set(True)
    assert _head(r.obj.get_status(0.0), "h0")["sensor"] is True
    assert _head(r.obj.get_status(0.0), "h0")["contents"] == "present_unknown_source"
    r.obj._settle_unrecorded_heads(0.0)
    assert r.obj.store.loaded.get("h0").state == "unknown"          # filament there: not guessed at
    sensor.set(False)
    assert _head(r.obj.get_status(0.0), "h0")["contents"] == "empty_unrecorded"
    r.obj._settle_unrecorded_heads(0.0)
    load = r.obj.store.loaded.get("h0")
    assert load.state == "empty" and load.evidence == Evidence.TOOLHEAD_SENSOR
    assert _head(r.obj.get_status(0.0), "h0")["contents"] == "empty"


def test_the_startup_settle_leaves_recorded_heads_and_running_jobs_alone(rig):
    r = rig()
    r.setup_map()
    sensor = r.printer.lookup_object("filament_switch_sensor filament0")
    persisted = HeadLoad.loaded(Destination("h0", "ace0", 0), FilamentIdentity(), Evidence.PERSISTED)
    r.obj.store.loaded.set("h0", persisted)
    sensor.set(False)
    r.obj._settle_unrecorded_heads(0.0)
    assert r.obj.store.loaded.get("h0") == persisted                # a record is recovery's to judge
    r.obj.store.loaded.set("h0", HeadLoad.unknown())
    r.obj.job_active = True
    try:
        r.obj._settle_unrecorded_heads(0.0)
    finally:
        r.obj.job_active = False
    assert r.obj.store.loaded.get("h0").state == "unknown"


def test_the_settle_is_scheduled_after_start(rig):
    r = rig()
    timers = [t for _w, _n, t in r.printer.get_reactor()._timers]
    assert any(t["cb"] == r.obj._settle_unrecorded_heads for t in timers)


def test_the_settle_never_erases_a_deliberate_unknown(rig):
    """Codex review 2026-09-24: an unknown left by an interrupted change is a statement --
    filament may sit past the switch -- and only RECOVER, asked for by a person, may judge it."""
    r = rig()
    r.setup_map()
    r.printer.lookup_object("filament_switch_sensor filament0").set(False)
    from openace.model.topology import Destination
    r.obj.store.loaded.mark_in_transit("h0", Destination("h0", "ace0", 0), None)
    r.obj._settle_unrecorded_heads(0.0)
    assert r.obj.store.loaded.get("h0").state == "unknown"


def test_the_settle_waits_for_a_running_command(rig):
    r = rig()
    r.obj.store.loaded.set("h0", HeadLoad.unknown())
    r.printer.lookup_object("filament_switch_sensor filament0").set(False)
    r.obj.operation = "select T0"
    try:
        assert r.obj._settle_unrecorded_heads(100.0) == 100.0 + r.module.SETTLE_HEADS_S   # tries again
    finally:
        r.obj.operation = None
    assert r.obj.store.loaded.get("h0").state == "unknown"


def test_recover_clears_a_latched_ace_error_that_a_stop_cannot(rig):
    """Live 2026-09-26: slot 2 latched `assist_error`. A stop does not clear an ACE 2 error, so recovery
    could never confirm the stop and only a power cycle got out. Recovery now starts the smallest new
    operation on the slot -- a 1 mm retract, which the firmware admits from any error and which
    overwrites it -- then confirms a fresh stop as usual."""
    r = rig()
    r.setup_map()
    r.device.latch_error(0)
    driver = r.obj.units['ace0'].driver
    assert r.wait(lambda: driver.snapshot().slots[0].motion == "error")
    r.obj.coordinator._mark_stop_pending('ace0')             # what the failed unload left behind
    before = len(r.device.moves)
    r.run("OPENACE_RECOVER")
    assert r.device.slots[0].state == "ready"
    rollbacks = [m for m in r.device.moves[before:] if m[0] == 0]
    assert rollbacks and rollbacks[0][1] == 1                  # one 1 mm move, on that slot
    assert not r.obj.coordinator.stop_pending.get('ace0')


def test_clear_error_is_refused_for_a_slot_the_unit_does_not_report_in_error(rig):
    r = rig()
    driver = r.obj.units['ace0'].driver
    before = len(r.device.moves)
    out = driver.recover_error(1, "probe:clear")
    assert not out.ok and "not in an error state" in out.reason
    assert len(r.device.moves) == before                       # nothing was sent


def test_recover_supersedes_the_stale_stop_record_left_by_the_failed_stop(rig):
    """The live case: the stop sent before the unload left a driver stop record that can never resolve
    while the slot is in error. The clear replaces it; a fresh stop then confirms."""
    r = rig()
    r.setup_map()
    r.device.latch_error(0)
    driver = r.obj.units['ace0'].driver
    assert r.wait(lambda: driver.snapshot().slots[0].motion == "error")
    assert driver.stop(0, "unload-1:assist_off_before_unload").ok
    stale = driver._stops[0]
    barrier, stale.stop_barrier = stale.stop_barrier, -1       # acknowledgement not in yet (-1, as the driver keeps it)
    before = len(r.device.moves)
    out = driver.recover_error(0, "probe:too_early")
    assert not out.ok and "not been acknowledged" in out.reason
    assert len(r.device.moves) == before                       # no retract while the stop is in flight
    stale.stop_barrier = barrier
    assert r.wait(lambda: driver._stops.get(0) is not None and driver._stops[0].stop_barrier >= 0)
    assert 0 in driver._stops                                  # acknowledged, unresolvable while in error
    r.obj.coordinator._mark_stop_pending('ace0')
    r.run("OPENACE_RECOVER")
    assert r.device.slots[0].state == "ready" and 0 not in driver._stops
    assert not r.obj.coordinator.stop_pending.get('ace0')


def test_a_motor_error_is_not_driven_and_no_stop_is_sent_into_it(rig):
    """Codex, 2026-09-26: motor_error means the motor could not make progress; driving it again could
    make a mechanical fault worse. Recovery leaves it for the operator and does NOT send another stop,
    which could only recreate the deadlock."""
    r = rig()
    r.setup_map()
    r.device.latch_error(0, "motor_error")
    driver = r.obj.units['ace0'].driver
    assert r.wait(lambda: driver.snapshot().slots[0].motion == "error")
    r.obj.coordinator._mark_stop_pending('ace0')
    moves, stops = len(r.device.moves), len(r.device.stop_times)
    with pytest.raises(FakeCommandError, match="power-cycle"):
        r.run("OPENACE_RECOVER")
    assert len(r.device.moves) == moves and len(r.device.stop_times) == stops
    assert r.obj.coordinator.stop_pending.get('ace0')


def test_clear_error_waits_for_unexplained_motion_elsewhere_on_the_unit(rig):
    r = rig()
    r.device.latch_error(0)
    driver = r.obj.units['ace0'].driver
    assert r.wait(lambda: driver.snapshot().slots[0].motion == "error")
    driver._unexpected_motion.add(1)
    try:
        out = driver.recover_error(0, "probe:clear")
    finally:
        driver._unexpected_motion.discard(1)
    assert not out.ok and "unexplained motion" in out.reason


def test_an_ace1_never_uses_the_error_clearing_retract(rig):
    """Clearing an error with a retract is ACE 2 firmware behaviour (V1.1.31); an ACE 1 recovers with
    plain stops. How an ACE 1 leaves a LATCHED error is unverified -- no unit has been available -- so
    this checks only that the ACE 2 remedy is never applied to it, not that ACE 1 errors clear."""
    r = rig(generation="ace")
    driver = r.obj.units['ace0'].driver
    assert driver.recover_error(0, "probe:unsupported").reason == "unsupported"
    r.obj.coordinator._mark_stop_pending('ace0')
    before = len(r.device.moves) if hasattr(r.device, "moves") else 0
    r.run("OPENACE_RECOVER")
    assert not r.obj.coordinator.stop_pending.get('ace0')
    if hasattr(r.device, "moves"):
        assert len(r.device.moves) == before                  # no retract was used to recover


@pytest.mark.parametrize("unload", [False, True])
def test_t14_the_old_assist_hooks_are_inert_shims(rig, unload):
    """TIP-01 section 2.6: an older screen macro still calling the hooks, with openACE installed, gets
    "openACE shapes its own tips; ignored": nothing is armed, nothing raises, inside an openACE unload
    or not."""
    r = rig()
    c = r.obj.coordinator
    c._unload_in_progress = (Destination("h0", "ace0", 0), "unload-x") if unload else None
    c.unload_status = {}
    gcode = r.printer.lookup_object("gcode")
    start = len(gcode.responses)
    sent = len(r.device.requests) if hasattr(r.device, "requests") else None
    try:
        r.run("_OPENACE_ROLLBACK_ASSIST_ON")
        r.run("_OPENACE_ROLLBACK_ASSIST_OFF")
    finally:
        c._unload_in_progress = None
    replies = gcode.responses[start:]
    assert not c.buffer_owners and not c.unload_status
    if sent is not None:
        assert len(r.device.requests) == sent
    assert any("openACE shapes its own tips; ignored" in m for m in replies), replies


def test_a_confirmed_stop_survives_an_unacknowledged_stop_to_an_idle_slot(rig):
    """Live 2026-09-28: `select-52:capture:2:ace:stop` went to a slot that had finished, was written,
    and never acknowledged; the print paused. Through the coordinator's own confirmation (Codex): the
    driver sends the follow-up and samples idle, and the coordinator waits for THAT stop instead of
    replacing it -- the stop is confirmed, nothing is left pending."""
    r = rig()
    c = r.obj.coordinator
    unit = c.units['ace0']
    r.device.silent_stops = 1
    ok = {}
    def run():
        ok['v'] = c._confirmed_stop(unit, 0, "probe:capture:0:ace:stop")
    run()
    assert ok['v'] is True
    assert not c.stop_pending.get('ace0')
    assert len(r.device.stop_times) >= 2                       # the unanswered stop and its follow-up
    diag = unit.driver.motion_diagnostics()['0']['stop'] if hasattr(unit, 'driver') else \
        r.obj.units['ace0'].driver.motion_diagnostics()['0']['stop']
    assert diag.get('immediate_ack_failed') == 'timeout', diag


def test_an_ace1_gets_feed_assist_for_a_print_and_none_when_idle(rig):
    """Owner, 2026-11-28. Outside a print the head stays loaded with assist off (an assist with
    nothing pulling feeds without bound); a print's own selection turns it on and it stays on."""
    r = rig(generation="ace", assist_mode="buffer")
    r.setup_map()
    c = r.obj.coordinator
    d = Destination("h0", "ace0", 0)
    assert c._print_assist(d) and not c._buffer_required(d)
    r.run("OPENACE_SELECT TOOL=0")
    assert r.obj.store.loaded.get("h0").state == "loaded"
    assert "h0" not in c.buffer_owners                    # idle: loaded, assist off
    c.config.print_active = lambda: True
    assert c._start_buffer(d, "op-print") == ""
    owner = c.buffer_owners.get("h0")
    assert owner is not None and owner.state == "enabled" and owner.direction == "feed"
    assert c._stop_buffer("h0") and "h0" not in c.buffer_owners


def test_a_recovered_print_restores_its_map_then_selecting_the_loaded_tool_only_turns_the_assist_on(rig):
    """Saved-print Continue (owner, 2026-11-28): after a power loss the screen restores the job map and
    selects the tool that was printing. The head still holds that filament, so nothing is fed or
    pulled; the selection turns the feed assist on, which an ACE 2 needs before the extruder can pull."""
    from tests.klipper.fake_klippy import FakePrintStats
    r = rig()
    r.setup_map()
    r.run("OPENACE_SELECT TOOL=0")                        # the state before the power loss: h0 loaded
    c = r.obj.coordinator
    assert r.obj.store.loaded.get("h0").state == "loaded" and "h0" not in c.buffer_owners
    ps = r.printer.lookup_object("print_stats", None)
    if ps is None:
        ps = FakePrintStats()
        r.printer.add_object("print_stats", ps)
    ps.set_current_file("recovered.gcode")
    ps.note_start()                                       # the recovered print is active, no map yet
    r.obj._reconcile_print_state()
    assert r.obj.get_status(0.0)["job"]["restored_from"] == "default_map"   # AUD-05 A5
    r.run("OPENACE_JOB_MAP DEFAULT=1")                    # what the screen sends; still accepted
    moves = len(r.device.moves)
    r.run("OPENACE_SELECT TOOL=0")                        # what T0 calls on a printer
    assert [m[2] for m in r.device.moves[moves:]] == [2]  # one assist start; no feed, no retract
    owner = c.buffer_owners.get("h0")
    assert owner is not None and owner.state == "enabled" and owner.direction == "feed"
    job = r.obj.get_status(0.0)["job"]
    assert job["state"] == "established" and job["current_tool"] == 0
    with pytest.raises(FakeCommandError, match="already established"):
        r.run("OPENACE_JOB_MAP DEFAULT=1")                # a retry sends only the T line


def test_rb28_alerts_reach_the_console_with_head_labels_not_ids(rig):
    """RB-28 review: the P4 and P5 alerts name "Head 1", never h0, on every console path."""
    r = rig()
    _hand_loaded_h0(r)
    r.printer.lookup_object("filament_switch_sensor filament0").set(True)
    for cmd in ("OPENACE_SELECT TOOL=0", "OPENACE_UNLOAD HEAD=h0"):
        with pytest.raises(FakeCommandError) as excinfo:
            r.run(cmd)
        text = str(excinfo.value)
        assert "Head 1 has hand-loaded filament. Pull it out of Head 1" in text and " h0" not in text, text
    r.obj.printer_actions.read_presence = lambda head: None
    for cmd in ("OPENACE_RECOVER HEAD=h0", "OPENACE_SELECT TOOL=0"):
        with pytest.raises(FakeCommandError) as excinfo:
            r.run(cmd)
        text = str(excinfo.value)
        assert "Head 1's filament sensor cannot be read" in text and " h0" not in text, text
    announced = [x for x in r.printer.lookup_object("gcode").responses if "hand-loaded" in x]
    assert announced and all("h0" not in x and "T0" not in x for x in announced), announced


def test_accept_waits_for_the_previous_session_to_end_before_reopening(rig):
    """pty-lock flake (2026-12-01): OPENACE_UNIT_ACCEPT closed the unit and opened a NEW session at once.
    The old reader, still parked in its last read, kept the port's exclusive lock until that read
    returned, so the new open could fail with "could not exclusively lock port". The accept now waits for
    the old session to end before opening, as a reopen does. Deterministic: the old session reports
    itself still running for a while, and nothing may open until it has ended."""
    r = rig()
    unit = r.obj.units["ace0"]
    unit.replaced_reason = "unit ace0: a different unit was detected on this binding."
    unit.observed_record = r.module.runtime.IdentityRecord("p1", "SN1", unit.record.device)
    old = unit.session
    order = []
    lingering = {"left": 5}

    def pending():
        if lingering["left"]:
            lingering["left"] -= 1
            order.append("still running")
            return "unit ace0: session 1 is still running"
        return ""
    old.pending_termination = pending
    real_open = unit.open

    def open_(*a, **k):
        order.append("open")
        return real_open(*a, **k)
    unit.open = open_
    r.run("OPENACE_UNIT_ACCEPT UNIT=ace0")
    assert order[-1] == "open" and order.count("still running") == 5, order
    assert r.wait(lambda: unit.status in ("ready", "failed", "replaced"))
    assert unit.status == "ready", unit.error



@pytest.fixture
def replay_start_policy(monkeypatch):
    """RB-14: run this test with the start macro REPLAYED on a fault (today's path before the hold;
    still the path for targets without a hold policy). The hold itself is tested in test_start_hold.py."""
    monkeypatch.setattr(Rig, "START_HOLD_POLICY", {})
