"""Heater routing: a logical tool is resolved to a physical head ONCE, then a physical primitive runs.

The ZR-Ultra's vendor `[gcode_macro M104] rename_existing: M104.1` preserves the upstream handler under
M104.1; `tests/klipper/fake_klippy.FakeExtruder` reproduces `extruder.cmd_M104`/`cmd_M109` exactly (it is
the object `boot()` registers as `extruder`/`extruder1`), so these tests check the real semantics: S0
shutdown, heating, cooling, M109 waiting, and no double mapping. `StubExtruder`/`StubToolhead` below are a
separate, much thinner pair: a bare `get_name()` stub used only where `_active_head()`'s toolhead-identity
lookup needs an object to compare against, not the heater contract model.
"""
from tests.klipper.klipper_helpers import remembered
import pytest
from tests.klipper.fake_klippy import FakeCommandError
from tests.klipper.test_openace_load import CFG, boot
from tests.klipper.tool_helpers import define_tools, heads_of


class StubExtruder:
    def __init__(self, name):
        self._n = name

    def get_name(self):
        return self._n


class StubToolhead:
    def __init__(self, name):
        self.ext = StubExtruder(name)

    def get_extruder(self):
        return self.ext


def boot_with_heaters(tmp_path, policy="standard", cfg=CFG):
    cfg = cfg.replace("own_tool_commands: auto", "own_tool_commands: auto\nstock_temp_policy: %s" % policy)
    printer, obj = boot(tmp_path, cfg, objects=[("toolhead", StubToolhead("extruder"))])
    gcode = printer.lookup_object("gcode")
    # 2026-09-24: a tool IS the route; same tools the removed WIRE + MAP_DEFAULT pair made.
    define_tools(gcode, heads_of(obj), {"h0": [("ace0", 0), ("ace0", 1)]})
    return printer, obj, gcode, printer.lookup_object("heaters")


def test_heater_routing_uses_the_preserved_physical_handler(tmp_path):
    printer, obj, gcode, heaters = boot_with_heaters(tmp_path)
    st = obj.get_status(0.0)
    assert st["heater_routing"] == "routed" and "M99104" in st["heater_routing_reason"]
    vendor = printer.lookup_object("gcode_macro M104")
    gcode.run("M109 S210 T1")                      # T1 -> h0 (extruder index 0), waits
    assert heaters.calls[-1] == ("extruder", 210.0, False)
    assert heaters.waits[-1][0] == "extruder" and not heaters.waits[-1][2]
    gcode.run("M104 S250 T2")                      # T2 -> h1 direct (extruder1 -> index 1)
    assert heaters.calls[-1] == ("extruder1", 250.0, False)
    gcode.run("M104 S0 T2")                        # cooling / shutdown reaches the same physical heater
    assert heaters.calls[-1] == ("extruder1", 0.0, False)
    assert vendor.calls == []                      # the vendor macro is never re-entered: no second mapping
    with pytest.raises(FakeCommandError, match="T6 is unassigned"):
        gcode.run("M104 S200 T6")


def test_a_nonidentity_vendor_map_is_applied_exactly_once(tmp_path):
    """T1 is the second ACE slot on h0, not 'physical head 1'. The physical handler must get head 0."""
    printer, obj, gcode, heaters = boot_with_heaters(tmp_path)
    assert obj.get_status(0.0)["default_tool_map"]["1"] == {"head": "h0", "unit": "ace0", "slot": 1}
    gcode.run("M104 S215 T1")
    assert heaters.calls[-1] == ("extruder", 215.0, False)
    gcode.run("M109 S215 T0")
    assert heaters.calls[-1] == ("extruder", 215.0, False)
    assert heaters.waits[-1][0] == "extruder" and not heaters.waits[-1][2]


def test_m104_without_T_passes_through_to_the_previous_handler(tmp_path):
    printer, obj, gcode, heaters = boot_with_heaters(tmp_path)
    vendor = printer.lookup_object("gcode_macro M104")
    gcode.run("M104 S200")
    assert vendor.calls and vendor.calls[-1]["S"] == "200"
    assert heaters.calls == []                     # openACE routed nothing: the vendor kept its behaviour


def test_without_a_preserved_primitive_heater_commands_are_left_alone(tmp_path):
    """No vendor heater macro at all: there is nothing verified to route to, so openACE routes nothing."""
    cfg = CFG.replace("""[gcode_macro M104]
rename_existing: M99104
gcode:
    M99104 {{{{ rawparams }}}}
[gcode_macro M109]
rename_existing: M99109
gcode:
    M99109 {{{{ rawparams }}}}
""", "")
    printer, obj, gcode, heaters = boot_with_heaters(tmp_path, cfg=cfg)
    st = obj.get_status(0.0)
    reason = st["heater_routing_reason"]
    assert st["heater_routing"] == "unavailable" and "gcode_macro M104" in reason
    # The status must SAY what unavailable means, not leave it to be inferred.
    assert "vendor M104/M109 untouched" in reason
    assert "keeps the vendor's physical-head meaning" in reason
    assert "logical tool aliases are not temperature-routed" in reason
    # And it must be true: T1 is the second ACE slot on h0, but unrouted M104 keeps the vendor/physical
    # meaning of T, so T1 reaches extruder1 -- openACE's virtual alias is not applied.
    assert obj.get_status(0.0)["default_tool_map"]["1"] == {"head": "h0", "unit": "ace0", "slot": 1}
    gcode.run("M104 S200 T1")
    assert heaters.calls[-1] == ("extruder1", 200.0, False)    # straight to upstream, unrouted and unwrapped


def test_a_rename_target_that_is_not_registered_is_refused(tmp_path):
    """A vendor macro can name a rename target that never got registered; openACE must not call it blind."""
    from tests.klipper.loader import load_extra
    printer, obj, gcode, heaters = boot_with_heaters(tmp_path)
    adapter = load_extra("openace_adapter_zr_ultra").load_adapter()
    primitive, reason = adapter.heater_primitive(printer, gcode, {"gcode_macro m104": {"rename_existing": "M99904"},
                                                                  "gcode_macro m109": {"rename_existing": "M99909"}})
    assert primitive is None and "M99904" in reason and "no such command" in reason
    primitive, reason = adapter.heater_primitive(printer, gcode, {"gcode_macro m104": {"gcode": "x"},
                                                                  "gcode_macro m109": {"gcode": "x"}})
    assert primitive is None and "rename_existing" in reason


def test_defer_policy_holds_same_head_alias(tmp_path):
    printer, obj, gcode, heaters = boot_with_heaters(tmp_path, "defer_same_head")
    obj._current_tool = 0
    n = len(heaters.calls)
    gcode.run("M104 S230 T1")
    assert len(heaters.calls) == n and obj.get_status(0.0)["pending_temps"] == {"h0": 230.0}
    gcode.run("M104 S230 T0")
    assert len(heaters.calls) == n + 1


def test_a_rename_target_that_is_not_the_upstream_handler_is_refused(tmp_path):
    """A registered rename target is not proof on its own: another add-on can have taken over the chain.
    openACE verifies the handler IS upstream's extruder method before calling it."""
    printer, obj, gcode, heaters = boot_with_heaters(tmp_path)
    assert obj.get_status(0.0)["heater_routing"] == "routed"
    from tests.klipper.loader import load_extra
    adapter = load_extra("openace_adapter_zr_ultra").load_adapter()
    settings = printer.lookup_object("configfile").get_status(0.0)["settings"]
    # Somebody re-registers M99104 with their own handler, exactly as an add-on chain would.
    interloper = []
    gcode.register_command("M99104", None)
    gcode.register_command("M99104", lambda g: interloper.append(g.get_commandline()))
    primitive, reason = adapter.heater_primitive(printer, gcode, settings)
    assert primitive is None
    assert "M99104 is not the upstream extruder handler" in reason
    # The inspection must put the handler back exactly as it found it.
    gcode.run("M99104 S1 T0")
    assert len(interloper) == 1


def test_the_identity_check_restores_a_genuine_handler(tmp_path):
    printer, obj, gcode, heaters = boot_with_heaters(tmp_path)
    from tests.klipper.loader import load_extra
    adapter = load_extra("openace_adapter_zr_ultra").load_adapter()
    settings = printer.lookup_object("configfile").get_status(0.0)["settings"]
    for _ in range(3):
        primitive, reason = adapter.heater_primitive(printer, gcode, settings)
        assert primitive is not None and "verified M99104 / M99109" in reason
    n = len(heaters.calls)
    gcode.run("M99104 S123 T1")                          # still registered and still the real handler
    assert heaters.calls[n:] == [("extruder1", 123.0, False)]


def test_routed_heating_waits_for_readiness_through_the_physical_primitive(tmp_path):
    printer, obj, gcode, heaters = boot_with_heaters(tmp_path)
    gcode.run("M109 S215 T1")                            # logical T1 -> h0 -> extruder
    assert heaters.calls[-1] == ("extruder", 215.0, False)
    assert heaters.waits[-1][0] == "extruder" and not heaters.waits[-1][2]
    name, waited, still_busy = heaters.waits[-1]
    assert name == "extruder" and waited > 0 and still_busy is False
    gcode.run("M109 S60 T1")                             # cooling waits the same way
    assert heaters.waits[-1][1] > 0 and abs(heaters.heater("extruder").current - 60.0) <= 1.0
    before = printer.get_reactor().monotonic()
    gcode.run("M109 S0 T1")                              # S0 never waits
    assert printer.get_reactor().monotonic() == before and heaters.heater("extruder").target == 0.0


def test_a_shutdown_cancels_a_routed_wait(tmp_path):
    printer, obj, gcode, heaters = boot_with_heaters(tmp_path)
    heaters.ramp_c_per_s = 1.0
    ticks = []
    heaters.on_tick = lambda h: (ticks.append(1), printer.invoke_shutdown("test") if len(ticks) == 2 else None)
    gcode.run("M109 S280 T1")
    assert heaters.waits[-1][2] is True and printer.is_shutdown()


def test_a_T_addressed_heater_command_is_refused_while_the_job_is_unestablished(tmp_path):
    """A T-addressed M104/M109 would heat whichever head the map says, so it is a routed operation."""
    printer, obj, gcode, heaters = boot_with_heaters(tmp_path)
    ps = printer.lookup_object("print_stats")
    obj._install_lifecycle_hooks()
    ps.note_start()                                      # a resume openACE did not start
    printer.get_reactor().advance(3.0)
    assert obj.get_status(0.0)["job"]["state"] == "unestablished"
    n = len(heaters.calls)
    with pytest.raises(FakeCommandError, match="job mapping not established"):
        gcode.run("M104 S200 T1")
    with pytest.raises(FakeCommandError, match="job mapping not established"):
        gcode.run("M109 S200 T1")
    assert len(heaters.calls) == n
    gcode.run("M104 S200")                               # no T: untouched pass-through is unaffected
    assert printer.lookup_object("gcode_macro M104").calls
    gcode.run("OPENACE_JOB_MAP DEFAULT=1")
    gcode.run("M104 S200 T1")
    assert heaters.calls[-1] == ("extruder", 200.0, False)


def test_a_routed_heater_command_is_refused_in_the_polling_window(tmp_path):
    """Codex's case: note_start() followed immediately by a T-addressed M104, with no clock advance."""
    printer, obj, gcode, heaters = boot_with_heaters(tmp_path)
    obj._install_lifecycle_hooks()
    printer.lookup_object("print_stats").note_start()
    n = len(heaters.calls)
    with pytest.raises(FakeCommandError, match="job mapping not established"):
        gcode.run("M104 S210 T0")
    with pytest.raises(FakeCommandError, match="job mapping not established"):
        gcode.run("M109 S210 T1")
    assert len(heaters.calls) == n
    assert obj.get_status(0.0)["job"]["state"] == "unestablished"


# ------------------------------------------- round-6: resolve AFTER the guard, never before

def _finished_override_print(tmp_path):
    """Codex's sequence: an override that sends T0 to h1, then the print finishes with no poll tick.
    The job map is still in memory but no longer applies; the next command must use the default map."""
    printer, obj, gcode, heaters = boot_with_heaters(tmp_path)
    # This fixture starts a mapped job: declare and confirm its manual load.
    # No tool motion runs here; the registered macro supplies submission readiness.
    gcode.register_command("_CHANGE_TOOL", lambda command: None)
    gcode.run("OPENACE_SET_FILAMENT HEAD=h1 MATERIAL=PLA TEMP=210")
    printer.lookup_object("filament_switch_sensor filament1").set(True)     # the hand-loaded filament
    remembered(obj, 'h1')
    gcode.run('OPENACE_RECOVER HEAD=h1')
    ps = printer.lookup_object("print_stats")
    started = []
    for name, fn in (("SDCARD_PRINT_FILE", lambda g: (started.append(g.get("FILENAME")),
                                                      ps.set_current_file(g.get("FILENAME")), ps.note_start())),
                     ("M23", lambda g: None), ("M24", lambda g: None), ("CANCEL_PRINT", lambda g: None)):
        gcode.register_command(name, None)
        gcode.register_command(name, fn)
    obj._install_lifecycle_hooks()
    gcode.run('SDCARD_PRINT_FILE FILENAME="m.gcode" OPENACE_MAP="[[0,2]]"')
    from openace.model.topology import Destination
    assert obj._job_map.resolve(0) == Destination("h1")        # the override sends T0 to the direct head
    ps.note_complete()                                          # finished; no poll tick has run
    assert obj.job_active is True                               # nothing has reconciled yet
    return printer, obj, gcode, heaters


def test_m104_uses_the_current_map_not_a_finished_jobs_override(tmp_path):
    printer, obj, gcode, heaters = _finished_override_print(tmp_path)
    gcode.run("M104 S210 T0")
    assert heaters.calls[-1] == ("extruder", 210.0, False)      # T0's DEFAULT destination, not extruder1
    assert obj.job_active is False                              # the guard reconciled on the way through


def test_m109_uses_the_current_map_not_a_finished_jobs_override(tmp_path):
    printer, obj, gcode, heaters = _finished_override_print(tmp_path)
    gcode.run("M109 S210 T0")
    assert heaters.calls[-1] == ("extruder", 210.0, False)
    assert heaters.waits[-1][0] == "extruder" and not heaters.waits[-1][2]
    assert obj.job_active is False


def test_a_no_T_command_still_passes_through_untouched(tmp_path):
    printer, obj, gcode, heaters = _finished_override_print(tmp_path)
    vendor = printer.lookup_object("gcode_macro M104")
    n = len(heaters.calls)
    gcode.run("M104 S200")
    assert vendor.calls and vendor.calls[-1]["S"] == "200"
    assert len(heaters.calls) == n                              # openACE routed nothing


@pytest.mark.parametrize('standby', [0, 150])
def test_idle_select_sets_departed_and_loaded_physical_heads_to_standby(tmp_path, standby):
    """Operator policy (2026-09-20): outside a print nothing needs heat once the selection is done,
    so the departed head AND the freshly loaded head go to standby."""
    from types import SimpleNamespace
    printer, obj, gcode, heaters = boot_with_heaters(
        tmp_path, cfg=CFG.replace('[openace]', '[openace]\nstandby_temp: %s' % standby))
    obj.coordinator = object()
    obj._unit_blocked = lambda d: None
    def select(tool, d):
        printer.lookup_object('toolhead').ext = StubExtruder('extruder1')
        return SimpleNamespace(ok=True, reason='already loaded')
    obj.routing = SimpleNamespace(select=select, sync_job=lambda: None)
    gcode.run('OPENACE_SELECT TOOL=2')
    assert heaters.calls == [('extruder', float(standby), False), ('extruder1', float(standby), False)]
    assert printer.lookup_object('gcode_macro M104').calls == []
    assert obj._current_tool == 2


@pytest.mark.parametrize('case', ['printing', 'paused', 'same-head', 'unavailable',
                                  'shutdown', 'job-starts', 'job-ends'])
def test_standby_never_overwrites_print_or_unsafe_selection(tmp_path, case):
    from types import SimpleNamespace
    printer, obj, gcode, heaters = boot_with_heaters(tmp_path)
    obj.coordinator = object()
    obj._unit_blocked = lambda d: None
    ps = printer.lookup_object('print_stats')
    if case in ('printing', 'paused', 'job-ends'):
        ps.state = 'paused' if case == 'paused' else 'printing'
        obj.job_active = obj._job_established = True
        obj.job['file'] = ''
    if case == 'unavailable':
        obj.heater_primitive = None
    def select(tool, d):
        if case == 'job-starts':
            ps.note_start()
        if case == 'job-ends':
            ps.state = 'standby'
        if case == 'shutdown':
            printer.is_shutdown = lambda: True
        return SimpleNamespace(ok=True, stage='select', reason='test result')
    obj.routing = SimpleNamespace(select=select, sync_job=lambda: None)
    command = 'OPENACE_SELECT TOOL=%d' % (1 if case == 'same-head' else 2)
    gcode.run(command)
    if case == 'same-head':
        # Idle, same head: the loaded head still goes to standby (nothing is printing).
        assert heaters.calls == [('extruder', 0.0, False)]
    else:
        assert heaters.calls == []


def test_failed_idle_select_sets_destination_head_to_standby_without_hiding_failure(tmp_path):
    from types import SimpleNamespace
    printer, obj, gcode, heaters = boot_with_heaters(
        tmp_path, cfg=CFG.replace('[openace]', '[openace]\nstandby_temp: 0'))
    obj.coordinator = object()
    obj._unit_blocked = lambda d: None
    obj.routing = SimpleNamespace(
        select=lambda tool, d: SimpleNamespace(ok=False, stage='feed', reason='clearance failed'),
        sync_job=lambda: None)
    with pytest.raises(FakeCommandError, match='clearance failed'):
        gcode.run('OPENACE_SELECT TOOL=2')
    assert heaters.calls == [('extruder1', 0.0, False)]


def test_failed_select_during_print_leaves_temperature_to_slicer(tmp_path):
    from types import SimpleNamespace
    printer, obj, gcode, heaters = boot_with_heaters(tmp_path)
    obj.coordinator = object()
    obj._unit_blocked = lambda d: None
    obj.job_active = obj._job_established = True
    obj.job['file'] = ''
    printer.lookup_object('print_stats').state = 'printing'
    obj.routing = SimpleNamespace(
        select=lambda tool, d: SimpleNamespace(ok=False, stage='feed', reason='clearance failed'),
        sync_job=lambda: None)
    # Operator (2026-09-20): inside a print a failed swap PAUSES the print (no error, no cancel) so
    # the operator can fix it and RESUME (which redoes the swap first). Temperatures untouched.
    gcode.register_command('PAUSE', lambda g: printer.lookup_object('print_stats').note_pause())
    gcode.run('OPENACE_SELECT TOOL=2')
    assert heaters.calls == []
    assert any('Print paused' in line and 'clearance failed' in line for line in gcode.responses), gcode.responses


def test_standby_failure_reports_selection_succeeded(tmp_path):
    from types import SimpleNamespace
    printer, obj, gcode, heaters = boot_with_heaters(tmp_path)
    obj.coordinator = object()
    obj._unit_blocked = lambda d: None
    obj.routing = SimpleNamespace(select=lambda t, d: SimpleNamespace(ok=True, reason='ok'),
                                  sync_job=lambda: None)
    def fail(*args):
        raise ValueError('heater refuses')
    obj.heater_primitive.heat_physical = fail
    with pytest.raises(FakeCommandError, match='selection succeeded, but standby for Head 1 failed'):
        gcode.run('OPENACE_SELECT TOOL=2')
    assert obj._current_tool == 2


def test_a_plain_heat_with_no_tool_still_consumes_a_latched_fault(tmp_path):
    """Codex, 2026-09-24: `M109 S220` with no T= returned to the vendor before either checkpoint, so a
    fault latched by an asynchronous event could survive it. A plain heat YIELDS exactly like a routed
    one. Routing stays conditional on T=; consuming a latched fault does not."""
    from openace.interfaces.faults import OpenACEFault, UNIT_COMMUNICATION, RETRY_AFTER_FIX
    printer, obj, gcode, heaters = boot_with_heaters(tmp_path)
    obj._install_lifecycle_hooks()
    obj._latch_fault(OpenACEFault(UNIT_COMMUNICATION, "the ACE stopped responding",
                                  retry=RETRY_AFTER_FIX, unit="ace0"))
    assert obj._pending_fault is not None
    vsd = printer.lookup_object("virtual_sdcard")
    before = len(heaters.calls)
    try:
        vsd.run_sd_line(gcode, "M109 S220")           # no T=: the vendor's own, but still a yield
    except FakeCommandError:
        pass                                          # this rig has no PAUSE, so the refusal raises
    assert len(heaters.calls) == before, "the heat ran despite a fault latched before it"
    # The refusal could not pause here, so it raised and PUT THE LATCH BACK rather than losing it.
    assert obj._pending_fault is not None
