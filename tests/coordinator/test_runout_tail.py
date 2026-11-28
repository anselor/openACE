"""ACE spool runout (operator, 2026-11-26): purge the tail at the purge position, record the head empty."""
from openace.model.loaded import Evidence


def test_tail_is_purged_and_the_head_recorded_empty(rig):
    coord, printer = rig["coord"], rig["printer"]
    assert coord.select_tool(0).ok
    printer.calls.clear()
    printer.set_sensor("h0", False)                       # the tail has passed the head sensor
    out = coord.purge_runout_tail("h0")
    assert out.ok and "100 mm" in out.reason, out
    methods = [m for m, _h, _o in printer.calls]
    assert methods[0] == "park" and methods.count("extrude") == 10
    load = coord.loaded.get("h0")
    assert load.state == "empty" and load.evidence is Evidence.TOOLHEAD_SENSOR


def test_not_a_runout_while_the_sensor_still_reads_filament(rig):
    coord, printer = rig["coord"], rig["printer"]
    assert coord.select_tool(0).ok
    printer.calls.clear()
    out = coord.purge_runout_tail("h0")
    assert not out.ok and out.stage == "preflight"
    assert not printer.calls and coord.loaded.get("h0").state == "loaded"


def test_the_ace_slot_emptying_is_not_a_fault_and_the_print_goes_on_to_the_head_sensor(rig):
    """Live 2026-11-27: the spool end left the ACE with 1.5 m still in the tube; openACE declared
    the assist unstoppable, wiped the head record and paused at once."""
    from openace.interfaces.types import ASSIST_BUFFER, AssistCaps
    coord, printer, unit = rig["coord"], rig["printer"], rig["unit"]
    unit.declare(assist=AssistCaps(kind=ASSIST_BUFFER, required_while_loading=True))
    assert coord.select_tool(0).ok
    owner = coord.buffer_owners.get("h0")
    assert owner is not None, "this rig must run the load with feed assist"
    told = []
    coord.config.spool_spent = lambda head, destination: told.append((head, str(destination)))
    faults = []
    coord.config.assist_fault = faults.append
    unit.remove(0)                                        # the spool's end passes the ACE's slot sensor
    assert not faults
    assert told == [("h0", str(owner.destination))]
    assert ("watch_spent_slot", 0) in unit.calls           # the tail in the unit's feeder is watched
    load = coord.loaded.get("h0")
    assert load.state == "loaded" and load.destination == owner.destination
    printer.set_sensor("h0", False)                       # ... and later the tail passes the head sensor
    out = coord.purge_runout_tail("h0")
    assert out.ok, out
    assert coord.loaded.get("h0").state == "empty"


def test_a_pause_while_printing_on_the_tail_can_be_resumed(rig):
    """Live 2026-11-27: the vendor tangle switch paused the print on the tail; RESUME's re-selection
    was refused with "slot ace0:1 is empty", so the print could never continue to the real runout."""
    from openace.interfaces.types import ASSIST_BUFFER, AssistCaps
    coord, printer, unit = rig["coord"], rig["printer"], rig["unit"]
    unit.declare(assist=AssistCaps(kind=ASSIST_BUFFER, required_while_loading=True))
    coord.config.print_active = lambda: True
    assert coord.select_tool(0).ok
    d = coord.loaded.get("h0").destination
    unit.remove(0)
    assert coord._on_tail(d)
    assert coord.resume_destination_problems(d, check_thermal=False) == []
    before = len(unit.moves)
    out = coord.select_tool(0)                            # what RESUME does before continuing
    assert out.ok, out
    assert len(unit.moves) == before                      # nothing is fed from the empty slot
    printer.set_sensor("h0", False)                       # the tail passes the head: no longer "on tail"
    assert not coord._on_tail(d)
