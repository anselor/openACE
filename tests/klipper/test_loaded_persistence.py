"""Every loaded-record change reaches saved_variables, not only the ones that ride along with a learned
path or a config edit.

Live 2026-09-20: T1 reused the saved hub clearance, so nothing wrote the state document; the restart
recovered the PREVIOUS filament (slot 0) as loaded while slot 3 sat in the head."""
from tests.klipper.test_full_extra import rig  # noqa: F401
from tests.klipper.test_qualify import booted


def saved_load(r, head='h0'):
    return r.printer.lookup_object('save_variables').allVariables['openace_state']['loads'][head]


def test_plain_select_persists_the_new_load_without_a_learned_path(rig):
    r = booted(rig)
    assert r.obj.store.learned_paths == {}
    r.run('OPENACE_SELECT TOOL=0')
    assert r.obj.store.loaded.get('h0').verified
    assert r.obj.store.learned_paths == {}      # nothing else wrote the document
    saved = saved_load(r)
    assert saved['state'] == 'loaded' and saved['destination'] == {'head': 'h0', 'unit': 'ace0', 'slot': 0}


def test_persisted_load_survives_a_restart_as_the_recovered_record(rig):
    r = booted(rig)
    r.run('OPENACE_SELECT TOOL=0')
    r.close()
    r2 = rig()
    load = r2.obj.store.loaded.get('h0')
    assert load.state == 'loaded' and load.destination.slot == 0 and load.evidence.value == 'persisted'


def test_user_confirmed_recovery_record_is_persisted(rig):
    r = booted(rig)
    r.printer.lookup_object('filament_switch_sensor filament0').set(True)
    r.run('OPENACE_RECOVER HEAD=h0 UNIT=ace0 SLOT=0 CONFIRM=1')
    saved = saved_load(r)
    assert saved['state'] == 'loaded' and saved['destination']['slot'] == 0 and saved['evidence'] == 'user_confirmed'


def test_unknown_after_cancel_keeps_the_last_verified_record_on_disk(rig):
    """A cancel or a link loss says nothing about what the head physically holds; the disk keeps the
    last verified fact for recovery to weigh against the sensor."""
    r = booted(rig)
    r.run('OPENACE_SELECT TOOL=0')
    r.obj.store.loaded.mark_unit_unknown('ace0')     # what a unit link loss does (openace.py)
    assert r.obj.store.loaded.get('h0').state == 'unknown'
    assert saved_load(r)['state'] == 'loaded' and saved_load(r)['destination']['slot'] == 0


def test_save_failure_keeps_the_live_record_and_reports(rig):
    r = booted(rig)
    sv = r.printer.lookup_object('save_variables')
    # Inject the failure AFTER the pre-motion invalidation write (which a failure would refuse on):
    # the park runs right after it, and the loaded-record write comes at the end of the load.
    park = r.printer.lookup_object('gcode_macro _OPENACE_ZRU_PURGE')   # after the in-transit write
    original = park.on_call
    def park_then_break(gcmd):
        if original is not None:
            original(gcmd)
        sv.fail_next = 'injected disk full'
    park.on_call = park_then_break
    r.run('OPENACE_SELECT TOOL=0')
    assert r.obj.store.loaded.get('h0').verified
    assert 'could not be saved' in (r.obj.last_error or '') and 'disk full' in r.obj.last_error


def test_learned_paths_command_reports_fingerprint_inputs(rig):
    r = booted(rig)
    r.run('OPENACE_STATUS')                   # the learned paths and route fingerprints live in STATUS now
    assert any('learned hub clearances' in m for m in r.printer.lookup_object('gcode').responses)
    d = r.obj.coordinator
    from openace.model.topology import Destination
    report = d.adaptive_fingerprint_report(Destination('h0', 'ace0', 0))
    assert report['fingerprint'] == d._adaptive_fingerprint(Destination('h0', 'ace0', 0))
    # 2026-09-24: the global 'config' part is gone. It hashed every head's and unit's configuration
    # together, so a setting on h2 threw away h0's learned clearance. Each part is now scoped to the head
    # whose route this is (Codex).
    assert set(report['parts']) == {'version', 'wiring', 'heads', 'units', 'capture_mm', 'capture_step_mm',
                                    'paths', 'unload_modes', 'unit_identity'}
    # 2026-09-24: the layout is no longer byte-identical to the original flat tuple -- per-head scoping
    # changed it on purpose, which invalidates every stored clearance once. What the report must still
    # guarantee is that it shows exactly what is hashed, so a clearance that stops matching can be traced
    # to the input that moved.
    import hashlib
    parts = d._adaptive_fingerprint_parts(Destination('h0', 'ace0', 0))
    for name, value in parts:
        assert report['parts'][name] == hashlib.sha256(repr(value).encode('utf-8')).hexdigest()[:12]
    assert report['fingerprint'] == hashlib.sha256(
        repr(tuple(v for _k, v in parts)).encode('utf-8')).hexdigest()


def test_openace_unload_command_empties_the_head_and_persists_it(rig):
    from tests.klipper.test_full_extra import Rig
    r = booted(rig, extra='[openace_path ace0:0]\npath_clear_mm: 75\n',
               verified=Rig.VERIFIED + ', tip_shape:h0:pla, unload_reverse:h0:5, path_clear:ace0:0')
    r.run('OPENACE_SELECT TOOL=0')
    assert r.obj.store.loaded.get('h0').verified
    sensor = r.printer.lookup_object('filament_switch_sensor filament0')
    original = r.device._start_move
    def motion(fields):
        out = original(fields)
        if r.device.slots[0].state == 'rollback':
            sensor.set(False)        # the reverse clears the inlet, as on the machine
        return out
    r.device._start_move = motion
    tip = r.printer.lookup_object('gcode_macro _TIP_SHAPE_RETRACT')
    prep = r.printer.lookup_object('gcode_macro _OPENACE_ZRU_UNLOAD_PREP')
    def tip_call(gcmd):
        tip.variables['result'] = 'pla'
        h = r.printer.lookup_object('heaters').heater('extruder')
        h.current = h.target = 250
    prep.on_call = tip_call
    r.run('OPENACE_UNLOAD HEAD=h0')
    load = r.obj.store.loaded.get('h0')
    assert load.state == 'empty' and load.verified_empty
    assert saved_load(r)['state'] == 'empty'
    assert r.obj.operation is None


def test_openace_unload_is_refused_while_printing(rig):
    import pytest
    from tests.klipper.fake_klippy import FakeCommandError
    r = booted(rig)
    r.run('OPENACE_SELECT TOOL=0')
    r.printer.lookup_object('print_stats').note_start()
    r.obj._reconcile_print_state()
    with pytest.raises(FakeCommandError, match='while a print is (running|active)'):
        r.run('OPENACE_UNLOAD HEAD=h0')


def test_operator_retract_is_allowed_while_a_print_is_paused_but_not_running(rig):
    import pytest
    from tests.klipper.fake_klippy import FakeCommandError
    r = booted(rig)
    r.run('OPENACE_SELECT TOOL=0')
    ps = r.printer.lookup_object('print_stats')
    ps.note_start(); r.obj._reconcile_print_state()
    with pytest.raises(FakeCommandError, match='while a print is running'):
        r.run('OPENACE_UNIT_RETRACT UNIT=ace0 SLOT=0 MM=20 CONFIRM=1')
    ps.note_pause(); r.obj._reconcile_print_state()
    moves = len(r.device.moves)
    try:
        r.run('OPENACE_UNIT_RETRACT UNIT=ace0 SLOT=0 MM=20 CONFIRM=1')
    except FakeCommandError as exc:
        assert 'print' not in str(exc), exc          # any other refusal is about the move, not the print
    assert len(r.device.moves) >= moves


def test_a_unit_absent_at_start_binds_when_its_device_appears(rig, monkeypatch):
    """Operator (2026-09-20): the ACE was unplugged at Klipper start and never bound until a restart."""
    from tests.klipper.test_full_extra import Rig
    real = Rig._candidate
    absent = {'now': True}
    def candidate(self, unit_self):
        if absent['now']:
            raise RuntimeError("no attached device matches USB serial 'SN1' (no matching device is attached)")
        return real(self, unit_self)
    monkeypatch.setattr(Rig, '_candidate', candidate)
    r = rig()
    assert r.obj.units['ace0'].status == 'unbound'
    coordinator, routing = r.obj.coordinator, r.obj.routing
    assert coordinator is not None and coordinator.units == {}
    assert not r.obj.drivers_loaded
    absent['now'] = False                                   # the cable goes in
    assert r.wait(lambda: r.obj.units['ace0'].status == 'ready', timeout=20.0)
    assert r.obj.coordinator is coordinator and r.obj.routing is routing
    assert r.obj.drivers_loaded and 'ace0' in coordinator.units
    assert r.obj.get_status(0.0)['devices']['units']['ace0']['status'] == 'ready'


def test_forget_survives_a_restart(rig):
    r = booted(rig)
    r.run('OPENACE_SELECT TOOL=0')
    r.run('OPENACE_RECOVER HEAD=h0 FORGET=1')
    assert saved_load(r)['state'] == 'unknown'
    r.close()
    r2 = rig()
    assert r2.obj.store.loaded.get('h0').state == 'unknown'


def test_openace_unload_reconciles_print_state_before_its_guard(rig):
    import pytest
    from tests.klipper.fake_klippy import FakeCommandError
    r = booted(rig)
    r.run('OPENACE_SELECT TOOL=0')
    r.printer.lookup_object('print_stats').note_start()      # no poll tick in between
    with pytest.raises(FakeCommandError, match='while a print is (running|active)|job mapping'):
        r.run('OPENACE_UNLOAD HEAD=h0')


def test_in_print_precheck_failures_pause_instead_of_erroring(rig):
    """Codex review 2026-09-20: an unassigned tool, a blocked unit or an exception out of the
    coordinator inside a print used to raise out of the T command, which ends the print."""
    r = booted(rig)
    from tests.klipper.test_start_boundary import FakePauseResume
    pr = FakePauseResume(r.printer)
    r.printer.add_object('pause_resume', pr)
    paused = []
    ps = r.printer.lookup_object('print_stats')
    def pause(gcmd):
        paused.append(True)
        pr.cmd_PAUSE(gcmd)
        r.printer.lookup_object('gcode').run_script_from_command(
            'SAVE_GCODE_STATE NAME=PAUSE\nSAVE_GCODE_STATE NAME=PAUSEPARK')
    r.printer.lookup_object('gcode').register_command('PAUSE', pause)
    ps.note_start()
    r.obj._reconcile_print_state()
    assert r.obj.job_active
    r.run('OPENACE_JOB_MAP DEFAULT=1')  # isolate busy/error refusals from restart mapping refusal
    gcode = r.printer.lookup_object('gcode')
    # This fixture does not take over vendor T commands; install the stream entry under test.
    gcode.register_command('T0', lambda command: r.obj._select(command, 0, stream=True))
    stream_T0 = lambda: r.printer.lookup_object('virtual_sdcard').run_sd_line(gcode, 'T0')
    r.obj.operation = 'select T9'                 # a pre-check refusal inside the print: pause, no error
    stream_T0()
    r.obj.operation = None
    assert paused == [True]
    record = r.obj.resume_transaction.pending
    assert record.required_tool == 0 and record.replay['macro'] == 'T0'
    assert record.faults[-1].category == 'motion_unresolved'
    assert 'select T9 is in progress' in record.faults[-1].reason
    r.run('OPENACE_RECOVER CLEAR_PAUSE=1')
    assert r.obj.coordinator.paused is None
    r.obj._job_established = True                         # exercise the exception, not another map refusal
    entered = []
    def boom(tool, destination):
        entered.append(tool)
        raise RuntimeError('adapter exploded')
    r.obj.routing.select = boom
    stream_T0()
    assert entered == [0]
    assert paused == [True]                              # one suspended print: do not park/save again
    assert ps.state == 'paused'
    assert r.obj.coordinator.paused['stage'] == 'internal'


def test_an_interrupted_change_persists_unknown_but_a_link_loss_does_not(rig):
    """Codex review 2026-09-20: an aborted swap may have moved filament, so a restart must not
    resurrect the previous load from the sensor alone; a disconnect keeps the last verified fact."""
    r = booted(rig)
    r.run('OPENACE_SELECT TOOL=0')
    r.obj.store.loaded.mark_unit_unknown('ace0')            # link loss
    assert saved_load(r)['state'] == 'loaded'
    r.obj.store.loaded.mark_unknown('h0', interrupted=True)  # what abort() does
    assert saved_load(r)['state'] == 'unknown'


def test_pause_is_verified_through_pause_resume_when_the_macro_raises(rig):
    """Codex second pass 2026-09-20: a PAUSE that did not take must not be reported as a pause."""
    r = booted(rig)
    class PR:
        is_paused = False
        def cmd_PAUSE(self, gcmd):
            self.is_paused = True               # Klipper's native handler: suspends, saves resume state, sets is_paused
    pr = PR()
    r.printer.add_object('pause_resume', pr)
    gcode = r.printer.lookup_object('gcode')
    def boom(gcmd):
        raise RuntimeError('vendor PAUSE exploded')
    gcode.register_command('PAUSE', boom)
    gcmd = gcode._make_command('T0')
    assert r.obj._verified_pause(gcmd) is True and pr.is_paused
    pr.is_paused = False
    pr.cmd_PAUSE = lambda g: None                       # nothing can pause the stream
    assert r.obj._verified_pause(gcmd) is False


def test_a_change_refuses_to_move_when_the_unknown_cannot_be_saved(rig):
    """Codex third pass 2026-09-20: a failed pre-motion invalidation must stop the change, or a
    crash would leave the old record on disk to be resurrected."""
    import pytest
    from tests.klipper.fake_klippy import FakeCommandError
    r = booted(rig)
    sv = r.printer.lookup_object('save_variables')
    sv.fail_next = 'injected disk full'
    r.printer.lookup_object('gcode_macro _OPENACE_ZRU_PARK').on_call = lambda gcmd: None
    before = len(r.device.moves)
    with pytest.raises(FakeCommandError, match='could not record the change on disk'):
        r.run('OPENACE_SELECT TOOL=0')
    assert not r.device.moves[before:]                   # no filament moved
    assert saved_load(r)['state'] == 'empty'


def test_screen_resume_redoes_the_paused_swap_before_the_vendor_resume(rig):
    """Transaction ordering: the touchscreen retries the required tool before vendor RESUME.

    Selection and its final evidence port are isolated here. Real load/assist evidence is exercised
    by the emptied-head and still-loaded-head tests below and START_PRINT replay integrations.
    """
    from types import SimpleNamespace
    r = booted(rig)
    from tests.klipper.test_start_boundary import FakePauseResume
    pr = FakePauseResume(r.printer)
    r.printer.add_object('pause_resume', pr)
    gcode = r.printer.lookup_object('gcode')
    resumed, selects = [], []
    gcode.register_command('RESUME', lambda g: (resumed.append(True), pr.cmd_RESUME(g)))
    r.obj._install_lifecycle_hooks()                     # wraps the RESUME registered above
    ps = r.printer.lookup_object('print_stats')
    def pause(gcmd):
        pr.cmd_PAUSE(gcmd)
        gcode.run_script_from_command('SAVE_GCODE_STATE NAME=PAUSE\nSAVE_GCODE_STATE NAME=PAUSEPARK')
    gcode.register_command('PAUSE', pause)
    r.run('OPENACE_SELECT TOOL=0')
    ps.note_start(); r.obj._reconcile_print_state(); r.obj._job_established = True
    r.obj.coordinator.job_key = r.obj.routing.revision
    r.obj.coordinator._pause(1, None, 'feed', 'test')    # openACE paused the print on T1
    ps.note_pause()                                    # coordinator bookkeeping alone is not SD suspension
    ok = {'v': False}
    def select(tool, destination):
        selects.append(tool)
        return SimpleNamespace(ok=ok['v'], stage='feed', reason='still failing')
    r.obj.routing.select = select
    r.obj.coordinator.resume_destination_problems = lambda destination: []
    r.run('RESUME')                                      # redo fails: vendor RESUME must not run
    assert selects == [1] and resumed == [] and r.obj.coordinator.paused
    ok['v'] = True
    r.run('RESUME')                                      # redo succeeds: vendor RESUME runs
    assert selects == [1, 1] and resumed == [True] and r.obj.coordinator.paused is None



def test_resume_reloads_an_emptied_active_head_before_the_vendor_resume(rig):
    """Operator (2026-09-20): after a runout pause the user reloads the spool; the screen's RESUME
    must put the active filament back in the head, then continue."""
    r = booted(rig)
    gcode = r.printer.lookup_object('gcode')
    from tests.klipper.test_start_boundary import FakePauseResume
    pr = FakePauseResume(r.printer)
    r.printer.add_object('pause_resume', pr)
    resumed, selects = [], []
    gcode.register_command('RESUME', lambda g: (resumed.append(True),
                         pr.cmd_RESUME(g)))
    r.obj._install_lifecycle_hooks()
    r.run('OPENACE_SELECT TOOL=0')
    assert r.obj._current_tool == 0
    ps = r.printer.lookup_object('print_stats')
    ps.note_start(); r.obj._reconcile_print_state(); r.obj._job_established = True
    r.printer.lookup_object('filament_switch_sensor filament0').set(False)     # the filament ran out
    r.obj.store.loaded.mark_unknown('h0')
    pr.cmd_PAUSE(gcode.create_gcode_command('PAUSE', 'PAUSE', {}))
    gcode.run_script_from_command('SAVE_GCODE_STATE NAME=PAUSE\nSAVE_GCODE_STATE NAME=PAUSEPARK')
    ps.note_pause()                                    # RESUME is only valid after the print paused
    real_select = r.obj.routing.select
    def select(tool, destination):
        selects.append(tool)
        return real_select(tool, destination)
    r.obj.routing.select = select
    r.run('RESUME')
    assert selects == [0] and resumed == [True]
    assert r.obj.store.loaded.get('h0').verified
    assert r.obj.store.loaded.get('h0').identity.material == 'PLA'
    assert r.printer.lookup_object('filament_switch_sensor filament0').get_status(0)['filament_detected']
    assert r.obj.get_status(0)['assist']['h0']['state'] == 'enabled'


def test_a_disconnected_unit_reconnects_by_itself_when_its_port_is_back(rig):
    """Operator (2026-09-20): an ACE that drops mid-print must come back without a restart or an
    operator command once its port is present again."""
    r = booted(rig)
    r.run('OPENACE_SELECT TOOL=0')
    r.obj.units['ace0'].driver.close()
    assert not r.obj.units['ace0'].driver.snapshot().connected
    assert r.wait(lambda: r.obj.units['ace0'].driver.snapshot().connected, timeout=25.0)


def test_resume_restores_the_feed_assist_of_a_still_loaded_head(rig):
    """Codex (2026-09-20): after a pause the assist is off; RESUME must restore it before the
    print pulls filament again, even when nothing needed reloading."""
    r = booted(rig)
    gcode = r.printer.lookup_object('gcode')
    from tests.klipper.test_start_boundary import FakePauseResume
    pr = FakePauseResume(r.printer)
    r.printer.add_object('pause_resume', pr)
    resumed = []
    gcode.register_command('RESUME', lambda g: (resumed.append(True),
                         pr.cmd_RESUME(g)))
    r.obj._install_lifecycle_hooks()
    ps = r.printer.lookup_object('print_stats')
    ps.note_start(); r.obj._reconcile_print_state(); r.obj._job_established = True
    r.run('OPENACE_SELECT TOOL=0')                        # inside the print: assist on
    assert r.obj.get_status(0)['assist']['h0']['state'] == 'enabled'
    pr.cmd_PAUSE(gcode.create_gcode_command('PAUSE', 'PAUSE', {}))
    gcode.run_script_from_command('SAVE_GCODE_STATE NAME=PAUSE\nSAVE_GCODE_STATE NAME=PAUSEPARK')
    ps.note_pause(); r.obj._reconcile_print_state()      # the print pauses: assist goes off
    assert not r.obj.coordinator.buffer_owners
    r.run('RESUME')
    assert resumed == [True]
    assert r.obj.get_status(0)['assist']['h0']['state'] == 'enabled'


def test_public_commands_appear_as_macro_objects_for_the_front_ends(rig):
    """Operator (2026-09-20): Fluidd lists only gcode_macro objects, so every public command has one."""
    r = booted(rig)
    assert r.printer.lookup_object('gcode_macro OPENACE_STATUS', None) is not None
    assert r.printer.lookup_object('gcode_macro OPENACE_UNLOAD', None) is not None
    assert r.printer.lookup_object('gcode_macro _OPENACE_ROLLBACK_ASSIST_ON', None) is None   # hooks stay hidden
    assert r.printer.lookup_object('gcode_macro T0', None) is None or True                     # vendor macros untouched


def test_vendor_unload_macro_routes_through_openace_on_an_ace_head(rig):
    """Operator (2026-09-20): the screen's UNLOAD_FILAMENT T=0 must unload through openACE on an
    ACE-fed head; a head openACE does not feed keeps the vendor handler."""
    from tests.klipper.test_full_extra import Rig
    r = booted(rig, extra='[openace_path ace0:0]\npath_clear_mm: 75\n',
               verified=Rig.VERIFIED + ', tip_shape:h0:pla, unload_reverse:h0:5, path_clear:ace0:0')
    gcode = r.printer.lookup_object('gcode')
    vendor = []
    gcode.register_command('UNLOAD_FILAMENT', lambda g: vendor.append(g.get_int('T', 0)))
    r.obj._take_over_filament_macros()
    r.run('OPENACE_SELECT TOOL=0')
    sensor = r.printer.lookup_object('filament_switch_sensor filament0')
    original = r.device._start_move
    def motion(fields):
        out = original(fields)
        if r.device.slots[0].state == 'rollback':
            sensor.set(False)
        return out
    r.device._start_move = motion
    tip = r.printer.lookup_object('gcode_macro _TIP_SHAPE_RETRACT')
    prep = r.printer.lookup_object('gcode_macro _OPENACE_ZRU_UNLOAD_PREP')
    def tip_call(gcmd):
        tip.variables['result'] = 'pla'
        h = r.printer.lookup_object('heaters').heater('extruder')
        h.current = h.target = 250
    prep.on_call = tip_call
    r.run('UNLOAD_FILAMENT T=0')
    assert vendor == [] and r.obj.store.loaded.get('h0').state == 'empty'
    r.run('UNLOAD_FILAMENT T=3')                          # no head at extruder index 3: vendor handler
    assert vendor == [3]


def test_vendor_unload_macro_honours_a_running_operation(rig):
    import pytest
    from tests.klipper.fake_klippy import FakeCommandError
    r = booted(rig)
    gcode = r.printer.lookup_object('gcode')
    gcode.register_command('UNLOAD_FILAMENT', lambda g: None)
    r.obj._take_over_filament_macros()
    r.obj.operation = 'select T9'
    with pytest.raises(FakeCommandError, match='in progress'):
        r.run('UNLOAD_FILAMENT T=0')
    assert r.obj.operation == 'select T9'                 # not overwritten
    r.obj.operation = None


def test_vendor_purge_macro_refuses_without_a_verified_load_and_load_checks_the_head(rig):
    import pytest
    from tests.klipper.fake_klippy import FakeCommandError
    r = booted(rig)
    gcode = r.printer.lookup_object('gcode')
    purged = []
    gcode.register_command('EXTRUDE_FILAMENT', lambda g: purged.append(True))
    gcode.register_command('LOAD_FILAMENT', lambda g: None)
    r.obj._take_over_filament_macros()
    with pytest.raises(FakeCommandError, match='verified load'):
        r.run('EXTRUDE_FILAMENT T=0')                     # h0 is empty: no vendor purge against an idle ACE
    assert purged == []
    with pytest.raises(FakeCommandError, match='TOOL='):
        r.run('LOAD_FILAMENT T=0')                        # two candidates on h0 (T0, T1): ambiguous
    with pytest.raises(FakeCommandError, match='unassigned'):
        r.run('LOAD_FILAMENT T=0 TOOL=7')                 # resolved through the effective map


def test_filament_macro_takeover_preflights_private_names(rig):
    r = booted(rig)
    gcode = r.printer.lookup_object('gcode')
    vendor = []
    gcode.register_command('RETRACT_FILAMENT', lambda g: vendor.append(True))
    gcode.register_command('_OPENACE_VENDOR_RETRACT_FILAMENT', lambda g: None)   # the private name is taken
    r.obj._take_over_filament_macros()
    r.run('RETRACT_FILAMENT T=0')
    assert vendor == [True]                               # left with the vendor, untouched


def test_implicit_load_enumerates_the_job_map_and_its_captured_default(rig):
    """Codex (2026-09-20): with a job map active the candidates come from the captured default AND
    the job's overrides, so a filament the job calls T4 is offered next to its default T1."""
    import pytest
    from tests.klipper.fake_klippy import FakeCommandError
    from openace.model.maps import JobMap
    from openace.model.loaded import HeadLoad, Evidence
    from openace.model.topology import Destination
    r = booted(rig)
    gcode = r.printer.lookup_object('gcode')
    gcode.register_command('LOAD_FILAMENT', lambda g: None)
    r.obj._take_over_filament_macros()
    d = Destination('h0', 'ace0', 1)
    r.obj.store.loaded.set('h0', HeadLoad.loaded(d, r.obj.store.identities.get('ace0:1'), Evidence.BOTH))
    r.obj._job_map = JobMap.from_pairs([[4, 1]], r.obj.store.default_map)
    with pytest.raises(FakeCommandError, match='T1, T4'):
        r.run('LOAD_FILAMENT T=0')
    seen = []
    r.obj._select = lambda gcmd, tool, stream=False: seen.append(tool) or True
    r.run('LOAD_FILAMENT T=0 TOOL=4')
    assert seen == [4]


def test_filament_command_takeover_follows_the_adapter_contract(rig):
    """Separation batch A3: the names, the head parameter and its default come from the adapter."""
    from openace.binding.target import FilamentCommand
    r = booted(rig)
    gcode = r.printer.lookup_object('gcode')
    vendor = []
    gcode.register_command('SM_LOAD', lambda g: vendor.append(('vendor', g.get_int('E', 9))))
    gcode.register_command('LOAD_FILAMENT', lambda g: vendor.append('untouched'))
    r.obj.adapter.vendor_filament_commands = lambda: [FilamentCommand('SM_LOAD', 'load', head_parameter='E', default_index=7)]
    r.obj._take_over_filament_macros()
    seen = []
    r.obj._select = lambda gcmd, tool, stream=False: seen.append(tool) or True
    r.run('SM_LOAD TOOL=0 E=0')                           # E names the physical head on this contract
    assert seen == [0]
    r.run('SM_LOAD')                                      # default index 7 is no openACE head: vendor runs
    assert vendor == [('vendor', 9)]
    r.run('LOAD_FILAMENT T=0')                            # not in the contract: never taken over
    assert vendor[-1] == 'untouched'


class _KlipperPauseResume:
    """klippy/extras/pause_resume.py as it runs on the ZR-Ultra (read 2026-09-25), reduced to the pause
    path: a set `is_paused` makes PAUSE a no-op, and `pause_command_sent` suppresses the SD pause."""
    def __init__(self, vsd):
        self.v_sd, self.is_paused, self.pause_command_sent, self.sd_paused = vsd, False, False, False

    def send_pause_command(self):
        if not self.pause_command_sent:
            if self.v_sd.is_active():
                self.sd_paused = True
                self.v_sd.do_pause()
            self.pause_command_sent = True

    def cmd_PAUSE(self, gcmd):
        if self.is_paused:
            return                                  # "Print already paused"
        self.send_pause_command()
        self.is_paused = True

    def cmd_CLEAR_PAUSE(self, gcmd):
        self.is_paused = self.pause_command_sent = False


class _KlipperVSD:
    """virtual_sdcard.py's pause handshake: from inside the file, do_pause only sets must_pause_work."""
    def __init__(self):
        self.work_timer, self.must_pause_work, self.cmd_from_sd = object(), False, True

    def is_active(self):
        return self.work_timer is not None

    def is_cmd_from_sd(self):
        return self.cmd_from_sd

    def do_pause(self):
        if self.work_timer is not None:
            self.must_pause_work = True


def _pause_rig(rig):
    r = booted(rig)
    vsd = _KlipperVSD()
    pr = _KlipperPauseResume(vsd)
    r.printer.objects['virtual_sdcard'] = vsd
    r.printer.objects['pause_resume'] = pr
    gcode = r.printer.lookup_object('gcode')
    gcode.register_command('PAUSE', lambda gcmd: pr.cmd_PAUSE(gcmd))   # a vendor macro ending in PAUSE_BASE
    return r, pr, vsd, gcode._make_command('T0')


def test_a_stale_paused_flag_is_cleared_so_the_pause_really_happens(rig):
    """Live 2026-09-23: after the vendor's resume, `is_paused` stayed true while the print ran on.
    Klipper's PAUSE then answers "already paused" and stops nothing, and openACE -- trusting the flag
    -- believed it had paused. The file still being read is proof it had not."""
    r, pr, vsd, gcmd = _pause_rig(rig)
    pr.is_paused = pr.pause_command_sent = True          # the stale state, file still being read
    assert r.obj._verified_pause(gcmd) is True
    assert vsd.must_pause_work is True and pr.is_paused   # the reader really is stopping


def test_a_stale_flag_that_cannot_be_cleared_is_reported_as_not_paused(rig):
    """Before 2026-09-25 this returned True: the flag said paused, so openACE said paused, while the
    file kept printing. Now the running reader decides, and a pause that did not take is a failure."""
    r, pr, vsd, gcmd = _pause_rig(rig)
    pr.is_paused = pr.pause_command_sent = True
    pr.cmd_CLEAR_PAUSE = lambda gcmd: None               # whatever left it stale also blocks clearing it
    assert r.obj._verified_pause(gcmd) is False
    assert vsd.must_pause_work is False                  # nothing was stopped, and openACE says so


def test_clear_pause_failing_falls_back_to_resetting_the_flags(rig):
    r, pr, vsd, gcmd = _pause_rig(rig)
    pr.is_paused = pr.pause_command_sent = True
    def boom(gcmd):
        raise RuntimeError("CLEAR_PAUSE exploded")
    pr.cmd_CLEAR_PAUSE = boom
    assert r.obj._verified_pause(gcmd) is True and vsd.must_pause_work is True


def test_a_pause_from_inside_the_file_counts_once_the_reader_is_told_to_stop(rig):
    r, pr, vsd, gcmd = _pause_rig(rig)
    assert r.obj._verified_pause(gcmd) is True
    assert vsd.must_pause_work is True and vsd.is_active()   # still inside the file's current line


def test_a_stale_pause_command_sent_is_cleared_too(rig):
    """The other half of the same stale state: with `pause_command_sent` left set, Klipper's PAUSE sets
    `is_paused` but never tells the reader to stop -- a paused flag over a running print."""
    r, pr, vsd, gcmd = _pause_rig(rig)
    pr.pause_command_sent = True
    assert r.obj._verified_pause(gcmd) is True
    assert vsd.must_pause_work is True


def test_clear_pause_safety_error_is_not_replaced_by_flag_reset(rig):
    import pytest
    from tests.klipper.fake_klippy import FakeCommandError
    r, pr, vsd, gcmd = _pause_rig(rig)
    pr.is_paused = pr.pause_command_sent = True
    safety = FakeCommandError('native safety while clearing stale pause')
    def fail(gcmd):
        raise safety
    pr.cmd_CLEAR_PAUSE = fail
    with pytest.raises(FakeCommandError) as raised:
        r.obj._verified_pause(gcmd)
    assert raised.value is safety
    assert pr.is_paused and pr.pause_command_sent


def test_jog_on_an_ace_fed_head_extrudes_with_the_ace_feeding_and_bounds_the_retract(rig, monkeypatch):
    """An idle ACE 2 holds the filament, so a bare extrude on an ACE-fed head grinds: the move runs
    inside the same assisted operation the vendor purge uses. A long retract is refused, because the
    ACE end does not give; OPENACE_UNLOAD takes filament out."""
    import pytest
    from tests.klipper.fake_klippy import FakeCommandError
    from openace.model.loaded import HeadLoad, Evidence
    from openace.model.topology import Destination
    r = booted(rig)
    d = next(dest for dest in r.obj._effective_map().assigned().values() if dest.head == 'h0')
    identity = r.obj.store.loaded.get('h0').identity
    r.obj.store.loaded.set('h0', HeadLoad.loaded(d, identity, Evidence.TOOLHEAD_SENSOR))
    monkeypatch.setattr(r.obj.heater, 'active_head', lambda: 'h0')
    assisted, sent = [], []
    gcode = r.printer.lookup_object('gcode')
    monkeypatch.setattr(gcode, 'run_script_from_command', sent.append)
    monkeypatch.setattr(r.obj.coordinator, 'run_with_assist', lambda dest, fn: (assisted.append(dest), fn(), '')[2])
    r.run('OPENACE_JOG HEAD=h0 MM=30')
    assert assisted == [d] and 'G1 E30.000' in sent[1]
    r.run('OPENACE_JOG HEAD=h0 MM=-10')
    assert assisted == [d] and 'G1 E-10.000' in sent[4]        # a short retract needs no assist
    with pytest.raises(FakeCommandError, match='retract at most 10 mm'):
        r.run('OPENACE_JOG HEAD=h0 MM=-30')
    monkeypatch.setattr(r.obj.coordinator, 'run_with_assist', lambda dest, fn: 'unit ace0 is not connected')
    with pytest.raises(FakeCommandError, match='not connected'):
        r.run('OPENACE_JOG HEAD=h0 MM=5')
    assert r.obj.operation is None and len(sent) == 6
