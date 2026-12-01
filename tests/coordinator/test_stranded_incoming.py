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


# ----- RB-28 P3: a strand short of the head that no slot grips ----------------------------------------
def _lost(rig):
    c = _stopped_while_feeding_slot_1(rig)
    rig['unit'].remove(1)                                   # slot 1 no longer grips its strand
    return c


def test_p3_a_strand_nothing_grips_does_not_stop_the_load_and_asks_nothing(rig):
    c = _lost(rig)
    out = c.select_tool(0)
    assert out.ok, out
    load = rig['loaded'].get('h0')
    assert load.verified and load.destination == D0
    assert rig['loaded'].parked(D1) is None               # nothing grips it, so nothing will look for it


def test_p3_contact_in_the_tube_is_an_alert_with_where_it_stopped(rig):
    c = _lost(rig)
    rig['unit'].filament_reaches_head_at_mm.pop(0, None)    # something blocks the tube
    out = c.select_tool(0)
    assert not out.ok
    assert 'OPENACE_' not in out.reason and 'by hand' not in out.reason
    assert 'mm' in out.reason, out.reason


def test_p3_an_unload_of_a_head_whose_strand_nothing_grips_finds_it_empty(rig):
    c = _lost(rig)
    out = c.unload_head('h0')
    assert out.ok, out
    assert rig['loaded'].get('h0').verified_empty


def test_p3_a_disconnected_unit_still_waits_for_its_reconnect(rig):
    c = _stopped_while_feeding_slot_1(rig)
    rig['unit'].disconnect()
    out = c.select_tool(0)
    assert not out.ok and 'disconnected' in out.reason and 'reconnect' in out.reason


def _tube_with_lost_strand(rig, a_at):
    """RB-25 tube rig: A's incoming feed was cut short with its tip `a_at` mm out, and A's slot then
    lost it (reads empty): a loose strand in the shared path that nothing grips."""
    from tests.coordinator.test_slot_distances import tube_rig
    from openace.model.loaded import Evidence as E
    c, u, p, tube, store = tube_rig(rig)
    c.loaded.mark_in_transit('h0', D0, rig['identities']['ace0:0'])
    tube.pos[0] = a_at
    p.set_sensor('h0', False)
    u.remove(0)
    return c, u, tube


def test_p3_a_loose_strand_at_the_hub_is_met_by_a_probe_then_the_alert_with_no_re_pushes(rig):
    c, u, tube = _tube_with_lost_strand(rig, a_at=1300.0)          # past A's hub merge
    u.moves.clear()
    out = c.select_tool(1)
    assert not out.ok and out.stage == 'path', out
    assert 'something blocks head h0' in out.reason and 'OPENACE_' not in out.reason, out.reason
    feeds = [m[2] for m in u.moves if m[0] == 'feed' and m[1] == 1]
    assert feeds and max(feeds) <= 50, feeds                       # measured probe chunks, no 1200 mm edge feed
    assert tube.pos[1] < tube.hub_at[1], 'B backed off its hub'
    assert c.localize_status['result'] == 'contact'


def test_p3_with_the_path_clear_the_probe_arrives_and_the_load_goes_on(rig):
    c, u, tube = _tube_with_lost_strand(rig, a_at=900.0)           # behind A's hub merge
    out = c.select_tool(1)
    assert out.ok, out
    assert c.loaded.get('h0').destination == D1


def _probe_feeds_only(u, slot):
    """Every feed of `slot` was a measured probe chunk (<= 50 mm, named as a localization), never an
    edge feed of the normal load."""
    feeds = [m for m in u.moves if m[0] == 'feed' and m[1] == slot]
    return feeds and all(m[2] <= 50 and ':locate' in m[3] or 'locali' in m[3] for m in feeds), feeds


def test_p3_resume_with_nothing_changed_probes_again_and_never_edge_feeds(rig):
    c, u, tube = _tube_with_lost_strand(rig, a_at=1300.0)
    assert not c.select_tool(1).ok
    assert c.loaded.strand('h0') == D0
    u.moves.clear()
    c.resume()
    out = c.select_tool(1)                                         # the second press, nothing fixed
    assert not out.ok and out.stage == 'path' and 'something blocks' in out.reason, out
    feeds = [m[2] for m in u.moves if m[0] == 'feed' and m[1] == 1]
    assert feeds and max(feeds) <= 50, feeds
    assert c.localize_status['result'] == 'contact'
    assert c.loaded.strand('h0') == D0                            # still standing


def test_p3_the_marker_survives_a_restart_and_the_next_load_still_probes(rig):
    from openace.model.persistence import RuntimeState, from_document, to_document
    c, u, tube = _tube_with_lost_strand(rig, a_at=1300.0)
    assert not c.select_tool(1).ok
    doc = to_document(RuntimeState(strands=c.loaded.strand_records()))
    assert doc['strands'] == {'h0': {'unit': 'ace0', 'slot': 0}}
    restored = from_document(doc)
    c.loaded.restore_strands({})                                  # the restart loses the in-memory state...
    assert c.loaded.strand('h0') is None
    c.loaded.restore_strands(restored.strands)                    # ...and the saved marker brings it back
    u.moves.clear()
    c.resume()
    out = c.select_tool(1)
    assert not out.ok and out.stage == 'path', out
    feeds = [m[2] for m in u.moves if m[0] == 'feed' and m[1] == 1]
    assert feeds and max(feeds) <= 50, feeds


def test_p3_the_marker_clears_once_filament_reaches_the_head(rig):
    c, u, tube = _tube_with_lost_strand(rig, a_at=1300.0)
    assert not c.select_tool(1).ok
    tube.pos[0] = 900.0                                           # the person cleared the tube
    c.resume()
    out = c.select_tool(1)
    assert out.ok, out
    assert c.loaded.strand('h0') is None
    u.moves.clear()
    assert c.select_tool(0).ok is not None                        # later loads are ordinary again


def test_p3_a_marker_without_a_unit_says_a_loose_strand_may_be_in_the_tube(rig):
    c, u, tube = _tube_with_lost_strand(rig, a_at=1300.0)
    assert not c.select_tool(1).ok
    c.loaded.restore_strands({'h0': {'unit': '', 'slot': 0}})     # a malformed saved marker
    c.resume()
    out = c.select_tool(1)
    assert not out.ok and 'a loose strand may still be in it' in out.reason, out.reason
    assert ':0' not in out.reason


def test_p3_a_marker_that_cannot_be_saved_is_said_on_the_console(rig):
    c, u, tube = _tube_with_lost_strand(rig, a_at=1300.0)
    said = []
    c.config.console = said.append
    owner = c.loaded.on_change
    c.loaded.on_change = lambda head, load, interrupted=False: False   # every save fails
    c.select_tool(1)
    c.loaded.on_change = owner
    assert any('could not be saved' in line and 'head h0' in line for line in said), said
