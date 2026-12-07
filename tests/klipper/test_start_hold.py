"""RB-14: a failed swap inside START_PRINT holds in place and retries on Resume
(docs/design/2026-12-02-startup-swap-hold.md).

The fake models the parts of the installed WM 1.1.13 Klipper the hold depends on
(analysis/fw_1.1.13_payload in the WM+ repo): `pause_resume/*`, `gcode/script` and the vendor
`quick_stop` endpoints, `idle_timeout.state`, and `printer.quick_stop_flag`.
"""
import json

import pytest

from tests.klipper.test_full_extra import rig  # noqa: F401
from tests.klipper.test_start_boundary import START_LINE, extrusions, vendor_printer


class FakeIdleTimeout:
    def __init__(self):
        self.state = "Printing"
        self.idle_timeout = 600.0

    def get_status(self, eventtime):
        return {"state": self.state}


def hold_printer(r, tmp_path):
    """vendor_printer plus the endpoints, idle_timeout, quick_stop and CANCEL_PRINT of the stock
    firmware. Returns a namespace of handles."""
    pr, events, path = vendor_printer(r, tmp_path)
    printer = r.printer
    gcode, ps = printer.lookup_object("gcode"), printer.lookup_object("print_stats")
    vsd, webhooks = printer.lookup_object("virtual_sdcard"), printer.lookup_object("webhooks")
    idle = FakeIdleTimeout()
    printer.add_object("idle_timeout", idle)
    printer.quick_stop_flag = False
    worker = {"on": True}
    # The shared rig's park macro only RESPONDs, so the head never leaves X0 Y0 and a retried
    # unload's park check fails. The hold tests park for real (review of b87c543, item A).
    park = printer.lookup_object("gcode_macro _OPENACE_ZRU_PARK")
    park.on_call = lambda g: gcode.run_script_from_command("G0 X-13 Y285 F6000")

    def send_cancel_command():
        ps.note_cancel()
        vsd.file_path = None
        pr.is_paused = pr.pause_command_sent = False
    pr.send_cancel_command = send_cancel_command

    def quick_stop(req):
        events.append(("quick_stop", ps.state, idle.state))
        if ps.state in ("printing", "paused"):
            pr.send_cancel_command()
        if idle.state == "Printing":
            printer.quick_stop_flag = True
        # the stock client's worker sends CANCEL_PRINT later (upstream-client-callers.md:1731-1737)
        reactor = printer.get_reactor()
        if worker["on"]:
            reactor.register_timer(lambda e: (gcode.run_script("CANCEL_PRINT"), reactor.NEVER)[1],
                                   reactor.monotonic() + 0.5)
    webhooks.register_endpoint("quick_stop", quick_stop)
    webhooks.register_endpoint("gcode/script", lambda req: gcode.run_script(req.get_str("script")))
    webhooks.register_endpoint("pause_resume/resume", lambda req: gcode.run_script("RESUME"))
    webhooks.register_endpoint("pause_resume/pause", lambda req: gcode.run_script("PAUSE"))
    webhooks.register_endpoint("pause_resume/cancel", lambda req: gcode.run_script("CANCEL_PRINT"))

    cancel = printer.lookup_object("gcode_macro CANCEL_PRINT")   # openACE already wraps it
    def cancel_body(g):
        events.append(("vendor_cancel", bool(printer.quick_stop_flag)))
        if printer.quick_stop_flag:
            return                               # K/gcode.py:191: every line dropped while the flag is set
        heaters = printer.lookup_object("heaters")
        for name in list(heaters.heaters):
            heaters.set_temperature(name, 0.0)
        gcode.run_script_from_command("G1 Z20 F600\nM84")
        ps.note_cancel()
    cancel.on_call = cancel_body
    gcode.register_command("M84", None)
    gcode.register_command("M84", lambda g: events.append("M84"))
    r.run('SDCARD_PRINT_FILE FILENAME="%s" OPENACE_MAP="[[0,0]]"' % path)

    class NS:
        pass
    ns = NS()
    ns.pr, ns.events, ns.ps, ns.vsd, ns.gcode, ns.idle = pr, events, ps, vsd, gcode, idle
    ns.webhooks, ns.heaters = webhooks, printer.lookup_object("heaters")
    ns.worker = worker
    return ns


def start_from_file(r):
    """START_PRINT as the SD reader dispatches it: virtual_sdcard.cmd_from_sd is true throughout."""
    vsd = r.printer.lookup_object("virtual_sdcard")
    return vsd.run_sd_line(r.printer.lookup_object("gcode"), START_LINE)


def block_slot(r):
    r.device.remove(0)
    assert r.wait(lambda: r.obj.units["ace0"].driver.snapshot().slots[0].present is False)


def at(r, delay, fn):
    """Run `fn(eventtime)` from the reactor `delay` seconds from now, as a webhook would arrive.
    `fn` may return a later wake time to poll."""
    reactor = r.printer.get_reactor()
    return reactor.register_timer(fn, reactor.monotonic() + delay)


def when_slot_back_then(r, call):
    """Put the spool back; once the unit reports it, make `call()` (the Resume)."""
    r.device.insert(0, material="PLA")
    def poll(eventtime):
        if r.obj.units["ace0"].driver.snapshot().slots[0].present:
            call()
            return r.printer.get_reactor().NEVER
        return eventtime + 0.1
    return poll


def held(r):
    return getattr(r.obj, "_hold", None)


def g28_count(ns):
    return sum(1 for e in ns.events if isinstance(e, tuple) and e[0] == "start_macro")


# --------------------------------------------------------------------------------------- 1, 2
def test_a_refused_first_load_holds_in_place_and_resume_continues_start_print_once(rig, tmp_path):
    r = rig()
    r.setup_map()
    ns = hold_printer(r, tmp_path)
    block_slot(r)
    seen = {}

    def look(eventtime):
        h = held(r)
        seen.update(held=h is not None, state=ns.ps.state, paused=ns.pr.is_paused,
                    ui=r.obj._hold_status(eventtime) if h is not None else None,
                    op=dict(r.obj.progress.operation or {}))
        at(r, 0.2, when_slot_back_then(r, lambda: ns.webhooks.call(
            "openace/hold", {"id": h.op_id, "action": "resume"})))
        return r.printer.get_reactor().NEVER
    at(r, 1.0, look)
    start_from_file(r)
    assert seen["held"] and seen["state"] == "paused" and seen["paused"]
    assert seen["op"]["result"] is None and seen["op"].get("held") is True
    json.dumps(seen["ui"], allow_nan=False)
    assert seen["ui"]["head"] == "Head 1" and seen["ui"]["source"] == "A1"
    # the macro carried on from the T line: heat and purge ran once, no replay, no vendor PAUSE
    assert "start_macro_done" in ns.events and g28_count(ns) == 1
    assert "vendor_pause" not in ns.events
    assert extrusions(r) == ["G1 Y150 E20 F1000"]
    assert r.obj._interrupted_start is None and held(r) is None
    assert ns.ps.state == "printing" and not ns.pr.is_paused and not ns.vsd.must_pause_work
    assert r.obj.progress.operation["result"] == "complete"
    assert r.obj.resume_transaction.pending is None


def test_a_retry_that_fails_again_holds_again_with_the_same_operation(rig, tmp_path):
    r = rig()
    r.setup_map()
    ns = hold_printer(r, tmp_path)
    block_slot(r)
    ids, holds = [], []

    def op():
        o = r.obj.progress.operation
        return (o["id"], o["result"])

    def first(eventtime):
        h = held(r)
        ids.append(op())
        ns.webhooks.call("pause_resume/resume")               # still blocked: the retry fails
        at(r, 2.0, second)
        return r.printer.get_reactor().NEVER

    def second(eventtime):
        h = held(r)
        if h is None or h.state != "holding" or h.holds < 2:
            return eventtime + 0.2
        ids.append(op())
        holds.append(h.holds)
        at(r, 0.2, when_slot_back_then(r, lambda: ns.webhooks.call("gcode/script", {"script": "RESUME"})))
        return r.printer.get_reactor().NEVER
    at(r, 1.0, first)
    start_from_file(r)
    assert holds == [2] and ids[0] == ids[1] and ids[0][1] is None   # one open operation throughout
    assert "start_macro_done" in ns.events and g28_count(ns) == 1
    assert extrusions(r) == ["G1 Y150 E20 F1000"]
    # no stock RESUME queued behind the hold
    assert ns.gcode.external_queue == [] and "vendor_resume" not in ns.events


# --------------------------------------------------------------------------------------- 3
def test_pause_requests_during_a_hold_do_nothing_and_other_gcode_still_queues(rig, tmp_path):
    r = rig()
    r.setup_map()
    ns = hold_printer(r, tmp_path)
    block_slot(r)
    answers = {}

    def poke(eventtime):
        h = held(r)
        ns.webhooks.call("pause_resume/pause")
        answers["abort_pause"] = ns.webhooks.call("openace/abort", {"id": h.op_id, "intent": "pause"})
        ns.webhooks.call("gcode/script", {"script": "OPENACE_JOG HEAD=h0 MM=5"})
        answers["queued"] = list(ns.gcode.external_queue)
        answers["release"] = h.release
        ns.gcode.external_queue[:] = []                      # do not let the queued jog run afterwards
        ns.webhooks.call("openace/hold", {"id": h.op_id, "action": "cancel"})
        return r.printer.get_reactor().NEVER
    at(r, 1.0, poke)
    start_from_file(r)
    assert answers["abort_pause"]["aborting"] is False
    assert answers["queued"] == ["OPENACE_JOG HEAD=h0 MM=5"]
    assert answers["release"] is None
    assert any("already paused" in m for m in ns.gcode.responses)


# --------------------------------------------------------------------------------------- 4
def test_cancel_through_abort_takes_todays_path_and_cancel_print_runs_after(rig, tmp_path):
    r = rig()
    r.setup_map()
    ns = hold_printer(r, tmp_path)
    block_slot(r)

    def stop(eventtime):
        ns.webhooks.call("openace/abort", {"reason": "Stop on the screen"})
        ns.webhooks.call("pause_resume/cancel")
        return r.printer.get_reactor().NEVER
    at(r, 1.0, stop)
    start_from_file(r)
    assert ns.events.count("vendor_pause") == 1             # the boundary parked before CANCEL_PRINT ran
    assert ("vendor_cancel", False) in ns.events and "M84" in ns.events
    assert ns.ps.state == "cancelled" and extrusions(r) == []
    assert held(r) is None


def test_abort_alone_leaves_the_print_paused_with_todays_replay(rig, tmp_path):
    r = rig()
    r.setup_map()
    ns = hold_printer(r, tmp_path)
    block_slot(r)
    at(r, 1.0, lambda e: (ns.webhooks.call("openace/abort", {}), r.printer.get_reactor().NEVER)[1])
    start_from_file(r)
    assert ns.pr.is_paused and ns.ps.state == "paused"
    assert r.obj._interrupted_start["macro"] == "START_PRINT"
    assert "start_macro_done" not in ns.events


# --------------------------------------------------------------------------------------- 5
@pytest.mark.parametrize("cancel_first", [False, True])
def test_the_stock_quick_stop_waits_for_the_line_and_idle_timeout_so_cancel_print_runs(rig, tmp_path, cancel_first):
    r = rig()
    r.setup_map()
    ns = hold_printer(r, tmp_path)
    block_slot(r)

    def stop(eventtime):
        if cancel_first:
            ns.webhooks.call("gcode/script", {"script": "CANCEL_PRINT"})
        ns.webhooks.call("quick_stop")
        return r.printer.get_reactor().NEVER
    at(r, 1.0, stop)
    start_from_file(r)
    # the line has returned; quick_stop has not run yet because idle_timeout still reads Printing
    assert not any(isinstance(e, tuple) and e[0] == "quick_stop" for e in ns.events)
    if cancel_first:
        assert ns.events.count("vendor_pause") == 1                   # path A won (R2-2)
    else:
        assert "vendor_pause" not in ns.events                        # path B: native pause only
        assert r.obj._interrupted_start["macro"] == "START_PRINT"      # R2-5: replay recorded
        assert ns.pr.is_paused and ns.ps.state == "paused"
    ns.idle.state = "Ready"
    assert r.wait(lambda: any(isinstance(e, tuple) and e[0] == "quick_stop" for e in ns.events))
    assert not r.printer.quick_stop_flag
    assert r.wait(lambda: ("vendor_cancel", False) in ns.events)
    assert ("vendor_cancel", True) not in ns.events and "M84" in ns.events
    assert ns.ps.state == "cancelled"


def test_a_quick_stop_with_idle_timeout_stuck_is_called_after_five_seconds(rig, tmp_path):
    r = rig()
    r.setup_map()
    ns = hold_printer(r, tmp_path)
    block_slot(r)
    at(r, 1.0, lambda e: (ns.webhooks.call("quick_stop"), r.printer.get_reactor().NEVER)[1])
    start_from_file(r)
    r.printer.get_reactor().advance(6.0)
    assert any(isinstance(e, tuple) and e[0] == "quick_stop" for e in ns.events)


# --------------------------------------------------------------------------------------- 6
def test_an_outside_stop_makes_the_hold_stand_down_without_gcode(rig, tmp_path):
    r = rig()
    r.setup_map()
    ns = hold_printer(r, tmp_path)
    block_slot(r)
    ns.heaters.set_temperature("extruder", 200.0)
    before = {}

    def outside(eventtime):
        before["log"] = len(r.printer.lookup_object("gcode_move").log)
        ns.pr.send_cancel_command()                       # a quick stop that bypassed the wrapper
        return r.printer.get_reactor().NEVER
    at(r, 1.0, outside)
    start_from_file(r)
    assert held(r) is None and "vendor_pause" not in ns.events
    assert ns.ps.state == "cancelled"
    assert len(r.printer.lookup_object("gcode_move").log) == before["log"]
    assert ns.heaters.heater("extruder").target == 0.0


# --------------------------------------------------------------------------------------- 7
def test_a_wrapper_whose_hold_check_raises_falls_through_to_the_original(rig, tmp_path):
    r = rig()
    r.setup_map()
    ns = hold_printer(r, tmp_path)
    r.obj._hold_install_wrappers()
    r.obj._hold = object()                     # a broken hold: every attribute access raises
    try:
        ns.webhooks.call("pause_resume/resume")
        ns.webhooks.call("gcode/script", {"script": "RESUME"})
    finally:
        r.obj._hold = None
    assert not r.printer.is_shutdown()
    assert "vendor_resume" not in ns.events          # the original RESUME ran: not paused, did nothing


def test_no_endpoint_table_means_no_wrappers_and_the_hold_endpoint_still_answers(rig, tmp_path):
    r = rig()
    r.setup_map()
    wh = r.printer.lookup_object("webhooks")
    saved = wh._endpoints
    try:
        del wh._endpoints
        r.obj._hold_install_wrappers()           # logs, does not raise
    finally:
        wh._endpoints = saved
    assert wh.call("openace/hold", {"action": "resume"})["accepted"] is False


# --------------------------------------------------------------------------------------- 9, 10, 11, 12
def test_flags_are_cleared_as_one_unit_before_the_retry_and_lending_masks_only_openaces_view(rig, tmp_path):
    r = rig()
    r.setup_map()
    ns = hold_printer(r, tmp_path)
    block_slot(r)
    seen = {}

    def during(eventtime):
        h = held(r)
        # an async fault's native suspension, as suspension.py sets it
        ns.vsd.must_pause_work, ns.pr.pause_command_sent = True, True
        r.obj.native_suspension.request("a fault during the hold")
        seen["paused_after_request"] = ns.pr.is_paused
        seen["jog"] = ns.webhooks.call("openace/hold", {"id": h.op_id, "action": "run",
                                                         "command": "OPENACE_STATUS"})
        seen["t3"] = ns.webhooks.call("openace/hold", {"id": h.op_id, "action": "run", "command": "T3"})
        seen["m84"] = ns.webhooks.call("openace/hold", {"id": h.op_id, "action": "run", "command": "M84"})
        at(r, 0.2, when_slot_back_then(r, lambda: ns.webhooks.call("openace/hold",
                                                                   {"id": h.op_id, "action": "resume"})))
        return r.printer.get_reactor().NEVER

    original = r.obj.cmd_STATUS
    def status(gcmd):
        seen["from_file"] = r.obj.command_from_file()
        seen["boundary"] = r.obj._start_boundary
        seen["cmd_from_sd"] = ns.vsd.cmd_from_sd
        return original(gcmd)
    r.printer.lookup_object("gcode").register_command("OPENACE_STATUS", None)
    r.printer.lookup_object("gcode").register_command("OPENACE_STATUS", status)
    at(r, 1.0, during)
    start_from_file(r)
    assert seen["paused_after_request"] is True
    assert seen["jog"]["accepted"] is True and seen["t3"]["accepted"] is False and seen["m84"]["accepted"] is False
    assert seen["from_file"] is False and seen["boundary"] is None and seen["cmd_from_sd"] is True
    assert "start_macro_done" in ns.events
    assert not ns.vsd.must_pause_work and not ns.pr.pause_command_sent and not ns.pr.is_paused
    assert r.obj.native_suspension.ticket is None


def test_the_nozzle_timer_turns_nozzles_off_keeps_the_bed_and_resume_heats_back(rig, tmp_path):
    r = rig()
    r.setup_map()
    ns = hold_printer(r, tmp_path)
    ns.idle.idle_timeout = 30.0                          # read from the idle_timeout object
    block_slot(r)
    ns.heaters.set_temperature("extruder", 215.0)
    ns.heaters.set_temperature("heater_bed", 55.0)
    seen = {}

    def check(eventtime):
        h = held(r)
        if h is None or not h.nozzles_off_at:
            return eventtime + 1.0
        seen["nozzle"] = ns.heaters.heater("extruder").target
        seen["bed"] = ns.heaters.heater("heater_bed").target
        seen["ui"] = r.obj._hold_status(eventtime)
        at(r, 0.2, when_slot_back_then(r, lambda: ns.webhooks.call("openace/hold",
                                                                   {"id": h.op_id, "action": "resume"})))
        return r.printer.get_reactor().NEVER
    at(r, 1.0, check)
    start_from_file(r)
    assert seen["nozzle"] == 0.0 and seen["bed"] == 55.0
    assert seen["ui"]["nozzles_off"] is True
    assert ns.heaters.heater("heater_bed").target == 55.0
    assert ("extruder", 215.0, False) in ns.heaters.calls
    assert "start_macro_done" in ns.events


# --------------------------------------------------------------------------------------- 17
def test_a_start_macro_typed_at_the_console_keeps_todays_replay(rig, tmp_path):
    r = rig()
    r.setup_map()
    ns = hold_printer(r, tmp_path)
    block_slot(r)
    r.run(START_LINE)                                     # not from the file: no hold
    assert held(r) is None and ns.events.count("vendor_pause") == 1
    assert r.obj._interrupted_start["macro"] == "START_PRINT"


def test_a_target_without_the_hold_policy_keeps_todays_replay(rig, tmp_path):
    r = rig()
    r.setup_map()
    ns = hold_printer(r, tmp_path)
    block_slot(r)
    r.obj.adapter.START_MACRO_FAULT_POLICY = {}
    try:
        start_from_file(r)
    finally:
        del r.obj.adapter.START_MACRO_FAULT_POLICY
    assert held(r) is None and ns.events.count("vendor_pause") == 1


# --------------------------------------------------------------------------------------- exit checkpoint
def test_a_fault_latched_as_start_print_finishes_pauses_between_lines_and_resume_does_not_replay(rig, tmp_path):
    """Deviation from spec 3.2 row 3 (reported): START_PRINT has finished, so nothing in it remains
    to hold. The fault becomes the ordinary between-lines pause; Resume re-selects the tool."""
    from openace.interfaces.faults import OpenACEFault, UNIT_COMMUNICATION, RETRY_AFTER_FIX
    r = rig()
    r.setup_map()
    ns = hold_printer(r, tmp_path)
    macro = r.printer.lookup_object("gcode_macro START_PRINT")
    body = macro.on_call

    def body_then_fault(g):
        body(g)
        r.obj._latch_fault(OpenACEFault(UNIT_COMMUNICATION, "the ACE stopped responding",
                                        retry=RETRY_AFTER_FIX, unit="ace0"))
    macro.on_call = body_then_fault
    start_from_file(r)
    assert "start_macro_done" in ns.events and ns.pr.is_paused
    assert r.obj._interrupted_start["macro"] == "T0"
    macro.on_call = body
    r.run("RESUME")
    assert g28_count(ns) == 1 and "vendor_resume" in ns.events
    assert not ns.pr.is_paused and r.obj._interrupted_start is None


SCREEN_RETRY = """
[gcode_macro SCREEN_HOLD_RESUME]
variable_openace_hold_resume: True
gcode:
  RESPOND MSG=screen_retry
"""


def test_a_screen_marked_resume_macro_during_a_hold_releases_it_and_never_runs(rig, tmp_path):
    """W11 / REL-02: a screen's retry macro, like its RESUME macro, assumes a PAUSE ran, so during a
    hold it must release the hold and never run. The screen marks the macro in its own config with
    `variable_openace_hold_resume: True`; openACE names no screen's commands."""
    r = rig(extra=SCREEN_RETRY)
    r.setup_map()
    ns = hold_printer(r, tmp_path)
    macro = r.printer.lookup_object("gcode_macro SCREEN_HOLD_RESUME")
    block_slot(r)
    at(r, 1.0, lambda e: (at(r, 0.2, when_slot_back_then(r, lambda: ns.webhooks.call(
        "gcode/script", {"script": "SCREEN_HOLD_RESUME TOOL=0"}))), r.printer.get_reactor().NEVER)[1])
    start_from_file(r)
    assert "start_macro_done" in ns.events and macro.calls == [] and ns.gcode.external_queue == []


def test_a_user_listed_resume_command_still_releases_a_hold(rig, tmp_path):
    """`hold_resume_commands` stays a plain user option (empty by default): a user may name a screen
    command while that screen has not marked a macro yet. It adds to the marked names."""
    r = rig(extra="hold_resume_commands: SCREEN_RETRY_TOOL\n")
    r.setup_map()
    ns = hold_printer(r, tmp_path)
    ran = []
    ns.gcode.register_command("SCREEN_RETRY_TOOL", lambda g: ran.append(g))
    block_slot(r)
    at(r, 1.0, lambda e: (at(r, 0.2, when_slot_back_then(r, lambda: ns.webhooks.call(
        "gcode/script", {"script": "SCREEN_RETRY_TOOL TOOL=0"}))), r.printer.get_reactor().NEVER)[1])
    start_from_file(r)
    assert "start_macro_done" in ns.events and ran == [] and ns.gcode.external_queue == []


def test_marked_macros_are_collected_at_ready_and_unmarked_ones_are_not(rig):
    extra = SCREEN_RETRY + """
[gcode_macro NOT_MARKED]
gcode:
  RESPOND MSG=x

[gcode_macro MARKED_FALSE]
variable_openace_hold_resume: False
gcode:
  RESPOND MSG=y
"""
    r = rig(extra="hold_resume_commands: user_cmd\n" + extra)
    assert r.obj._hold_resume_commands() == ("USER_CMD", "SCREEN_HOLD_RESUME")


def test_the_bare_gcode_macro_module_object_is_skipped():
    """Klipper's lookup_objects("gcode_macro") also returns the module object itself (klippy.py:82-90),
    which has no `variables`."""
    from tests.klipper.loader import load_extra
    mod = load_extra()

    class Module:
        pass

    class Macro:
        variables = {"openace_hold_resume": True}

    class Printer:
        def lookup_objects(self, module=None):
            return [("gcode_macro", Module()), ("gcode_macro Screen_Resume", Macro())]
    assert mod.marked_hold_resume_macros(Printer()) == ("SCREEN_RESUME",)


def test_with_no_marked_macro_and_no_option_only_resume_releases(rig):
    r = rig()
    assert r.obj._hold_resume_commands() == ()
    from openace.binding.hold import RESUME, script_release
    assert script_release("RESUME", r.obj._hold_resume_commands()) == RESUME
    assert script_release("SCREEN_HOLD_RESUME", r.obj._hold_resume_commands()) is None


# --------------------------------------------------------------------------------------- review of 57255cc
def resume_when_back(r, ns):
    def first(eventtime):
        h = held(r)
        at(r, 0.2, when_slot_back_then(r, lambda: ns.webhooks.call("openace/hold",
                                                                   {"id": h.op_id, "action": "resume"})))
        return r.printer.get_reactor().NEVER
    return first


def when_retrying(r, fn):
    def poll(e):
        h = held(r)
        if h is None or h.state != "retrying":
            return e + 0.05
        fn(h)
        return r.printer.get_reactor().NEVER
    return poll


def test_an_outside_cancel_while_the_retry_moves_stops_it_and_start_print_does_not_continue(rig, tmp_path):
    r = rig()
    r.setup_map()
    ns = hold_printer(r, tmp_path)
    block_slot(r)
    at(r, 1.0, resume_when_back(r, ns))
    at(r, 1.0, when_retrying(r, lambda h: ns.pr.send_cancel_command()))
    start_from_file(r)
    assert "start_macro_done" not in ns.events and extrusions(r) == []
    assert held(r) is None and ns.ps.state == "cancelled"


def test_a_pause_while_the_retry_moves_stops_it_and_holds_again(rig, tmp_path):
    r = rig()
    r.setup_map()
    ns = hold_printer(r, tmp_path)
    block_slot(r)
    seen = {}

    def pause(h):
        seen["answer"] = ns.webhooks.call("openace/abort", {"id": h.op_id, "intent": "pause"})

        def again(e):
            hh = held(r)
            if hh is None or hh.state != "holding" or hh.holds < 2:
                return e + 0.1
            seen["holds"] = hh.holds
            seen["ps"] = ns.ps.state
            # The harness's head sensor only ever turns on (setup_map trips it when a feed starts);
            # nothing clears it on a pull-back. Model the pulled-back filament leaving the sensor.
            r.printer.lookup_object("filament_switch_sensor filament0").set(False)
            ns.webhooks.call("openace/hold", {"id": hh.op_id, "action": "resume"})   # finish the change
            return r.printer.get_reactor().NEVER
        at(r, 0.1, again)
    at(r, 1.0, resume_when_back(r, ns))
    at(r, 1.0, when_retrying(r, pause))
    start_from_file(r)
    assert seen["answer"]["aborting"] is True and seen["holds"] == 2 and seen["ps"] == "paused"
    assert held(r) is None and "start_macro_done" in ns.events and g28_count(ns) == 1
    assert r.obj.store.loaded.get("h0").state == "loaded" and ns.ps.state == "printing"
    assert any("paused during a filament change at start-up" in m for m in ns.gcode.responses)


def test_an_error_during_resume_recovery_keeps_the_hold_and_the_print(rig, tmp_path):
    r = rig()
    r.setup_map()
    ns = hold_printer(r, tmp_path)
    block_slot(r)
    original = r.obj._hold_recover
    calls = []

    def boom(gcmd):
        calls.append(1)
        if len(calls) == 1:
            raise r.printer.command_error("recovery raised")
        return original(gcmd)
    r.obj._hold_recover = boom
    seen = {}

    def first(eventtime):
        h = held(r)
        ns.webhooks.call("openace/hold", {"id": h.op_id, "action": "resume"})

        def after(e):
            hh = held(r)
            if hh is None or hh.state != "holding" or not calls:
                return e + 0.1
            seen["still_held"] = hh is h and ns.ps.state == "paused"
            at(r, 0.2, when_slot_back_then(r, lambda: ns.webhooks.call(
                "openace/hold", {"id": h.op_id, "action": "resume"})))
            return r.printer.get_reactor().NEVER
        at(r, 0.5, after)
        return r.printer.get_reactor().NEVER
    at(r, 1.0, first)
    start_from_file(r)
    assert seen["still_held"] and len(calls) == 2
    assert "start_macro_done" in ns.events and held(r) is None


def test_a_stale_hold_is_never_left_after_an_error_escapes(rig, tmp_path):
    r = rig()
    r.setup_map()
    ns = hold_printer(r, tmp_path)
    block_slot(r)

    def first(eventtime):
        r.printer.invoke_shutdown("test shutdown during the hold")
        return r.printer.get_reactor().NEVER
    at(r, 1.0, first)
    try:
        start_from_file(r)
    except Exception:
        pass
    assert held(r) is None


def test_cancel_while_heating_back_stops_without_the_retry(rig, tmp_path):
    r = rig()
    r.setup_map()
    ns = hold_printer(r, tmp_path)
    ns.idle.idle_timeout = 20.0
    ns.heaters.ramp_c_per_s = 0.5                         # slow re-heat, so the cancel lands during it
    block_slot(r)
    ns.heaters.set_temperature("extruder", 215.0)
    ns.heaters.heater("extruder").current = 215.0

    def check(eventtime):
        h = held(r)
        if h is None or not h.nozzles_off_at:
            return eventtime + 1.0
        ns.heaters.heater("extruder").current = 25.0

        def go():
            ns.webhooks.call("openace/hold", {"id": h.op_id, "action": "resume"})

            def cancel(e):
                if h.state != "resuming":
                    return e + 0.1
                ns.webhooks.call("openace/hold", {"id": h.op_id, "action": "cancel"})
                return r.printer.get_reactor().NEVER
            at(r, 0.5, cancel)
        at(r, 0.2, when_slot_back_then(r, go))
        return r.printer.get_reactor().NEVER
    at(r, 1.0, check)
    start_from_file(r)
    assert "start_macro_done" not in ns.events and ns.events.count("vendor_pause") == 1
    assert r.obj._interrupted_start["macro"] == "START_PRINT"


def test_a_fault_reported_during_a_successful_retry_holds_again(rig, tmp_path):
    r = rig()
    r.setup_map()
    ns = hold_printer(r, tmp_path)
    block_slot(r)
    seen = {}

    def report(h):
        r.obj._assist_fault("feed assist fault on A1", unit="ace0")   # the real source (review 14)

        def again(e):
            hh = held(r)
            if hh is None or hh.state != "holding" or hh.holds < 2:
                return e + 0.1
            seen["reason"] = hh.reason
            ns.webhooks.call("openace/hold", {"id": hh.op_id, "action": "resume"})
            return r.printer.get_reactor().NEVER
        at(r, 0.1, again)
    at(r, 1.0, resume_when_back(r, ns))
    at(r, 1.0, when_retrying(r, report))
    start_from_file(r)
    assert "feed assist fault" in seen["reason"]
    assert "start_macro_done" in ns.events and held(r) is None
    # the deferred formal PAUSE that _assist_fault armed stands down once the line is free
    r.wait(lambda: False, timeout=1.0)
    assert not ns.pr.is_paused and "vendor_pause" not in ns.events and ns.ps.state == "printing"


def test_the_hold_endpoint_requires_the_held_id(rig, tmp_path):
    r = rig()
    r.setup_map()
    ns = hold_printer(r, tmp_path)
    block_slot(r)
    seen = {}

    def first(eventtime):
        h = held(r)
        seen["no_id"] = ns.webhooks.call("openace/hold", {"action": "resume"})
        seen["release"] = h.release
        ns.webhooks.call("openace/hold", {"id": h.op_id, "action": "cancel"})
        return r.printer.get_reactor().NEVER
    at(r, 1.0, first)
    start_from_file(r)
    assert seen["no_id"]["accepted"] is False and seen["release"] is None



def test_a_quick_stop_with_no_cancel_afterwards_turns_heaters_off_after_the_backstop(rig, tmp_path):
    r = rig()
    r.setup_map()
    ns = hold_printer(r, tmp_path)
    ns.worker["on"] = False                               # a client that sends no CANCEL_PRINT
    ns.idle.state = "Ready"
    block_slot(r)
    ns.heaters.set_temperature("extruder", 215.0)
    ns.heaters.set_temperature("heater_bed", 55.0)
    at(r, 1.0, lambda e: (ns.webhooks.call("quick_stop"), r.printer.get_reactor().NEVER)[1])
    start_from_file(r)
    assert r.wait(lambda: any(isinstance(e, tuple) and e[0] == "quick_stop" for e in ns.events))
    assert ns.ps.state == "cancelled" and ns.heaters.heater("heater_bed").target == 55.0
    r.printer.get_reactor().advance(31.0)
    assert ns.heaters.heater("extruder").target == 0.0 and ns.heaters.heater("heater_bed").target == 0.0


def test_a_quick_stop_while_the_retry_moves_never_runs_before_the_line_is_free(rig, tmp_path):
    """R2-4: the cap turns heaters off but the original quick stop waits for the operation's stop."""
    r = rig()
    r.setup_map()
    ns = hold_printer(r, tmp_path)
    ns.idle.state = "Ready"
    r.obj.HOLD_QUICK_STOP_CAP_S = 0.0
    block_slot(r)
    ns.heaters.set_temperature("extruder", 215.0)
    seen = {}

    def stop(h):
        ns.webhooks.call("quick_stop")
        seen["mutex"] = ns.gcode.mutex_held
        seen["early"] = any(isinstance(e, tuple) and e[0] == "quick_stop" for e in ns.events)
    at(r, 1.0, resume_when_back(r, ns))
    at(r, 1.0, when_retrying(r, stop))
    start_from_file(r)
    assert seen["mutex"] and not seen["early"]
    assert "start_macro_done" not in ns.events and "vendor_pause" not in ns.events
    assert r.wait(lambda: any(isinstance(e, tuple) and e[0] == "quick_stop" for e in ns.events))
    assert ns.heaters.heater("extruder").target == 0.0


def test_a_pause_during_the_first_load_at_start_up_holds_with_the_pause_wording(rig, tmp_path):
    """UX-07 at start-up (W3): the scoped stop with intent pause ends in a hold, not a replay."""
    r = rig()
    r.setup_map()
    ns = hold_printer(r, tmp_path)
    seen = {}

    def pause(e):
        op = r.obj.progress.operation
        if not (op and op["result"] is None and op["kind"] == "select" and r.obj.operation):
            return e + 0.05
        seen["answer"] = ns.webhooks.call("openace/abort", {"id": op["id"], "intent": "pause"})

        def holding(e2):
            h = held(r)
            if h is None or h.state != "holding":
                return e2 + 0.1
            seen["ps"] = ns.ps.state
            ns.webhooks.call("openace/hold", {"id": h.op_id, "action": "cancel"})
            return r.printer.get_reactor().NEVER
        at(r, 0.1, holding)
        return r.printer.get_reactor().NEVER
    at(r, 0.0, pause)
    start_from_file(r)
    assert seen["answer"]["aborting"] is True and seen["ps"] == "paused"
    assert any("paused during a filament change at start-up" in m for m in ns.gcode.responses)
    assert "start_macro_done" not in ns.events


def test_a_lent_jog_runs_during_the_hold(rig, tmp_path):
    r = rig()
    r.setup_map()
    ns = hold_printer(r, tmp_path)
    block_slot(r)
    seen = {}

    def lend(e):
        h = held(r)
        seen["jog"] = ns.webhooks.call("openace/hold", {"id": h.op_id, "action": "run", "command": "OPENACE_JOG",
                                                         "params": {"HEAD": "h0", "MM": "5"}})
        seen["state"] = h.state
        ns.webhooks.call("openace/hold", {"id": h.op_id, "action": "cancel"})
        return r.printer.get_reactor().NEVER
    at(r, 1.0, lend)
    start_from_file(r)
    assert seen["jog"]["accepted"] is True, seen
    assert seen["state"] == "holding"


def test_a_unit_unplugged_during_the_hold_needs_one_resume_after_it_is_back(rig, tmp_path):
    """R2-7 / H6: recovery settles the faults it resolved, so one press continues."""
    r = rig()
    r.setup_map()
    ns = hold_printer(r, tmp_path)
    block_slot(r)
    presses = []

    def unplug(e):
        h = held(r)
        r.obj.units["ace0"].driver.close("unplugged during the hold")

        def back(e2):
            rt = r.obj.units["ace0"]
            if rt.driver is None or not rt.driver.snapshot().connected or getattr(rt, "_auto_reopen_pending", False):
                return e2 + 0.2
            def press():
                presses.append(1)
                ns.webhooks.call("openace/hold", {"id": h.op_id, "action": "resume"})
            at(r, 0.2, when_slot_back_then(r, press))
            return r.printer.get_reactor().NEVER
        at(r, 0.5, back)
        return r.printer.get_reactor().NEVER
    at(r, 1.0, unplug)
    start_from_file(r)
    assert presses == [1] and "start_macro_done" in ns.events and held(r) is None


# --------------------------------------------------------------------------------------- heater catch point
def test_a_routed_heat_wait_that_loses_the_unit_inside_start_print_holds_and_reruns_the_wait(rig, tmp_path):
    """Spec 3.2 row 2: a filament fault in a routed M109 nested in START_PRINT holds; Resume re-runs
    the heat wait, not START_PRINT (no second homing or meshing)."""
    from tests.klipper.test_m109_continuation import setup, lose_driver_during_wait
    r, pr, gcode, native, events = setup(rig, tmp_path)
    starts = []

    def start_body(gcmd):
        starts.append(1)
        gcode.run_script_from_command('T0\nM109 S230\nG1 E20')
    r.printer.lookup_object('gcode_macro START_PRINT').on_call = start_body
    lose_driver_during_wait(r)
    seen = {}

    def watch(e):
        h = held(r)
        if h is None:
            return e + 0.1
        seen["op"] = dict(r.obj.progress.operation)
        seen["ps"] = r.printer.lookup_object("print_stats").state
        rt = r.obj.units['ace0']
        if rt.driver is None or not rt.driver.snapshot().connected or getattr(rt, '_auto_reopen_pending', False):
            return e + 0.2
        r.printer.lookup_object("webhooks").call("openace/hold", {"id": h.op_id, "action": "resume"})
        return r.printer.get_reactor().NEVER
    at(r, 0.1, watch)
    r.printer.lookup_object('virtual_sdcard').run_sd_line(gcode, START_LINE)
    assert seen["ps"] == "paused" and seen["op"]["kind"] == "hold" and seen["op"]["result"] is None
    assert starts == [1] and 'G1 E20' in r.printer.lookup_object('gcode_move').log
    assert held(r) is None and not pr.is_paused and r.obj._interrupted_start is None
    assert native.heaters['extruder'].base.target == 230.
    assert r.obj.progress.operation["kind"] == "hold" and r.obj.progress.operation["result"] == "complete"



def test_an_error_that_abandons_the_hold_clears_its_pause_as_one_unit(rig, tmp_path):
    """Review of b87c543, item C: whatever path abandons a hold, its pause display and the native
    suspension go together, and the print does not read paused because of it."""
    r = rig()
    r.setup_map()
    ns = hold_printer(r, tmp_path)
    block_slot(r)
    original = r.obj._select_impl

    def first(eventtime):
        h = held(r)
        ns.vsd.must_pause_work, ns.pr.pause_command_sent = True, True      # a suspension in place

        def boom(gcmd, tool, stream=False):
            raise r.printer.command_error("an unexpected printer error during the retry")
        r.obj._select_impl = boom
        ns.webhooks.call("openace/hold", {"id": h.op_id, "action": "resume"})
        return r.printer.get_reactor().NEVER
    at(r, 1.0, first)
    with pytest.raises(r.printer.command_error):
        start_from_file(r)
    r.obj._select_impl = original
    assert held(r) is None
    assert not ns.pr.is_paused and not ns.pr.pause_command_sent and not ns.vsd.must_pause_work
    assert ns.ps.state != "paused" and r.obj.native_suspension.ticket is None


def test_a_pause_during_the_tip_of_a_start_up_change_holds_and_resume_finishes_without_reshaping(rig, tmp_path):
    """UX-07 R5c: START_PRINT's T0 changes h0 from A2 to A1. A Pause during the tip lets the tip finish,
    nothing is pulled back, and the change ends in the RB-14 hold with the pause wording. The hold's
    Resume pulls A2 back without shaping its tip again and START_PRINT continues once."""
    from openace.model.loaded import Evidence, FilamentIdentity, HeadLoad
    from openace.model.topology import Destination
    from openace.protocol.v2 import FEED_MODE_ROLLBACK
    r = rig(extra='[openace_path ace0:0]\npath_clear_mm: 75\n[openace_path ace0:1]\npath_clear_mm: 75\n')
    r.setup_map()
    r.device.insert(1, material="PLA")
    assert r.wait(lambda: r.obj.units["ace0"].driver.snapshot().slots[1].present is True)
    r.run("OPENACE_SET_FILAMENT HEAD=h0 UNIT=ace0 SLOT=1 MATERIAL=PLA TEMP=210")
    ns = hold_printer(r, tmp_path)
    sensor = r.printer.lookup_object("filament_switch_sensor filament0")
    r.obj.store.loaded.set("h0", HeadLoad.loaded(Destination("h0", "ace0", 1),
                                                 FilamentIdentity("PLA", "", 210, 60), Evidence.TOOLHEAD_SENSOR))
    sensor.set(True)
    original = r.device._start_move

    def motion(fields):
        out = original(fields)
        if r.device.slots[1].state == "rollback":
            sensor.set(False)
        return out
    r.device._start_move = motion
    class MotionReport:                                    # the head's E where the tip left it (R3)
        def get_status(self, eventtime):
            return {"live_position": [0.0, 0.0, 0.0, -40.0]}
    r.printer.add_object("motion_report", MotionReport())
    adapter = r.obj.coordinator.printer
    real_segment, real_retract = adapter.run_tip_segment, adapter.retract
    seen = {"segments": 0, "retracts_before_hold": None}
    retracts = []

    def segment(head, moves, op_id):
        seen["segments"] += 1
        op = r.obj.progress.operation
        if "answer" not in seen and op and op["result"] is None:
            seen["answer"] = ns.webhooks.call("openace/abort", {"id": op["id"], "intent": "pause"})
        return real_segment(head, moves, op_id)

    def retract(head, mm, op_id):
        retracts.append(op_id)
        return real_retract(head, mm, op_id)
    adapter.run_tip_segment, adapter.retract = segment, retract
    moves_before = len(r.device.moves)

    def holding(e):
        h = held(r)
        if h is None or h.state != "holding":
            return e + 0.1
        seen["ps"] = ns.ps.state
        seen["retracts_before_hold"] = list(retracts)
        seen["rollbacks_before_hold"] = [m for m in r.device.moves[moves_before:]
                                         if m[0] == 1 and m[2] == FEED_MODE_ROLLBACK and m[1] > 5]
        seen["segments_before_hold"] = seen["segments"]
        seen["in_head"] = r.obj.coordinator.loaded.get("h0").destination
        ns.webhooks.call("openace/hold", {"id": h.op_id, "action": "resume"})
        return r.printer.get_reactor().NEVER
    at(r, 0.1, holding)
    start_from_file(r)
    assert seen["answer"]["aborting"] is True and seen["answer"]["deferred"] is True
    assert seen["ps"] == "paused"
    assert any("paused during a filament change at start-up" in m for m in ns.gcode.responses)
    assert seen["retracts_before_hold"] == [] and seen["rollbacks_before_hold"] == []
    assert seen["in_head"] == Destination("h0", "ace0", 1)
    assert seen["segments"] == seen["segments_before_hold"] == 2       # Resume did not shape it again
    assert held(r) is None and "start_macro_done" in ns.events and g28_count(ns) == 1
    assert r.obj.store.loaded.get("h0").destination == Destination("h0", "ace0", 0)
