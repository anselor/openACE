"""Loading a head that has a spool on top of it rather than an ACE behind it.

Operator, 2026-09-24: "Now that T0-Tn are all remapped the on-screen load/unload no longer makes any
sense. Do we have openACE commands to move a non ace-attached toolhead to the load position and sit
ready to manually load filament?"

It did not. openACE takes over T<n> and maps it to a VIRTUAL tool, so the screen's load button -- which
selects with a tool command first -- now selects the wrong head. A direct head is a first-class
destination everywhere else, so it needs a first-class way to be loaded.
"""
import pytest

from tests.klipper.fake_klippy import FakeCommandError
from tests.klipper.test_openace_load import boot as minimal_boot, CFG
from tests.klipper.fake_klippy import FakeFilamentSwitchSensor, FakeHall

def boot(tmp_path):
    # A successful prepare needs the real target's registered macros and mounting
    # evidence. The old fixture omitted both; unchecked OpResult values hid that.
    cfg = CFG.replace("extruder: extruder1", "extruder: extruder1\ndock_sensor: filament_switch_sensor docked1")
    cfg += """
[gcode_macro _CHANGE_TOOL]
gcode:
    RESPOND MSG="change tool"
[gcode_macro _OPENACE_ZRU_PARK]
variable_park_x: -13
variable_park_y: 285
gcode:
    RESPOND MSG="park"
"""
    def setup(printer):
        printer.add_object("custom_hall", FakeHall(4000))
        printer.add_object("filament_switch_sensor docked1", FakeFilamentSwitchSensor(False))
        # RB-28 (Q3): the hand-fed head has a filament sensor; the person's filament reaches it.
        printer.add_object("filament_switch_sensor filament1", FakeFilamentSwitchSensor(True))
        printer.lookup_object("gcode_macro _CHANGE_TOOL").on_call = lambda gcmd: (
            printer.lookup_object("toolhead").set_extruder("extruder1"))
    return minimal_boot(tmp_path, cfg=cfg, setup=setup)


DIRECT = "h1"          # the head these tests load by hand


def hand_tool(gcode, head=DIRECT, tool=4):
    """2026-09-24: a tool IS the route. A head is loadable by hand only once a tool says so."""
    gcode.run("OPENACE_MAP_TOOL TOOL=%d HEAD=%s" % (tool, head))


def test_it_needs_a_tool_that_loads_the_head_by_hand(tmp_path):
    """A tool IS the route. With no tool saying h1 is loaded by hand, there is no hand-fed source for the
    load to belong to, so the command says how to define one rather than inventing it."""
    printer, obj = boot(tmp_path)
    gcode = printer.lookup_object("gcode")
    with pytest.raises(FakeCommandError, match="no tool loads Head 2 by hand"):
        gcode.run("OPENACE_LOAD_DIRECT HEAD=%s TEMP=215" % DIRECT)
    hand_tool(gcode)
    gcode.run("OPENACE_LOAD_DIRECT HEAD=%s TEMP=215" % DIRECT)       # now it has one


def test_a_head_with_both_kinds_of_tool_can_still_be_loaded_by_hand(tmp_path):
    """Operator, 2026-09-24: one head may have both an ACE tool and a manual tool. The old check refused
    any head with an ACE source; what matters is whether a manual tool exists and what is in it NOW."""
    printer, obj = boot(tmp_path)
    gcode = printer.lookup_object("gcode")
    gcode.run("OPENACE_MAP_TOOL TOOL=0 HEAD=%s UNIT=ace0 SLOT=0" % DIRECT)
    hand_tool(gcode)
    gcode.run("OPENACE_LOAD_DIRECT HEAD=%s TEMP=215" % DIRECT)


def test_it_refuses_while_the_head_holds_ace_filament(tmp_path):
    """Load provenance is exclusive per head. Filament from an ACE slot has to go back first."""
    from openace.model.loaded import Evidence, FilamentIdentity, HeadLoad
    from openace.model.topology import Destination
    printer, obj = boot(tmp_path)
    gcode = printer.lookup_object("gcode")
    gcode.run("OPENACE_MAP_TOOL TOOL=0 HEAD=%s UNIT=ace0 SLOT=0" % DIRECT)
    hand_tool(gcode)
    obj.store.loaded.set(DIRECT, HeadLoad.loaded(Destination(DIRECT, "ace0", 0),
                                                 FilamentIdentity("PLA", "#FFFFFF", 210, 60),
                                                 Evidence.TOOLHEAD_SENSOR))
    with pytest.raises(FakeCommandError, match="OPENACE_UNLOAD HEAD=h1"):
        gcode.run("OPENACE_LOAD_DIRECT HEAD=%s TEMP=215" % DIRECT)


def test_it_refuses_a_head_that_does_not_exist_and_says_which_do(tmp_path):
    printer, obj = boot(tmp_path)
    gcode = printer.lookup_object("gcode")
    with pytest.raises(FakeCommandError, match="no head 'h9'"):
        gcode.run("OPENACE_LOAD_DIRECT HEAD=h9")


def test_it_needs_a_temperature_from_somewhere(tmp_path):
    """A direct head with no filament identity yet has no temperature to heat to, and guessing one is
    how you cook PLA at 260."""
    printer, obj = boot(tmp_path)
    gcode = printer.lookup_object("gcode")
    hand_tool(gcode)
    with pytest.raises(FakeCommandError, match="no temperature for Head 2"):
        gcode.run("OPENACE_LOAD_DIRECT HEAD=%s" % DIRECT)


def test_prepare_then_confirm_records_the_load_with_honest_evidence(tmp_path):
    """The two steps, with a person in the middle. What is recorded afterwards says WHICH kind of
    evidence it rests on: a sensor, or somebody saying so."""
    printer, obj = boot(tmp_path)
    gcode = printer.lookup_object("gcode")
    hand_tool(gcode)

    gcode.run("OPENACE_LOAD_DIRECT HEAD=%s TEMP=215" % DIRECT)
    said = " ".join(gcode.responses)
    assert "Push the filament in" in said and "215" in said
    assert obj.operation is None, "the operation was left in flight"

    gcode.run("OPENACE_LOAD_DIRECT HEAD=%s DONE=1" % DIRECT)
    load = obj.store.loaded.get(DIRECT)
    assert load.state == "loaded"
    assert load.destination.head == DIRECT and load.destination.unit is None
    assert load.evidence.value == "toolhead"


def test_it_is_refused_while_a_print_is_running(tmp_path):
    printer, obj = boot(tmp_path)
    gcode = printer.lookup_object("gcode")
    hand_tool(gcode)
    obj.job_active = True
    obj.lifecycle._print_state = lambda: "printing"
    with pytest.raises(FakeCommandError, match="refused while a print is running"):
        gcode.run("OPENACE_LOAD_DIRECT HEAD=%s TEMP=215" % DIRECT)


def test_a_hand_loaded_head_publishes_its_ace_tools_and_slots_as_blocked(tmp_path):
    """Operator, 2026-09-24: a manually loaded head "should be logged and essentially make the head
    temporarily unavailable for swaps (and effectively temporarily disable those slots)". Selection
    already refuses; status must say so BEFORE anyone tries, and the change must be logged both ways."""
    from openace.model.loaded import Evidence, FilamentIdentity, HeadLoad
    from openace.model.topology import Destination
    printer, obj = boot(tmp_path)
    gcode = printer.lookup_object("gcode")
    gcode.run("OPENACE_MAP_TOOL TOOL=0 HEAD=%s UNIT=ace0 SLOT=0" % DIRECT)
    gcode.run("OPENACE_MAP_TOOL TOOL=1 HEAD=h0 UNIT=ace0 SLOT=1")   # another head: unaffected
    hand_tool(gcode)
    st = obj.get_status(0.0)
    assert st["blocked_tools"] == {} and st["blocked_slots"] == []
    gcode.responses.clear()
    obj.store.loaded.set(DIRECT, HeadLoad.loaded(Destination(DIRECT, None, None), FilamentIdentity(),
                                                 Evidence.TOOLHEAD_SENSOR))
    st = obj.get_status(0.0)
    assert [h["hand_loaded"] for h in st["heads"] if h["id"] == DIRECT] == [True]
    assert st["blocked_tools"] == {"0": "head h1 holds hand-loaded filament"}   # not T1, not the hand tool
    assert st["blocked_slots"] == [{"unit": "ace0", "slot": 0, "head": DIRECT}]
    assert any("Head 2 holds hand-loaded filament; its slots (A1) can load once it is pulled out" in r for r in gcode.responses), gcode.responses
    obj.store.loaded.set(DIRECT, HeadLoad.empty(Evidence.TOOLHEAD_SENSOR))
    st = obj.get_status(0.0)
    assert st["blocked_tools"] == {} and st["blocked_slots"] == []
    assert any("Head 2 no longer holds hand-loaded filament; its slots (A1) can load again" in r
               for r in gcode.responses)


def _extrudes(obj, fail_on=None):
    from openace.interfaces.types import OpResult
    calls = []
    def extrude(head, mm, op_id):
        calls.append(mm)
        if fail_on is not None and len(calls) == fail_on:
            return OpResult(False, op_id, "head h1 is not the active extruder")
        from openace.interfaces.types import EventKind
        obj.printer_actions._emit(EventKind.ACTION_DONE, op_id, {"op": "extrude", "head": head, "mm": mm})
        return OpResult(True, op_id)
    obj.printer_actions.extrude = extrude
    return calls


def test_prime_is_sent_in_steps_the_extruder_helper_accepts(tmp_path):
    """Live 2026-09-27: PRIME=20 went out as one 20 mm step, the helper refused anything over 10 mm,
    the refusal was ignored, and openACE said "primed 20mm" with nothing extruded."""
    printer, obj = boot(tmp_path)
    gcode = printer.lookup_object("gcode")
    hand_tool(gcode)
    gcode.run("OPENACE_LOAD_DIRECT HEAD=%s TEMP=215" % DIRECT)
    calls = _extrudes(obj)
    gcode.run("OPENACE_LOAD_DIRECT HEAD=%s DONE=1 PRIME=25" % DIRECT)
    assert calls == [10, 10, 5]
    assert "primed 25mm" in gcode.responses[-1]


def test_a_refused_prime_step_is_reported_not_claimed(tmp_path):
    printer, obj = boot(tmp_path)
    gcode = printer.lookup_object("gcode")
    hand_tool(gcode)
    gcode.run("OPENACE_LOAD_DIRECT HEAD=%s TEMP=215" % DIRECT)
    calls = _extrudes(obj, fail_on=2)
    gcode.run("OPENACE_LOAD_DIRECT HEAD=%s DONE=1 PRIME=20" % DIRECT)
    assert calls == [10, 10]
    said = gcode.responses[-1]
    assert "priming stopped after 10mm of 20mm" in said and "not the active extruder" in said
    assert obj.store.loaded.get(DIRECT).state == "loaded"     # the filament is in; the record says so


def test_without_prime_the_targets_grip_to_nozzle_distance_is_primed(tmp_path):
    """Live 2026-09-27: 20 mm showed nothing at the ZR-Ultra's nozzle; about 80 mm did."""
    printer, obj = boot(tmp_path)
    gcode = printer.lookup_object("gcode")
    hand_tool(gcode)
    gcode.run("OPENACE_LOAD_DIRECT HEAD=%s TEMP=215" % DIRECT)
    calls = _extrudes(obj)
    cls = type(obj.printer_actions)
    had, saved = "DIRECT_PRIME_MM" in cls.__dict__, cls.__dict__.get("DIRECT_PRIME_MM")
    cls.DIRECT_PRIME_MM = 30
    try:
        gcode.run("OPENACE_LOAD_DIRECT HEAD=%s DONE=1" % DIRECT)
    finally:
        if had:
            cls.DIRECT_PRIME_MM = saved
        else:
            del cls.DIRECT_PRIME_MM
    assert calls == [10, 10, 10]


def test_a_head_with_only_a_hand_tool_is_announced_without_an_empty_tool_list(tmp_path):
    printer, obj = boot(tmp_path)
    gcode = printer.lookup_object("gcode")
    hand_tool(gcode)
    gcode.run("OPENACE_LOAD_DIRECT HEAD=%s TEMP=215" % DIRECT)
    gcode.responses.clear()
    gcode.run("OPENACE_LOAD_DIRECT HEAD=%s DONE=1 PRIME=0" % DIRECT)
    said = " ".join(gcode.responses)
    assert "holds hand-loaded filament" in said and "(none)" not in said and "ACE tools" not in said


class _FakeLedHelper:
    def __init__(self):
        self.colors, self.transmits = [], 0

    def set_color(self, index, color):
        self.colors.append((index, color))

    def check_transmit(self, print_time):
        self.transmits += 1


def _led(printer, index):
    from types import SimpleNamespace
    helper = _FakeLedHelper()
    printer.add_object("neopixel T%d_RGB" % index, SimpleNamespace(led_helper=helper))
    return helper


def test_the_head_led_follows_its_sensor_immediately_during_an_operation(tmp_path):
    """Operator, 2026-09-27: during a load or swap the LED lagged the sensor by up to minutes -- the
    vendor client's _RGB_* command waited in the G-code queue behind the running openACE command."""
    printer, obj = boot(tmp_path)
    actions = obj.printer_actions
    if not hasattr(type(actions), "LED_OBJECT"):
        pytest.skip("this target drives no LED")
    helper = _led(printer, obj.store.topology.heads["h0"].extruder_index)
    obj.operation = "select T0"
    try:
        actions._note_sensor("h0", True)
        actions._note_sensor("h0", False)
    finally:
        obj.operation = None
    assert helper.colors == [(None, type(actions).LED_PRESENT), (None, type(actions).LED_ABSENT)]
    assert helper.transmits == 2


def test_outside_an_operation_the_led_is_left_to_the_vendor(tmp_path):
    printer, obj = boot(tmp_path)
    actions = obj.printer_actions
    if not hasattr(type(actions), "LED_OBJECT"):
        pytest.skip("this target drives no LED")
    helper = _led(printer, obj.store.topology.heads["h0"].extruder_index)
    actions._note_sensor("h0", True)
    assert helper.colors == []


def test_missing_prepare_macros_refuse_without_heating_or_claiming_ready(tmp_path):
    printer, obj = minimal_boot(tmp_path)
    gcode = printer.lookup_object("gcode")
    hand_tool(gcode)
    with pytest.raises(FakeCommandError, match="preparation failed.*not registered"):
        gcode.run("OPENACE_LOAD_DIRECT HEAD=h1 TEMP=215")
    assert not any("Push the filament in" in line for line in gcode.responses)
    assert printer.lookup_object("heaters").heater("extruder1").target == 0
    assert obj.operation is None
