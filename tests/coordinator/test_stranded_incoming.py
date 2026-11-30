"""A change stopped while the NEW filament was feeding leaves that filament in the shared path.

Live 2026-11-29 (ZR-Ultra): a dry print was changing Head 2 from A1 to A2; Stop was pressed while A2
was feeding, after A1 had been pulled back. The head record stayed in transit with A2, sensor clear.
The next print's first load fed A1 into the tube A2 still occupied past the hub: five attempts met
resistance about 230-270 mm out, and the record was rewritten to A1, losing A2.

Rule: a record must not be overwritten while another source's filament may still be in the shared
path. Another slot of the same head is selected only after the stranded one is brought back to the
head sensor and unloaded clear of the hub, as an interrupted unload's filament already is."""
from openace.model.loaded import Evidence
from openace.model.topology import Destination
from tests.coordinator.test_stop_after_pull_back import loaded, on_first

D0 = Destination("h0", "ace0", 0)
D1 = Destination("h0", "ace0", 1)


def _stopped_while_feeding_slot_1(rig):
    c = loaded(rig)
    c.config.path_clear_mm['ace0:1'] = 125
    on_first(rig['unit'], 'feed', lambda: c.request_stop('stop pressed', finish_unload=True))
    out = c.select_tool(1)
    assert not out.ok
    load = rig['loaded'].get('h0')
    assert load.evidence is Evidence.IN_TRANSIT and load.destination == D1, load
    assert rig['printer']._sensors['h0'] is False             # it never reached the head
    rig['unit'].moves.clear()
    c.resume()
    return c


def _watch_records(rig):
    """Every record written for h0 from here on, in order."""
    seen = []
    loaded_ = rig['loaded']
    original = loaded_._replace

    def spy(head, load, *args, **kwargs):
        if head == 'h0':
            seen.append(load)
        return original(head, load, *args, **kwargs)
    loaded_._replace = spy
    return seen


def test_the_stranded_slot_is_withdrawn_before_the_other_slot_feeds(rig):
    c = _stopped_while_feeding_slot_1(rig)
    out = c.select_tool(0)
    assert out.ok, out
    moves = rig['unit'].moves
    first_slot0 = next(i for i, m in enumerate(moves) if m[1] == 0)
    before = moves[:first_slot0]
    assert before and all(m[1] == 1 for m in before), moves
    assert 'retract' in [m[0] for m in before], moves            # slot 1 pulled back clear ...
    first_retract = [m[0] for m in before].index('retract')
    assert any(m[0] != 'retract' for m in before[:first_retract]), moves  # ... from the sensor
    load = rig['loaded'].get('h0')
    assert load.verified and load.destination == D0


def test_the_stranded_slot_stays_on_record_until_it_is_clear(rig):
    c = _stopped_while_feeding_slot_1(rig)
    records = _watch_records(rig)
    assert c.select_tool(0).ok
    # Slot 1 is named (moving out) before anything names slot 0, and nothing before that says the
    # head is empty: the clear sensor speaks for the head, not the shared tube.
    first_d0 = next(i for i, r in enumerate(records) if r.destination == D0)
    first_d1 = next((i for i, r in enumerate(records) if r.destination == D1), None)
    assert first_d1 is not None and first_d1 < first_d0, records
    assert records[first_d1].evidence is Evidence.IN_TRANSIT_OUT, records
    assert not any(r.state == 'empty' for r in records[:first_d1]), records


def test_selecting_the_stranded_slot_itself_just_feeds_it_on(rig):
    c = _stopped_while_feeding_slot_1(rig)
    out = c.select_tool(1)
    assert out.ok, out
    assert 'retract' not in [m[0] for m in rig['unit'].moves], rig['unit'].moves
    assert all(m[1] == 1 for m in rig['unit'].moves), rig['unit'].moves
    assert rig['loaded'].get('h0').destination == D1


PATH_TEXT = "ace0:1's filament may still be in head h0's path from an interrupted change"
PATH_SHOWN = "A2's filament may still be in Head 1's path from an interrupted change"
BY_HAND = "Pull it back past the hub by hand, then try again"


def shown(text):
    from openace.binding.ui_status import user_text
    return user_text(text, ["ace0"], ["h0", "h1", "h2"], {"ace0": "A"})


def _assert_kept(rig):
    load = rig['loaded'].get('h0')
    assert load.moving and load.destination == D1, load


def test_a_stranded_slot_that_no_longer_reads_filament_stops_the_load_before_anything_moves(rig):
    """Review 2026-11-29: the fallback used to record the head empty and feed the other slot into the
    obstruction five times. Nothing can pull the strand back, so nothing moves and the record stays."""
    c = _stopped_while_feeding_slot_1(rig)
    rig['unit']._present[1] = None                    # the slot no longer reports the filament
    out = c.select_tool(0)
    assert not out.ok, out
    assert PATH_TEXT in out.reason and BY_HAND in out.reason and 'OPENACE' not in out.reason, out.reason
    assert PATH_SHOWN in shown(out.reason), shown(out.reason)
    assert rig['unit'].moves == []
    _assert_kept(rig)
    assert c.paused and c.paused['tool'] == 0 and PATH_TEXT in c.paused['reason'], c.paused


def test_a_stranded_slot_on_a_disconnected_unit_stops_the_load_before_anything_moves(rig):
    c = _stopped_while_feeding_slot_1(rig)
    rig['unit'].disconnect()
    out = c.select_tool(0)
    assert not out.ok and PATH_TEXT in out.reason, out
    assert "ace0 is disconnected; reconnect it, then try again" in out.reason, out.reason
    assert "ACE A is disconnected; reconnect it, then try again" in shown(out.reason), shown(out.reason)
    assert 'by hand' not in out.reason and 'OPENACE' not in out.reason, out.reason
    assert rig['unit'].moves == []
    _assert_kept(rig)
    assert rig['loaded'].get('h0').evidence is Evidence.IN_TRANSIT      # no warning was given
    out = c.select_tool(0)                            # still disconnected: still refused, nothing moves
    assert not out.ok and 'reconnect it' in out.reason and rig['unit'].moves == []


def test_after_it_is_cleared_by_hand_and_recovered_the_load_goes_ahead(rig):
    c = _stopped_while_feeding_slot_1(rig)
    rig['unit']._present[1] = None
    assert not c.select_tool(0).ok
    report = c.recover('h0')                          # the person pulled it out past the hub
    assert rig['loaded'].get('h0').verified_empty, report
    assert c.resume() == 0
    out = c.select_tool(0)
    assert out.ok, out
    assert all(m[1] == 0 for m in rig['unit'].moves), rig['unit'].moves


def test_unload_withdraws_a_stranded_incoming_filament(rig):
    """OPENACE_UNLOAD clears the head: the incoming strand is brought to the sensor and pulled back
    clear of the hub, never recorded empty where it stands (review 2026-11-29, probe p3)."""
    c = _stopped_while_feeding_slot_1(rig)
    out = c.unload_head('h0')
    assert out.ok and 'already empty' not in out.reason, out
    moves = rig['unit'].moves
    assert moves and all(m[1] == 1 for m in moves), moves
    k = [m[0] for m in moves]
    assert 'retract' in k and k.index('retract') > 0, moves     # fed to the sensor, then pulled back
    assert rig['loaded'].get('h0').verified_empty
    rig['unit'].moves.clear()
    assert c.select_tool(0).ok
    assert all(m[1] == 0 for m in rig['unit'].moves), rig['unit'].moves


def test_unload_that_cannot_reach_the_strand_refuses_and_keeps_the_record(rig):
    c = _stopped_while_feeding_slot_1(rig)
    rig['unit']._present[1] = None
    out = c.unload_head('h0')
    assert not out.ok and PATH_TEXT in out.reason and BY_HAND in out.reason, out
    assert rig['unit'].moves == []
    _assert_kept(rig)


def test_recover_keeps_the_incoming_strand_on_record(rig):
    """Probe p4: RECOVER used to record the head empty; the next load then jammed."""
    c = _stopped_while_feeding_slot_1(rig)
    report = c.recover('h0')
    _assert_kept(rig)
    assert any('in the tube' in line and 'ace0:1' in line for line in report.applied), report
    out = c.select_tool(0)
    assert out.ok, out
    moves = rig['unit'].moves
    first_slot0 = next(i for i, m in enumerate(moves) if m[1] == 0)
    assert 'retract' in [m[0] for m in moves[:first_slot0] if m[1] == 1], moves


def test_a_hand_fed_tool_on_that_head_withdraws_the_strand_first(rig):
    """Probe p8: a hand-fed tool on the head was refused with advice (OPENACE_UNLOAD) that then
    erased the record. The strand is withdrawn as OPENACE_UNLOAD does, then the tool is selected."""
    from openace.model.loaded import FilamentIdentity
    c = _stopped_while_feeding_slot_1(rig)
    rig['default'].assign(9, Destination("h0"), rig['topo'])
    c.identities["h0"] = FilamentIdentity("PLA", "#101010", 210, 60)
    c.select_tool(9)
    moves = rig['unit'].moves
    k = [m[0] for m in moves if m[1] == 1]
    assert 'retract' in k and k.index('retract') > 0, moves
    assert rig['loaded'].get('h0').destination != D1, rig['loaded'].get('h0')


def test_a_hand_fed_tool_whose_strand_cannot_be_reached_is_refused_plainly(rig):
    from openace.model.loaded import FilamentIdentity
    c = _stopped_while_feeding_slot_1(rig)
    rig['unit']._present[1] = None
    rig['default'].assign(9, Destination("h0"), rig['topo'])
    c.identities["h0"] = FilamentIdentity("PLA", "#101010", 210, 60)
    out = c.select_tool(9)
    assert not out.ok and PATH_TEXT in out.reason, out
    assert rig['unit'].moves == []
    _assert_kept(rig)


def test_a_reseat_that_fails_names_the_slot_plainly(rig):
    c = _stopped_while_feeding_slot_1(rig)
    c._reseat_for_unload = lambda *a, **k: "feed to the head sensor failed"
    out = c.select_tool(0)
    assert not out.ok
    assert "filament from ace0:1 was left in the tube" in out.reason, out.reason
    assert "filament from A2 was left in the tube" in shown(out.reason), shown(out.reason)
    _assert_kept(rig) if rig['loaded'].get('h0').evidence is Evidence.IN_TRANSIT else None


def test_a_feed_that_meets_resistance_without_a_stranded_source_says_nothing_more(rig):
    from tests.coordinator.test_load_retry import _stalling
    c = rig['coord']
    c.config.load_attempts = 1
    _stalling(c, [70.0])
    out = c.select_tool(0)
    assert not out.ok and 'may still be in' not in out.reason, out.reason


# ----- second review (2026-11-29): one slot predicate, no recovery ceremony -----

def _slot_unknown(rig, slot):
    """The unit's presence for `slot` is not known yet (e.g. before the first status after a reconnect)."""
    import dataclasses
    unit = rig['unit']
    original = unit.snapshot

    def snap():
        s = original()
        slots = list(s.slots)
        slots[slot] = dataclasses.replace(slots[slot], present=None)
        return dataclasses.replace(s, slots=slots)
    unit.snapshot = snap
    return lambda: setattr(unit, 'snapshot', original)


def _reseated_then_loaded(rig):
    moves = rig['unit'].moves
    first_slot0 = next(i for i, m in enumerate(moves) if m[1] == 0)
    k = [m[0] for m in moves[:first_slot0] if m[1] == 1]
    assert k and k[0] == 'feed' and 'retract' in k, moves


def _unknown_then_known(rig, c):
    """Presence unknown: no "pull it back by hand" and no loop through RECOVER. The reseat is tried
    (its own feed gate waits for the slot reading), the strand stays on record, and once the unit
    reports the slot the next press reseats it and goes on (probe q2)."""
    undo = _slot_unknown(rig, 1)
    out = c.select_tool(0)
    if not out.ok:
        assert 'by hand' not in out.reason, out.reason
        _assert_kept(rig)
        c.recover('h0')
        _assert_kept(rig)
        undo()
        rig['unit'].moves.clear()
        out = c.select_tool(0)
    assert out.ok, out
    _reseated_then_loaded(rig)


def test_an_unknown_slot_reading_is_reseated_not_blocked(rig):
    """D1 (probe q2): presence None is not "no longer grips"."""
    _unknown_then_known(rig, _stopped_while_feeding_slot_1(rig))


def test_an_outgoing_strand_with_an_unknown_slot_reading_is_reseated(rig):
    import dataclasses
    c = _stopped_while_feeding_slot_1(rig)
    rig['loaded'].set('h0', dataclasses.replace(rig['loaded'].get('h0'), evidence=Evidence.IN_TRANSIT_OUT))
    _unknown_then_known(rig, c)


def test_recover_keeps_a_strand_whose_slot_reading_is_unknown(rig):
    c = _stopped_while_feeding_slot_1(rig)
    _slot_unknown(rig, 1)
    c.recover('h0')
    _assert_kept(rig)


def test_a_removed_unit_does_not_break_recover_and_counts_as_no_longer_gripping(rig):
    """D3 (probe q3): a stale record naming a unit openACE no longer has."""
    c = _stopped_while_feeding_slot_1(rig)
    saved = c.units.pop('ace0')
    try:
        out = c.unload_head('h0')
        assert not out.ok and PATH_TEXT in out.reason and BY_HAND in out.reason, out
        assert rig['unit'].moves == []
        c.recover('h0')                               # no KeyError; settles the head
        assert rig['loaded'].get('h0').verified_empty
    finally:
        c.units['ace0'] = saved


def test_a_slot_that_no_longer_feeds_this_head_counts_as_no_longer_gripping(rig):
    c = _stopped_while_feeding_slot_1(rig)
    real = c.topology.has_destination
    c.topology.has_destination = lambda d: d != D1 and real(d)
    out = c.unload_head('h0')
    assert not out.ok and PATH_TEXT in out.reason and BY_HAND in out.reason, out
    assert rig['unit'].moves == []


def test_outside_a_print_the_warning_is_given_once_and_the_next_press_goes_ahead(rig):
    """D4: no recovery ceremony. The first press warns before anything moves and records that it did
    (on disk, with the stranded record); the next press, with the head sensor still clear, is the
    person's confirmation: the head is recorded empty and the load goes ahead."""
    c = _stopped_while_feeding_slot_1(rig)
    rig['unit']._present[1] = None
    out = c.select_tool(0)
    assert not out.ok and BY_HAND in out.reason and rig['unit'].moves == []
    saved = rig['loaded'].persistable()['h0']
    assert saved.destination == D1 and saved.evidence is Evidence.STRANDED_WARNED, saved
    out = c.select_tool(0)
    assert out.ok, out
    assert rig['unit'].moves and all(m[1] == 0 for m in rig['unit'].moves), rig['unit'].moves


def test_outside_a_print_a_second_unload_records_the_head_empty(rig):
    c = _stopped_while_feeding_slot_1(rig)
    rig['unit']._present[1] = None
    assert not c.unload_head('h0').ok
    out = c.unload_head('h0')
    assert out.ok and 'already empty' in out.reason, out
    assert rig['loaded'].get('h0').verified_empty and rig['unit'].moves == []


def test_in_a_print_the_warning_says_press_resume(rig):
    c = _stopped_while_feeding_slot_1(rig)
    c.config.job_active = lambda: True
    rig['unit']._present[1] = None
    out = c.select_tool(0)
    assert not out.ok and PATH_TEXT in out.reason, out
    assert "Pull it back past the hub by hand, then press Resume" in out.reason, out.reason
    assert 'OPENACE' not in out.reason
    assert c.paused and c.paused['tool'] == 0


def test_withdrawing_a_strand_for_a_hand_fed_tool_does_not_turn_the_heater_off(rig):
    """D5 (probe q6): the withdrawal before a hand-fed tool is part of the selection, not a standalone
    unload: it does not end by cooling the head."""
    from openace.model.loaded import FilamentIdentity
    c = _stopped_while_feeding_slot_1(rig)
    rig['default'].assign(9, Destination("h0"), rig['topo'])
    c.identities["h0"] = FilamentIdentity("PLA", "#101010", 210, 60)
    n = len(rig['printer'].calls)
    c.select_tool(9)
    k = [m[0] for m in rig['unit'].moves if m[1] == 1]
    assert 'retract' in k, rig['unit'].moves                  # the strand was withdrawn
    cools = [x for x in rig['printer'].calls[n:] if x[0] == 'set_temp' and str(x[2]).endswith(':cool')]
    assert cools == [], cools
