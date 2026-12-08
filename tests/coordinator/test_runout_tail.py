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


# ---------------------------------------------------------------- RB-31: a held tail is released
def _spent_after_a_tool_change(rig, hold=True):
    """h0 prints from ace0:0 with buffer assist; the slot empties; the print changes to h1 (which stops
    h0's assist inside the let-go window, `_prepare_buffer_selection`); the driver notes the tail held."""
    from openace.interfaces.types import ASSIST_BUFFER, AssistCaps
    coord, unit = rig["coord"], rig["unit"]
    unit.declare(assist=AssistCaps(kind=ASSIST_BUFFER, required_while_loading=True), feeds_unflagged=True)
    coord.config.print_active = lambda: True
    assert coord.select_tool(0).ok
    d = coord.loaded.get("h0").destination
    unit.remove(0)
    assert ("watch_spent_slot", 0) in unit.calls
    assert coord.select_tool(2).ok
    assert ("assist_off", 0) in [c[:2] for c in unit.calls]      # h0's assist stopped by the tool change
    if hold:
        unit.hold_tail(0)
    unit.calls.clear()
    return d


def _releases(unit):
    return [m for m in unit.moves if m[0] == "feed" and m[1] == 0 and m[3].endswith(":release-tail")]


def test_a_tool_change_back_to_a_head_on_its_tail_releases_the_held_tail(rig):
    coord, unit = rig["coord"], rig["unit"]
    d = _spent_after_a_tool_change(rig)
    before = len(unit.moves)
    steps = []
    coord.config.progress = lambda event, value: steps.append((event, value))
    assert coord._on_tail(d)
    out = coord.select_tool(0)
    assert out.ok, out
    released = _releases(unit)
    assert len(released) == 1 and released[0][2] == unit.TAIL_WORST_MM
    assert [c for c in unit.calls if c[0] == "release_held_tail"] == [("release_held_tail", 0, released[0][3])]
    assert ("step", ("free_tail", "ace0:0")) in steps
    assert any(c[0] == "stop" and c[1] == 0 for c in unit.calls)          # the release's stop confirmed
    assert not [c for c in unit.calls if c[0] == "assist_on" and c[1] == 0]
    assert len(unit.moves) == before + 1
    load = coord.loaded.get("h0")
    assert load.state == "loaded" and load.destination == d and not load.moving   # Invariant S exemption


def test_nothing_held_means_no_waiter_no_step_and_no_motion(rig):
    coord, unit = rig["coord"], rig["unit"]
    _spent_after_a_tool_change(rig, hold=False)
    motions = []
    real = coord.motion_executor.motion

    def spy(unit_, slot, submission_id, issue, timeout_s, *args, **kw):
        motions.append(submission_id)
        return real(unit_, slot, submission_id, issue, timeout_s, *args, **kw)
    coord.motion_executor.motion = spy
    steps = []
    coord.config.progress = lambda event, value: steps.append((event, value))
    started = rig["clock"].now()
    out = coord.select_tool(0)
    assert out.ok, out
    assert ("holds_tail", 0, "") in unit.calls
    assert not [m for m in motions if m.endswith(":release-tail")]
    assert not [c for c in unit.calls if c[0] == "release_held_tail"]
    assert not [s for s in steps if s[0] == "step" and s[1][0] == "free_tail"]
    assert not _releases(unit)
    assert rig["clock"].now() - started < coord.config.retract_timeout_s


def test_resume_releases_a_held_tail_and_the_pause_itself_pushes_nothing(rig):
    from openace.interfaces.types import ASSIST_BUFFER, AssistCaps
    coord, unit = rig["coord"], rig["unit"]
    unit.declare(assist=AssistCaps(kind=ASSIST_BUFFER, required_while_loading=True), feeds_unflagged=True)
    coord.config.print_active = lambda: True
    assert coord.select_tool(0).ok
    d = coord.loaded.get("h0").destination
    unit.remove(0)
    coord.stop_buffers("print paused: tangle")            # the pause stops the print's assist
    unit.hold_tail(0)
    assert not _releases(unit)                            # nothing pushed because the print paused
    assert coord.resume_destination_problems(d, check_thermal=False) == []
    out = coord.select_tool(0)                            # RESUME's re-selection
    assert out.ok, out
    assert len(_releases(unit)) == 1


def test_a_screen_extrude_on_a_held_head_releases_first(rig):
    coord, unit = rig["coord"], rig["unit"]
    d = _spent_after_a_tool_change(rig)
    order = []
    real = unit.release_held_tail

    def release(slot, timeout_s, op_id):
        order.append("release")
        return real(slot, timeout_s, op_id)
    unit.release_held_tail = release
    coord.stop_buffers("print paused")                    # paused: h1's assist no longer holds the unit
    assert coord.run_with_assist(d, lambda: order.append("extrude")) == ""
    assert order == ["release", "extrude"]


def test_a_load_never_asks_for_a_held_tail(rig):
    from openace.interfaces.types import ASSIST_BUFFER, AssistCaps
    coord, unit = rig["coord"], rig["unit"]
    unit.declare(assist=AssistCaps(kind=ASSIST_BUFFER, required_while_loading=True), feeds_unflagged=True)
    coord.config.print_active = lambda: True
    unit.hold_tail(0)                                     # even with a hold on record
    assert coord.select_tool(0).ok                        # a load from a present slot
    assert ("holds_tail", 0, "") not in unit.calls
    assert not _releases(unit)


def test_a_release_whose_stop_is_not_confirmed_fails_the_selection_and_keeps_the_record(rig):
    coord, unit = rig["coord"], rig["unit"]
    d = _spent_after_a_tool_change(rig)
    fed = []
    real_set_fed = coord.loaded.set_fed
    coord.loaded.set_fed = lambda *a, **k: (fed.append(a), real_set_fed(*a, **k))[1]
    unit.ignore_stops.add(0)
    out = coord.select_tool(0)
    assert not out.ok
    assert "could not confirm" in out.reason and "after freeing the end of its spool" in out.reason
    load = coord.loaded.get("h0")
    assert load.state == "loaded" and load.destination == d and not load.moving
    assert not fed                                       # no stranded-fed record
    assert unit.holds_tail(0)                            # the hold stays: its stop never confirmed
    unit.ignore_stops.discard(0)
    coord.recover()                                      # what Resume does first
    out = coord.select_tool(0)                           # ... and Resume releases again
    assert out.ok, out
    assert len(_releases(unit)) == 2
    assert not unit.holds_tail(0)


def test_a_refused_release_lets_the_selection_continue(rig):
    coord, unit = rig["coord"], rig["unit"]
    _spent_after_a_tool_change(rig)
    unit.refuse_release = True
    out = coord.select_tool(0)
    assert out.ok, out
    assert [c[0] for c in unit.calls if c[0] == "release_held_tail"] == ["release_held_tail"]
    assert not _releases(unit)
    assert unit.holds_tail(0)


def test_a_screen_extrude_does_not_run_when_the_release_stop_is_unconfirmed(rig):
    coord, unit = rig["coord"], rig["unit"]
    d = _spent_after_a_tool_change(rig)
    coord.stop_buffers("print paused")
    unit.ignore_stops.add(0)
    order = []
    why = coord.run_with_assist(d, lambda: order.append("extrude"))
    assert "could not confirm" in why
    assert len(_releases(unit)) == 1 and order == []     # the extrude macro never ran


def test_an_exception_after_the_release_is_issued_still_requests_its_stop(rig):
    coord, unit = rig["coord"], rig["unit"]
    _spent_after_a_tool_change(rig)
    real = coord.motion_executor.motion

    def issue_then_raise(unit_, slot, submission_id, issue, timeout_s, *args, **kw):
        if not submission_id.endswith(":release-tail"):
            return real(unit_, slot, submission_id, issue, timeout_s, *args, **kw)
        issue(submission_id)
        raise RuntimeError("between the issue and the stop")
    coord.motion_executor.motion = issue_then_raise
    try:
        coord.select_tool(0)
    except RuntimeError:
        pass
    assert len(_releases(unit)) == 1
    assert [c for c in unit.calls if c[0] == "stop" and c[1] == 0 and "release-tail:stop" in c[2]]
