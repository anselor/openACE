"""M24 and the renamed native RESUME, sent by a person or a front end on a paused print, run the
RESUME transaction (audit item A13). The transaction's own final native resume still reaches the
native handler and never re-enters it.

Real selection, real assist, the real lifecycle wrappers. "Another program's wrappers" (a screen
package that wraps M24, RESUME and virtual_sdcard.do_resume) are modelled as pass-through wrappers
registered either before or after openACE installs its own.
"""
import pytest

from tests.klipper.test_full_extra import rig, replay_start_policy  # noqa: F401
from tests.klipper.test_start_boundary import vendor_printer, START_LINE
from tests.klipper.fake_klippy import FakeGCodeMacro


def other_wrappers(r, seen):
    """Pass-through wrappers around the three resume entries, as another package installs them."""
    gcode = r.printer.lookup_object('gcode')
    for name in ('M24', 'RESUME', 'BASE_RESUME'):
        previous = gcode.register_command(name, None)
        def wrapped(gcmd, _name=name, _previous=previous):
            seen.append(_name)
            return _previous(gcmd)
        gcode.register_command(name, wrapped)
    sd = r.printer.lookup_object('virtual_sdcard')
    native = sd.do_resume
    def do_resume():
        seen.append('do_resume')
        return native()
    sd.do_resume = do_resume


def install(r, pr, events, release, order=None, seen=None):
    """The vendor's RESUME (ending in `release`), the native handlers, and openACE's wrappers."""
    gcode = r.printer.lookup_object('gcode')
    sd = r.printer.lookup_object('virtual_sdcard')
    ps = r.printer.lookup_object('print_stats')
    gcode.register_command('M24', lambda g: (events.append('native_M24'), sd.do_resume(), ps.note_start()))
    gcode.register_command('M25', lambda g: (sd.do_pause(), ps.note_pause()))
    gcode.register_command('BASE_RESUME', lambda g: (events.append('native_BASE_RESUME'), pr.cmd_RESUME(g)))
    gcode.register_command('BASE_PAUSE', pr.cmd_PAUSE)
    gcode.register_command('CLEAR_PAUSE', pr.cmd_CLEAR_PAUSE)
    settings = r.printer.lookup_object('configfile')._settings
    settings['gcode_macro resume'] = {'rename_existing': 'BASE_RESUME'}
    settings['gcode_macro pause'] = {'rename_existing': 'BASE_PAUSE'}
    for command, native in [('M104', 'M99104'), ('M109', 'M99109')]:
        r.printer.lookup_object('gcode_macro ' + command).on_call = \
            lambda gcmd, native=native: gcode.run_script_from_command(
                native + ' ' + gcmd.get_raw_command_parameters())
    resume = FakeGCodeMacro('RESUME')
    resume.variables.update(resume_temperature0=220., resume_temperature1=0.)
    r.printer.add_object('gcode_macro RESUME', resume)
    def vendor_resume(gcmd):
        events.append('vendor_resume')
        r.obj.heater_primitive.heat_physical(0, resume.variables['resume_temperature0'], True)
        gcode.run_script_from_command('RESTORE_GCODE_STATE NAME=PAUSE MOVE=1')
        if release == 'M24':
            gcode.run_script_from_command('CLEAR_PAUSE\nM24')
        else:
            gcode.run_script_from_command('BASE_RESUME')
    gcode.register_command('RESUME', None)
    gcode.register_command('RESUME', vendor_resume)
    if order == 'other_first':
        other_wrappers(r, seen)
    r.obj._install_lifecycle_hooks()
    if order == 'openace_first':
        other_wrappers(r, seen)


def count_transactions(r, monkeypatch):
    runs = []
    real = r.obj.resume_transaction.run
    def run(gcmd, vendor):
        runs.append(r.obj.resume_transaction.running)
        return real(gcmd, vendor)
    monkeypatch.setattr(r.obj.resume_transaction, 'run', run)
    return runs


def paused_print(rig, tmp_path, release, order=None, seen=None):
    r = rig()
    r.setup_map()
    pr, events, path = vendor_printer(r, tmp_path)
    install(r, pr, events, release, order, seen)
    gcode = r.printer.lookup_object('gcode')
    sd = r.printer.lookup_object('virtual_sdcard')
    r.run('SDCARD_PRINT_FILE FILENAME="%s"' % path)
    r.run(START_LINE)
    sd.run_sd_line(gcode, 'G1 X20 Y30 Z5')
    r.run('PAUSE')
    assert pr.is_paused and r.obj.resume_transaction.pending is not None
    return r, pr, events


def assert_resumed_once(r, pr, events, runs, release):
    gcode = r.printer.lookup_object('gcode')
    sd = r.printer.lookup_object('virtual_sdcard')
    assert not pr.is_paused and r.obj.resume_transaction.pending is None, '\n'.join(gcode.responses[-10:])
    assert not r.obj.resume_transaction.running
    assert runs == [False], 'the RESUME transaction must run exactly once: %r' % (runs,)
    assert events.count('vendor_resume') == 1
    assert events.count('native_' + release) == 1, 'the final native resume must reach the native handler once'
    assert r.obj.store.loaded.get('h0').verified
    assert r.obj.get_status(0)['assist']['h0']['state'] == 'enabled'
    assert r.printer.lookup_object('gcode_move').gcode_position[:3] == [20., 30., 5.]
    sd.run_sd_line(gcode, 'G1 X7 Y8')
    assert r.printer.lookup_object('gcode_move').gcode_position[:2] == [7., 8.]


@pytest.mark.parametrize('entry', ['M24', 'BASE_RESUME'])
@pytest.mark.parametrize('release', ['M24', 'BASE_RESUME'])
def test_a_native_resume_sent_on_a_paused_print_runs_the_resume_transaction_once(
        rig, tmp_path, monkeypatch, entry, release):
    r, pr, events = paused_print(rig, tmp_path, release)
    runs = count_transactions(r, monkeypatch)
    r.run(entry)
    assert_resumed_once(r, pr, events, runs, release)
    responses = '\n'.join(r.printer.lookup_object('gcode').responses)
    assert 'cannot bypass recovery' not in responses and 'use RESUME' not in responses


@pytest.mark.parametrize('entry', ['M24', 'BASE_RESUME', 'RESUME'])
@pytest.mark.parametrize('release', ['M24', 'BASE_RESUME'])
@pytest.mark.parametrize('order', ['openace_first', 'other_first'])
def test_the_request_runs_once_in_either_install_order_with_another_packages_wrappers(
        rig, tmp_path, monkeypatch, entry, release, order):
    seen = []
    r, pr, events = paused_print(rig, tmp_path, release, order, seen)
    runs = count_transactions(r, monkeypatch)
    del seen[:]
    r.run(entry)
    assert_resumed_once(r, pr, events, runs, release)
    # The other package saw the RESUME it wraps exactly once (so its own handling ran as it does
    # for a RESUME press), and the transaction's final native resume passed through its wrapper.
    assert seen.count('RESUME') == 1, seen
    # Registered outside openACE's wrapper, the other package also sees the person's own command;
    # registered inside it, it sees only the final native resume (the request became a RESUME).
    assert seen.count(release) == (2 if entry == release and order == 'openace_first' else 1), seen
    if entry != release and entry != 'RESUME':
        assert seen.count(entry) == (1 if order == 'openace_first' else 0), seen
    if release == 'M24':
        assert seen.count('do_resume') == 1, seen


@pytest.mark.parametrize('release', ['M24', 'BASE_RESUME'])
def test_the_transactions_own_final_native_resume_does_not_re_enter_it(rig, tmp_path, monkeypatch, release):
    """RESUME itself: its vendor macro ends in the native resume, which must go to the native
    handler and must not be taken for a second request."""
    r, pr, events = paused_print(rig, tmp_path, release)
    runs = count_transactions(r, monkeypatch)
    requests = []
    real = r.obj.resume_transaction.request
    monkeypatch.setattr(r.obj.resume_transaction, 'request',
                        lambda *args, **kwargs: (requests.append(args), real(*args, **kwargs))[1])
    r.run('RESUME')
    assert requests == [], 'the inner native resume was treated as a new request'
    assert_resumed_once(r, pr, events, runs, release)
    assert not any('already in progress' in m for m in r.printer.lookup_object('gcode').responses)


@pytest.mark.parametrize('entry', ['M24', 'BASE_RESUME'])
def test_a_native_resume_keeps_the_print_paused_while_the_filament_is_still_missing(rig, tmp_path, monkeypatch, entry):
    """The physical reason is unchanged by the entry used: no filament, no continuation."""
    r = rig()
    r.setup_map()
    pr, events, path = vendor_printer(r, tmp_path)
    install(r, pr, events, 'M24')
    gcode = r.printer.lookup_object('gcode')
    sd = r.printer.lookup_object('virtual_sdcard')
    r.run('SDCARD_PRINT_FILE FILENAME="%s"' % path)
    r.device.remove(0)
    assert r.wait(lambda: r.obj.units['ace0'].driver.snapshot().slots[0].present is False)
    sd.run_sd_line(gcode, START_LINE)
    record = r.obj.resume_transaction.pending
    assert pr.is_paused and record.replay
    runs = count_transactions(r, monkeypatch)
    r.run(entry)
    assert runs == [False], 'the request must reach the transaction'
    assert pr.is_paused and r.obj.resume_transaction.pending is record
    assert 'vendor_resume' not in events and 'native_M24' not in events
    r.device.insert(0, material='PLA')
    assert r.wait(lambda: r.obj.units['ace0'].driver.snapshot().slots[0].present is True)
    r.run('OPENACE_SET_FILAMENT HEAD=h0 UNIT=ace0 SLOT=0 MATERIAL=PLA TEMP=210')
    r.run(entry)
    assert not pr.is_paused and r.obj.resume_transaction.pending is None, '\n'.join(gcode.responses[-10:])
    assert events.count('vendor_resume') == 1 and events.count('native_M24') == 1


def test_a_native_resume_on_a_print_that_is_not_paused_does_nothing(rig, tmp_path, monkeypatch):
    r = rig()
    r.setup_map()
    pr, events, path = vendor_printer(r, tmp_path)
    install(r, pr, events, 'M24')
    r.run('SDCARD_PRINT_FILE FILENAME="%s"' % path)
    r.run(START_LINE)
    r.run('M24')
    assert not pr.is_paused and r.obj.job_active
    assert 'vendor_resume' not in events and 'native_M24' not in events
    assert r.obj.resume_transaction.pending is None


@pytest.mark.parametrize('entry', ['M24', 'BASE_RESUME'])
def test_parameters_given_on_the_native_resume_reach_the_resume_that_runs(rig, tmp_path, monkeypatch, entry):
    r, pr, events = paused_print(rig, tmp_path, 'M24')
    gcode = r.printer.lookup_object('gcode')
    given = []
    previous = gcode.register_command('RESUME', None)
    gcode.register_command('RESUME', lambda g: (given.append(dict(g.get_command_parameters())), previous(g))[1])
    r.run(entry + ' VELOCITY=50')
    assert given == [{'VELOCITY': '50'}]
    assert not pr.is_paused and r.obj.resume_transaction.pending is None


@pytest.fixture(autouse=True)
def _replay_policy(replay_start_policy):
    """RB-14: these tests cover the start-macro replay path; the hold is in test_start_hold.py."""
