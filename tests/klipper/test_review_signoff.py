"""Reproductions from the partner's sign-off review (Codex, 2026-09-16), kept as they were written.

Four findings, each reduced to the smallest failing case:

  * a selection whose head was already the active extruder fed filament without ever checking that
    head's dock sensor, so an unmounted head was loaded into (CRITICAL);
  * a configuration edit committed while the coordinator still held reservations and an unresolved
    stop, because the binding's `_busy_heads()` was still the phase-2 stub;
  * a vendor macro that queued motion and then raised skipped the motion barrier, so the action
    failed and the reservation was released while the toolhead was still executing those moves;
  * a unit bound by `usb_path:` -- the approved location-only fallback -- was refused at
    identification on both generations, so an approved binding could never connect.

They are carried here under the partner's names and in the partner's shape rather than rewritten, so
the regressions stay recognisably theirs. Only the imports and the fixture wiring are adapted.
"""
import pytest
from tests.klipper.test_full_extra import rig
from tests.klipper.test_zr_ultra_printer import build_rig


def test_active_extruder_without_mount_evidence_must_not_feed(rig):
    r = rig()
    r.setup_map()
    # Same logical active head, but physically unmounted per adapter's own polarity (D3: on the
    # ZR-Ultra `docked0` True means the tool is IN ITS DOCK).
    r.printer.lookup_object('filament_switch_sensor docked0').set(True)
    assert r.obj.printer_actions._read_dock('h0') is True
    try:
        r.run('OPENACE_SELECT TOOL=0')
    except Exception:
        pass
    assert not any(c[0] == 'finish_load' for c in r.obj.printer_actions.calls), list(r.obj.printer_actions.calls)


def test_unresolved_operation_blocks_configuration_edits(rig):
    r = rig()
    r.setup_map()
    c = r.obj.coordinator
    c.operation_manager.reservations.acquire(['head:h0', 'unit:ace0', 'printer:motion'], 'failed-op')
    c.operation_manager.add_unresolved('failed-op', 'ace0')
    c._mark_stop_pending('ace0')
    r.obj.store.loaded.mark_unknown('h0')
    before = r.obj.store.config_revision
    try:
        r.run('OPENACE_UNMAP_TOOL TOOL=0')
    except Exception:
        pass
    assert r.obj.store.config_revision == before


def test_macro_error_after_queued_motion_still_waits(tmp_path):
    r = build_rig(tmp_path)
    order = []

    def failing_macro(line):
        order.append('queued motion')
        raise RuntimeError('later macro command failed')
    r['printer'].lookup_object('gcode').run_script_from_command = failing_macro
    r['printer'].lookup_object('toolhead').wait_moves = lambda: order.append('barrier')
    try:
        with pytest.raises(RuntimeError):
            r['adapter']._run_script('_OPENACE_ZRU_PARK', 'park', 'h0', 'op')
        assert order == ['queued motion', 'barrier']
    finally:
        r['adapter'].stop()


@pytest.mark.parametrize('generation', ['ace', 'ace2'])
def test_location_bound_unit_without_serial_or_uid_can_open(rig, monkeypatch, generation):
    import tests.klipper.test_full_extra as full
    from openace.transport.discovery import PortCandidate
    monkeypatch.setattr(full, 'CFG', full.CFG.replace('usb_serial: {serial}', 'usb_path: /dev/serial/by-path/p1'))

    def candidate(self, unit):
        unit.candidate = PortCandidate(self.link.path, '1a86', '55d3',
                                       'ace2' if generation == 'ace2' else 'ace', None,
                                       '/dev/serial/by-path/p1', None)
        return unit.candidate
    monkeypatch.setattr(full.Rig, '_candidate', candidate)
    original = full.Ace2Device
    monkeypatch.setattr(full, 'Ace2Device', lambda: original(uid=(0, 0, 0)))
    r = rig(generation=generation)
    unit = r.obj.units['ace0']
    assert unit.status == 'ready', unit.error


# ---------------------------------------------------------------------------------------------
# The rulings the partner's five reproductions do not reach. Written here rather than in the
# files above so one place carries the whole sign-off round.


def test_the_refusal_names_the_dock_sensor_it_read(rig):
    """A refusal an operator cannot act on is half a refusal: it has to name the sensor."""
    r = rig()
    r.setup_map()
    r.printer.lookup_object('filament_switch_sensor docked0').set(True)      # in its dock (D3)
    with pytest.raises(Exception) as excinfo:
        r.run('OPENACE_SELECT TOOL=0')
    message = str(excinfo.value)
    assert 'docked0' in message and 'Head 1' in message
    # Stage "select", before anything moved: no park, no feed, no purge.
    assert not any(c[0] in ('park', 'finish_load', 'unload_prep') for c in r.obj.printer_actions.calls)


def test_reset_state_is_refused_while_a_stop_is_unresolved(rig):
    """OPENACE_RESET_STATE discards the wiring that says which heads the unit openACE is still
    waiting on feeds. The in-flight guard does not cover it: a reservation an aborted operation kept
    outlives the command that made it."""
    r = rig()
    r.setup_map()
    c = r.obj.coordinator
    c.operation_manager.reservations.acquire(['head:h0', 'unit:ace0', 'printer:motion'], 'failed-op')
    c.operation_manager.add_unresolved('failed-op', 'ace0')
    c._mark_stop_pending('ace0')
    before = r.obj.store.config_revision
    with pytest.raises(Exception) as excinfo:
        r.run('OPENACE_RESET_STATE FORCE=1')
    assert 'stop be confirmed' in str(excinfo.value)
    assert r.obj.store.config_revision == before


def test_a_reservation_alone_blocks_an_edit_and_releasing_it_unblocks_one(rig):
    """The guard tracks what is HELD, not what failed: releasing the reservation ends the refusal."""
    r = rig()
    r.setup_map()
    c = r.obj.coordinator
    c.operation_manager.reservations.acquire(['head:h0'], 'op-1')
    assert [h for h, _reason in r.obj._busy_heads()] == ['h0']
    before = r.obj.store.config_revision
    with pytest.raises(Exception):
        r.run('OPENACE_UNMAP_TOOL TOOL=0')
    assert r.obj.store.config_revision == before
    c.operation_manager.reservations.release('op-1')
    assert r.obj._busy_heads() == []
    r.run('OPENACE_UNMAP_TOOL TOOL=0')
    assert r.obj.store.config_revision == before + 1


def test_a_failed_motion_barrier_leaves_the_outcome_uncertain_never_done(tmp_path):
    """If the barrier itself cannot say the machine stopped, nothing else may say the action did."""
    r = build_rig(tmp_path)
    try:
        r['printer'].lookup_object('gcode').run_script_from_command = lambda line: None

        def broken():
            raise RuntimeError('toolhead lost communication')
        r['printer'].lookup_object('toolhead').wait_moves = broken
        with pytest.raises(RuntimeError):
            r['adapter']._run_script('_OPENACE_ZRU_PARK', 'park', 'h0', 'op')
        kinds = [e.kind for e in r['events']]
        from openace.interfaces.types import EventKind
        assert EventKind.ACTION_DONE not in kinds
        failed = [e for e in r['events'] if e.kind == EventKind.ACTION_FAILED]
        assert failed and 'UNKNOWN' in failed[-1].data['reason']
    finally:
        r['adapter'].stop()


def test_the_original_macro_error_survives_a_failed_barrier(tmp_path):
    """The barrier's own failure is added to the report, never substituted for the reason the action
    failed in the first place."""
    r = build_rig(tmp_path)
    try:
        def failing_macro(line):
            raise RuntimeError('vendor macro refused')
        r['printer'].lookup_object('gcode').run_script_from_command = failing_macro

        def broken():
            raise RuntimeError('toolhead lost communication')
        r['printer'].lookup_object('toolhead').wait_moves = broken
        with pytest.raises(RuntimeError):
            r['adapter']._run_script('_OPENACE_ZRU_PARK', 'park', 'h0', 'op')
        from openace.interfaces.types import EventKind
        failed = [e for e in r['events'] if e.kind == EventKind.ACTION_FAILED]
        reason = failed[-1].data['reason']
        assert reason.startswith('vendor macro refused')
        assert 'toolhead lost communication' in reason and 'UNKNOWN' in reason
    finally:
        r['adapter'].stop()


@pytest.mark.parametrize('generation', ['ace', 'ace2'])
def test_a_serial_bound_unit_whose_serial_is_missing_is_still_refused(rig, monkeypatch, generation):
    """The relaxation is scoped to the binding the operator actually chose. `usb_serial:` still means
    what it meant: a port that reports no serial number is not this unit."""
    import tests.klipper.test_full_extra as full
    from openace.transport.discovery import PortCandidate

    def candidate(self, unit):
        unit.candidate = PortCandidate(self.link.path, '1a86', '55d3',
                                       'ace2' if generation == 'ace2' else 'ace', None,
                                       '/dev/serial/by-path/p1', None)
        return unit.candidate
    monkeypatch.setattr(full.Rig, '_candidate', candidate)
    original = full.Ace2Device
    monkeypatch.setattr(full, 'Ace2Device', lambda: original(uid=(0, 0, 0)))
    r = rig(generation=generation)
    unit = r.obj.units['ace0']
    assert unit.status == 'failed'
    assert 'serial number' in unit.error


def test_status_carries_the_location_only_limitation(rig, monkeypatch):
    """Global Constraint 6: the `usb_path:` limitation is REPORTED, not hidden, on a unit that
    connected on it."""
    import tests.klipper.test_full_extra as full
    from openace.transport.discovery import PortCandidate
    monkeypatch.setattr(full, 'CFG', full.CFG.replace('usb_serial: {serial}', 'usb_path: /dev/serial/by-path/p1'))

    def candidate(self, unit):
        unit.candidate = PortCandidate(self.link.path, '1a86', '55d3', 'ace2', None,
                                       '/dev/serial/by-path/p1', None)
        return unit.candidate
    monkeypatch.setattr(full.Rig, '_candidate', candidate)
    original = full.Ace2Device
    monkeypatch.setattr(full, 'Ace2Device', lambda: original(uid=(0, 0, 0)))
    r = rig()
    entry = r.obj.get_status(r.printer.get_reactor().monotonic())['devices']['units']['ace0']
    assert entry['status'] == 'ready'
    assert entry['identity_distinguishable'] is False
    assert 'location' in entry['identity']
    assert 'usb_serial:' in entry['action']


# ---------------------------------------------------------------------------------------------
# The binding's qualification of finding 3: only a COMPLETED barrier may release the printer.


def _break_the_park_macro(r, barrier):
    """Park raises after the macro has queued its motion; `barrier` is what wait_moves then does."""
    gcode = r.printer.lookup_object('gcode')
    original = gcode.run_script_from_command

    def failing(line):
        if line.startswith('_OPENACE_ZRU_PARK'):
            raise RuntimeError('park macro failed')
        return original(line)
    gcode.run_script_from_command = failing
    r.printer.lookup_object('toolhead').wait_moves = barrier


def test_a_macro_error_with_a_failed_barrier_keeps_the_printer_reserved(rig):
    """Marking the head unknown is not enough. Until a barrier returns, the toolhead may still be
    executing the moves the macro queued, so the reservation that stops the NEXT operation issuing
    motion is held."""
    r = rig()
    r.setup_map()

    def broken():
        raise RuntimeError('toolhead lost communication')
    _break_the_park_macro(r, broken)
    with pytest.raises(Exception):
        r.run('OPENACE_SELECT TOOL=0')
    c = r.obj.coordinator
    assert c.operation_manager.reservations.holder('printer:motion') is not None
    assert c.operation_manager.reservations.holder('head:h0') is not None
    # The ORIGINAL error is what the operation reported, and the hold records it too.
    held = list(c.operation_manager.motion_hold_reasons().values())
    assert held and held[0].startswith('park macro failed')
    assert 'toolhead lost communication' in held[0]
    # A second selection cannot take the printer while the first one's hold stands.
    with pytest.raises(Exception) as excinfo:
        r.run('OPENACE_SELECT TOOL=0')
    assert 'busy' in str(excinfo.value)


def test_a_macro_error_with_a_clean_barrier_releases_the_printer(rig):
    """The other half: the barrier completed, so the machine is idle and the failure is just a
    failure. Holding the printer here would strand it on every refused macro."""
    r = rig()
    r.setup_map()
    _break_the_park_macro(r, lambda: None)
    with pytest.raises(Exception):
        r.run('OPENACE_SELECT TOOL=0')
    c = r.obj.coordinator
    assert c.operation_manager.reservations.holder('printer:motion') is None
    assert c.operation_manager.reservations.holder('head:h0') is None
    assert c.operation_manager.motion_hold_reasons() == {}


def test_recover_releases_the_printer_only_when_a_barrier_returns(rig):
    """Only the barrier can clear the hold: a recovery run while it is still failing keeps it."""
    r = rig()
    r.setup_map()
    state = {'fail': True}

    def barrier():
        if state['fail']:
            raise RuntimeError('toolhead lost communication')
    _break_the_park_macro(r, barrier)
    with pytest.raises(Exception):
        r.run('OPENACE_SELECT TOOL=0')
    c = r.obj.coordinator
    report = c.recover()
    assert c.operation_manager.reservations.holder('printer:motion') is not None
    assert any('stays reserved' in q for q in report.waiting)
    state['fail'] = False
    report = c.recover()
    assert any('toolhead is idle' in a for a in report.applied)
    assert c.operation_manager.reservations.holder('printer:motion') is None
    assert c.operation_manager.reservations.holder('head:h0') is None


def test_an_edit_is_refused_while_the_printer_hold_stands(rig):
    """The hold is a held reservation like any other, so the editing guards see it."""
    r = rig()
    r.setup_map()

    def broken():
        raise RuntimeError('toolhead lost communication')
    _break_the_park_macro(r, broken)
    with pytest.raises(Exception):
        r.run('OPENACE_SELECT TOOL=0')
    assert [h for h, _reason in r.obj._busy_heads()] == ['h0']
    before = r.obj.store.config_revision
    with pytest.raises(Exception):
        r.run('OPENACE_UNMAP_TOOL TOOL=0')
    assert r.obj.store.config_revision == before


# ---------------------------------------------------------------------------------------------
# The partner's second pass on 31580a5: a late failure event, after its waiter ended.
# Carried in the partner's shape; only the import is adapted.


@pytest.mark.parametrize('invalidate', ['timeout', 'cancel'])
def test_late_failed_barrier_keeps_reservations(rig, invalidate):
    r = rig()
    r.setup_map()
    c = r.obj.coordinator
    c.config.action_timeout_s = .01
    gcode = r.printer.lookup_object('gcode')
    original = gcode.run_script_from_command

    def fail_macro(line):
        if line.startswith('_OPENACE_ZRU_PARK'):
            if invalidate == 'timeout':
                r.printer.get_reactor().advance(.02)
            else:
                from openace.interfaces.types import Event, EventKind
                snap = c.units['ace0'].snapshot()
                c.on_unit_event(Event(EventKind.CONNECTION_LOST, 'ace0', snap.session, snap.seq + 1,
                                      None, {'reason': 'unit disconnected during macro'}))
            raise RuntimeError('macro failed after its waiter ended')
        return original(line)
    gcode.run_script_from_command = fail_macro

    def fail_barrier():
        raise RuntimeError('barrier failed')
    r.printer.lookup_object('toolhead').wait_moves = fail_barrier
    with pytest.raises(Exception):
        r.run('OPENACE_SELECT TOOL=0')
    assert c.operation_manager.reservations.holder('printer:motion') is not None
    assert c.operation_manager.motion_hold_reasons()


def test_a_late_completed_barrier_clears_the_hold_and_releases(rig):
    """The other direction of the same rule: evidence that arrives after the waiter has gone still
    counts, so a barrier that finally returned releases what its failure was holding."""
    from openace.interfaces.types import EventKind
    r = rig()
    r.setup_map()

    def broken():
        raise RuntimeError('toolhead lost communication')
    _break_the_park_macro(r, broken)
    with pytest.raises(Exception):
        r.run('OPENACE_SELECT TOOL=0')
    c = r.obj.coordinator
    op = list(c.operation_manager.motion_hold_reasons())[0]
    sub = [s for s, known in c.operation_manager.submissions_status().items()
           if known[0] == op and s.endswith(":park")][0]          # not the homing check before it
    assert c.operation_manager.reservations.holder('printer:motion') == op
    # The adapter's barrier returned, late, for that same submission. Nothing is waiting on it.
    r.obj.printer_actions._emit(EventKind.ACTION_DONE, sub, {'op': 'park', 'head': 'h0'})
    assert c.operation_manager.motion_hold_reasons() == {}
    assert c.operation_manager.reservations.holder('printer:motion') is None
    assert c.operation_manager.reservations.holder('head:h0') is None


def test_a_late_event_never_releases_an_operation_that_is_still_running(rig):
    """Recording evidence and handing resources back are different things. Only an operation whose
    reservations `abort()` deliberately kept may be released this way: taking the printer away from
    work still in progress would be the very failure the hold exists to prevent."""
    from openace.interfaces.types import EventKind
    r = rig()
    r.setup_map()
    c = r.obj.coordinator
    c.operation_manager.reservations.acquire(['head:h0', 'printer:motion'], 'op-live')
    c.operation_manager.ensure('op-live', 'h0')
    c._register_submission('op-live:park', 'op-live', r.obj.printer_actions._session)
    c.operation_manager.hold_motion('op-live', 'op-live:park', 'barrier state unknown')   # while it still runs
    r.obj.printer_actions._emit(EventKind.ACTION_DONE, 'op-live:park', {'op': 'park', 'head': 'h0'})
    assert c.operation_manager.motion_hold_reasons() == {}                          # the evidence is recorded
    assert c.operation_manager.reservations.holder('printer:motion') == 'op-live'   # the resources are not handed back
    assert c.operation_manager.reservations.holder('head:h0') == 'op-live'


def test_shutdown_during_barrier_is_not_stop_evidence(tmp_path):
    """The partner's reproduction, kept as written: a barrier that returned because Klipper shut the
    printer down never saw the moves finish."""
    from openace.interfaces.types import EventKind
    r = build_rig(tmp_path)
    try:
        r['printer'].lookup_object('gcode').run_script_from_command = lambda line: None

        def interrupted_barrier():
            r['printer']._shutdown = True
        r['printer'].lookup_object('toolhead').wait_moves = interrupted_barrier
        r['adapter']._run_script('_OPENACE_ZRU_PARK', 'park', 'h0', 'op')
        failure = [e for e in r['events'] if e.kind == EventKind.ACTION_FAILED][-1]
        assert failure.data['motion'] == 'unknown', failure.data
    finally:
        r['adapter'].stop()


def test_a_shutdown_after_a_macro_error_is_still_motion_unknown(tmp_path):
    """Both at once: the original error leads, and the shutdown still makes the motion state unknown."""
    from openace.interfaces.types import EventKind
    r = build_rig(tmp_path)
    try:
        def failing_macro(line):
            raise RuntimeError('vendor macro refused')
        r['printer'].lookup_object('gcode').run_script_from_command = failing_macro

        def interrupted_barrier():
            r['printer']._shutdown = True
        r['printer'].lookup_object('toolhead').wait_moves = interrupted_barrier
        with pytest.raises(RuntimeError):
            r['adapter']._run_script('_OPENACE_ZRU_PARK', 'park', 'h0', 'op')
        failure = [e for e in r['events'] if e.kind == EventKind.ACTION_FAILED][-1]
        assert failure.data['motion'] == 'unknown'
        assert failure.data['reason'].startswith('vendor macro refused')
        assert 'shut down' in failure.data['reason']
    finally:
        r['adapter'].stop()


# ------------------------------------------------- correlation: session AND owning operation


def test_a_stale_stopped_from_an_earlier_operation_leaves_the_running_one_alone(rig):
    """Motion evidence is correlated to the operation that submitted the request. An event naming an
    older operation says nothing about the one holding the printer now."""
    from openace.interfaces.types import Event, EventKind
    r = rig()
    r.setup_map()
    c = r.obj.coordinator
    session = r.obj.printer_actions._session
    # Operation A: aborted, held, its hold still standing.
    c.operation_manager.reservations.acquire(['head:h1'], 'op-a')
    c.operation_manager.ensure('op-a', 'h1')
    c._register_submission('op-a:park', 'op-a', session)
    c.operation_manager.hold_motion('op-a', 'op-a:park', 'barrier state unknown')
    c.operation_manager.hold('op-a')
    # Operation B: running now, holding the printer and h0.
    c.operation_manager.reservations.acquire(['head:h0', 'printer:motion'], 'op-b')
    c.operation_manager.ensure('op-b', 'h0')
    c._register_submission('op-b:park', 'op-b', session)
    c.operation_manager.hold_motion('op-b', 'op-b:park', 'barrier state unknown')
    c.on_printer_event(Event(EventKind.ACTION_DONE, 'printer', session, 99, 'op-a:park',
                             {'op': 'park', 'head': 'h1'}))
    # A's hold cleared and A released; B untouched in every respect.
    assert 'op-a' not in c.operation_manager.motion_hold_reasons()
    assert c.operation_manager.reservations.holder('head:h1') is None
    assert c.operation_manager.motion_hold_reasons().get('op-b') == 'barrier state unknown'
    assert c.operation_manager.reservations.holder('printer:motion') == 'op-b'
    assert c.operation_manager.reservations.holder('head:h0') == 'op-b'


def test_a_stopped_event_keeps_reservations_while_an_ace_stop_is_unresolved(rig):
    """The toolhead being idle says nothing about a unit that may still be feeding. An unconfirmed ACE
    stop keeps every one of the operation's reservations."""
    from openace.interfaces.types import Event, EventKind
    r = rig()
    r.setup_map()
    c = r.obj.coordinator
    session = r.obj.printer_actions._session
    c.operation_manager.reservations.acquire(['head:h0', 'unit:ace0', 'printer:motion'], 'op-x')
    c.operation_manager.ensure('op-x', 'h0')
    c.operation_manager.track_slot('op-x', 'ace0', 0)
    c._register_submission('op-x:park', 'op-x', session)
    c.operation_manager.hold_motion('op-x', 'op-x:park', 'barrier state unknown')
    c.operation_manager.hold('op-x')
    c._mark_stop_pending('ace0')
    c.on_printer_event(Event(EventKind.ACTION_DONE, 'printer', session, 99, 'op-x:park',
                             {'op': 'park', 'head': 'h0'}))
    assert 'op-x' not in c.operation_manager.motion_hold_reasons()          # the toolhead evidence is recorded
    assert c.operation_manager.reservations.holder('printer:motion') == 'op-x'   # and nothing is released
    assert c.operation_manager.reservations.holder('unit:ace0') == 'op-x'


def test_an_event_from_a_previous_printer_session_is_ignored(rig):
    """A restarted adapter is a different machine state. An event from the session before it can
    neither raise a hold nor clear one."""
    from openace.interfaces.types import Event, EventKind
    r = rig()
    r.setup_map()
    c = r.obj.coordinator
    session = r.obj.printer_actions._session
    c.operation_manager.reservations.acquire(['head:h0', 'printer:motion'], 'op-y')
    c.operation_manager.ensure('op-y', 'h0')
    c._register_submission('op-y:park', 'op-y', session)
    c.operation_manager.hold_motion('op-y', 'op-y:park', 'barrier state unknown')
    c.operation_manager.hold('op-y')
    c.on_printer_event(Event(EventKind.ACTION_DONE, 'printer', session - 1, 99, 'op-y:park',
                             {'op': 'park', 'head': 'h0'}))
    assert c.operation_manager.motion_hold_reasons().get('op-y') == 'barrier state unknown'
    assert c.operation_manager.reservations.holder('printer:motion') == 'op-y'
    # Nor may a stale failure raise a hold on an operation that has none.
    c.operation_manager.resolve_motion_hold('op-y')
    c.on_printer_event(Event(EventKind.ACTION_FAILED, 'printer', session - 1, 100, 'op-y:park',
                             {'op': 'park', 'head': 'h0', 'motion': 'unknown', 'reason': 'stale'}))
    assert c.operation_manager.motion_hold_reasons() == {}


# ------------------------------------------------- the partner's third pass on cbc1a25


def test_submission_records_are_dropped_when_the_operation_ends(rig):
    """An operation that reached a terminal state with every hold released leaves nothing behind.

    The table would otherwise grow for the life of the session, and a stale entry is worse than a
    large one: it lets an event from a finished operation be matched and acted on later.
    """
    r = rig()
    r.setup_map()
    c = r.obj.coordinator
    r.run('OPENACE_SELECT TOOL=0')
    assert c.operation_manager.submissions_status() == {}
    assert c.operation_manager.submissions_status() == {}


def test_an_earlier_completion_does_not_clear_a_later_submissions_uncertainty(rig):
    """Evidence is correlated per SUBMISSION, not just per operation.

    One operation issues several actions. A park that completed cleanly says nothing about the purge
    barrier that failed afterwards, so replaying the park's completion must not take the hold the
    purge raised -- and with it the reservations -- away.
    """
    from openace.interfaces.types import Event, EventKind
    r = rig()
    r.setup_map()
    c = r.obj.coordinator
    session = r.obj.printer_actions._session
    c.operation_manager.reservations.acquire(['head:h0', 'printer:motion'], 'op-multi')
    c.operation_manager.ensure('op-multi', 'h0')
    park = c._register_submission('op-multi:park', 'op-multi', session)
    purge = c._register_submission('op-multi:finish_load', 'op-multi', session)
    assert purge > park
    # The park completed cleanly; the purge that followed it failed its barrier.
    c.on_printer_event(Event(EventKind.ACTION_DONE, 'printer', session, 10, 'op-multi:park',
                             {'op': 'park', 'head': 'h0'}))
    c.on_printer_event(Event(EventKind.ACTION_FAILED, 'printer', session, 11, 'op-multi:finish_load',
                             {'op': 'finish_load', 'head': 'h0', 'motion': 'unknown',
                              'reason': 'the motion barrier failed'}))
    c.operation_manager.hold('op-multi')
    assert c.operation_manager.motion_hold_reasons()['op-multi'] == 'the motion barrier failed'
    # The park's completion, replayed. It is older than the failure and clears nothing.
    c.on_printer_event(Event(EventKind.ACTION_DONE, 'printer', session, 12, 'op-multi:park',
                             {'op': 'park', 'head': 'h0'}))
    assert c.operation_manager.motion_hold_reasons()['op-multi'] == 'the motion barrier failed'
    assert c.operation_manager.reservations.holder('printer:motion') == 'op-multi'
    assert c.operation_manager.reservations.holder('head:h0') == 'op-multi'
    # The purge's own barrier returning is what clears it.
    c.on_printer_event(Event(EventKind.ACTION_DONE, 'printer', session, 13, 'op-multi:finish_load',
                             {'op': 'finish_load', 'head': 'h0'}))
    assert c.operation_manager.motion_hold_reasons() == {}
    assert c.operation_manager.reservations.holder('printer:motion') is None


# The partner's own reproductions for the two defects above, kept as written (only the imports are
# hoisted to the top of this file). They arrived after the fix; both were confirmed failing on cbc1a25.


def test_completed_operation_discards_printer_correlations(rig):
    r = rig()
    r.setup_map()
    r.run('OPENACE_SELECT TOOL=0')
    assert r.obj.coordinator.operation_manager.submissions_status() == {}


def test_completed_operation_ignores_late_failure(rig):
    from openace.interfaces.types import Event, EventKind
    r = rig()
    r.setup_map()
    r.run('OPENACE_SELECT TOOL=0')
    c = r.obj.coordinator
    c.on_printer_event(Event(EventKind.ACTION_FAILED, 'printer', r.obj.printer_actions._session, 999,
                             'select-1:park', {'motion': 'unknown', 'reason': 'old failure'}))
    assert c.operation_manager.motion_hold_reasons() == {}


def test_old_park_completion_cannot_clear_later_purge_barrier_failure(rig):
    from openace.interfaces.types import EventKind
    r = rig()
    r.setup_map()
    events = []
    r.obj.printer_actions.subscribe(events.append)
    g = r.printer.lookup_object('gcode')
    original = g.run_script_from_command
    state = {'purge': False}

    def script(line):
        if line.startswith('_OPENACE_ZRU_PURGE'):
            state['purge'] = True
        return original(line)
    g.run_script_from_command = script

    def barrier():
        if state['purge']:
            raise RuntimeError('purge barrier failed')
    r.printer.lookup_object('toolhead').wait_moves = barrier
    with pytest.raises(Exception):
        r.run('OPENACE_SELECT TOOL=0')
    c = r.obj.coordinator
    assert c.operation_manager.motion_hold_reasons()
    assert c.operation_manager.reservations.holder('printer:motion')
    old = next(e for e in events if e.kind == EventKind.ACTION_DONE and e.op_id.endswith(':park'))
    c.on_printer_event(old)
    assert c.operation_manager.reservations.holder('printer:motion'), 'old park completion released printer after failed purge barrier'
    assert c.operation_manager.motion_hold_reasons()


# ------------------------------------------------- one submission answers once


def _hold_rig(rig):
    """An operation holding the printer, with one registered park submission."""
    r = rig()
    r.setup_map()
    c = r.obj.coordinator
    session = r.obj.printer_actions._session
    c.operation_manager.reservations.acquire(['head:h0', 'printer:motion'], 'op-s')
    c.operation_manager.ensure('op-s', 'h0')
    c._register_submission('op-s:park', 'op-s', session)
    c.operation_manager.hold('op-s')
    return r, c, session


def test_a_replayed_stopped_cannot_take_a_later_hold_away(rig):
    """A submission's stop evidence is consumed once. Replaying the event that cleared an earlier
    hold must not clear a NEW one raised afterwards -- the machine said one thing, once."""
    from openace.interfaces.types import Event, EventKind
    r, c, session = _hold_rig(rig)
    c.on_printer_event(Event(EventKind.ACTION_FAILED, 'printer', session, 10, 'op-s:park',
                             {'op': 'park', 'head': 'h0', 'motion': 'unknown', 'reason': 'first'}))
    assert c.operation_manager.motion_hold_reasons()['op-s'] == 'first'
    stopped = Event(EventKind.ACTION_DONE, 'printer', session, 11, 'op-s:park',
                    {'op': 'park', 'head': 'h0'})
    c.on_printer_event(stopped)
    assert c.operation_manager.motion_hold_reasons() == {}
    assert c.operation_manager.reservations.holder('printer:motion') is None
    # The barrier fails again, on a fresh submission of the same operation.
    c.operation_manager.reservations.acquire(['head:h0', 'printer:motion'], 'op-s')
    c.operation_manager.ensure('op-s', 'h0')
    c.operation_manager.hold('op-s')
    c._register_submission('op-s:purge', 'op-s', session)
    c.on_printer_event(Event(EventKind.ACTION_FAILED, 'printer', session, 12, 'op-s:purge',
                             {'op': 'purge', 'head': 'h0', 'motion': 'unknown', 'reason': 'second'}))
    assert c.operation_manager.motion_hold_reasons()['op-s'] == 'second'
    c.on_printer_event(stopped)                       # the very same event object, replayed
    assert c.operation_manager.motion_hold_reasons()['op-s'] == 'second'
    assert c.operation_manager.reservations.holder('printer:motion') == 'op-s'


def test_an_out_of_order_event_for_a_submission_is_ignored(rig):
    """Sequence numbers order a submission's own events. One arriving behind an event already
    accounted for says nothing the submission has not already said."""
    from openace.interfaces.types import Event, EventKind
    r, c, session = _hold_rig(rig)
    c.on_printer_event(Event(EventKind.ACTION_DONE, 'printer', session, 20, 'op-s:park',
                             {'op': 'park', 'head': 'h0'}))
    c.on_printer_event(Event(EventKind.ACTION_FAILED, 'printer', session, 15, 'op-s:park',
                             {'op': 'park', 'head': 'h0', 'motion': 'unknown', 'reason': 'stale'}))
    assert c.operation_manager.motion_hold_reasons() == {}
    assert c.operation_manager.reservations.holder('printer:motion') == 'op-s'   # nothing was released either


def test_a_later_actions_completion_is_not_evidence_about_an_outstanding_barrier(rig):
    """Submission ordering alone is not fresh stop evidence. Only the submission that owes the answer
    can give it."""
    from openace.interfaces.types import Event, EventKind
    r, c, session = _hold_rig(rig)
    c.on_printer_event(Event(EventKind.ACTION_FAILED, 'printer', session, 10, 'op-s:park',
                             {'op': 'park', 'head': 'h0', 'motion': 'unknown', 'reason': 'park'}))
    c._register_submission('op-s:purge', 'op-s', session)
    c.on_printer_event(Event(EventKind.ACTION_DONE, 'printer', session, 11, 'op-s:purge',
                             {'op': 'purge', 'head': 'h0'}))
    assert c.operation_manager.motion_hold_reasons()['op-s'] == 'park'
    assert c.operation_manager.reservations.holder('printer:motion') == 'op-s'


def test_a_late_failure_still_lands_with_no_waiter_left(rig):
    """Guard against regressing the earlier fix: the per-submission rules narrow WHICH events count,
    never whether a waiter was still listening when one arrived."""
    from openace.interfaces.types import Event, EventKind
    r, c, session = _hold_rig(rig)
    assert c.scheduler._waiters == []          # nothing is waiting on anything
    c.on_printer_event(Event(EventKind.ACTION_FAILED, 'printer', session, 30, 'op-s:park',
                             {'op': 'park', 'head': 'h0', 'motion': 'unknown', 'reason': 'no waiter'}))
    assert c.operation_manager.motion_hold_reasons()['op-s'] == 'no waiter'
    assert c.operation_manager.reservations.holder('printer:motion') == 'op-s'


def test_a_second_completion_from_one_submission_is_a_duplicate_not_new_evidence(rig):
    """A submission answers ONCE. The adapter emits one terminal event per request, so a second
    "stopped" from the same submission -- even carrying a later sequence -- is that answer arriving
    twice, not a fresh observation, and it may not clear a hold raised after it.

    What can clear such a hold is OPENACE_RECOVER, which runs a barrier of its own rather than
    reading someone else's.
    """
    from openace.interfaces.types import Event, EventKind
    r, c, session = _hold_rig(rig)
    c.on_printer_event(Event(EventKind.ACTION_DONE, 'printer', session, 10, 'op-s:park',
                             {'op': 'park', 'head': 'h0'}))
    c.on_printer_event(Event(EventKind.ACTION_FAILED, 'printer', session, 11, 'op-s:park',
                             {'op': 'park', 'head': 'h0', 'motion': 'unknown', 'reason': 'barrier'}))
    assert c.operation_manager.motion_hold_reasons()['op-s'] == 'barrier'
    c.on_printer_event(Event(EventKind.ACTION_DONE, 'printer', session, 12, 'op-s:park',
                             {'op': 'park', 'head': 'h0'}))
    assert c.operation_manager.motion_hold_reasons()['op-s'] == 'barrier'
    assert c.operation_manager.reservations.holder('printer:motion') == 'op-s'
