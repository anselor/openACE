"""A stop that lets the pull-back finish (owner, 2026-11-29: "Pause during swap, finishing a pullback
is acceptable. Feed probably should pause." and, for Stop, "same, finish.")."""
from openace.model.loaded import Evidence

STOP_TEXT = "The filament change was stopped. Press Resume to continue the print."
PAUSE_TEXT = "Paused during a filament change. Press Resume to finish the change and continue the print."


def loaded(rig):
    c = rig['coord']
    assert c.select_tool(0).ok
    rig['unit'].moves.clear()
    rig['printer'].retracts.clear()
    c.config.path_clear_mm['ace0:0'] = 125
    return c


def on_first(obj, name, action):
    """Run `action` once, the first time `obj.name` is called (before the call goes through)."""
    original = getattr(obj, name)
    seen = []

    def wrapped(*args, **kwargs):
        if not seen:
            seen.append(True)
            action()
        return original(*args, **kwargs)
    setattr(obj, name, wrapped)
    return seen


def kinds(rig):
    return [m[0] for m in rig['unit'].moves]


def retracts(rig):
    return [m[2] for m in rig['unit'].moves if m[0] == 'retract']


def test_a_stop_during_the_pull_back_lets_it_finish_and_nothing_is_fed(rig):
    c = loaded(rig)
    answers = []
    on_first(rig['unit'], 'retract', lambda: answers.append(c.request_stop('stop pressed', finish_unload=True)))
    out = c.select_tool(1)
    assert answers == [True]                               # held, not raised
    assert not out.ok and out.stage == 'stopped'
    assert retracts(rig) == [5, 125]                       # the whole pull-back, as an undisturbed change
    assert 'feed' not in kinds(rig)                        # nothing of the new filament moved
    load = rig['loaded'].get('h0')
    assert load.state == 'empty' and load.destination is None and load.verified_empty
    assert load.evidence == Evidence.TOOLHEAD_SENSOR
    assert c.paused['stage'] == 'stopped' and c.paused['reason'] == STOP_TEXT and c.paused['tool'] == 1
    assert not c.stop_deferred() and not c.has_aborting_operations() and not c.has_active_operations()
    assert c.unload_status['state'] == 'recipe_complete'


def test_the_record_after_the_stop_is_the_one_a_standalone_unload_leaves(rig, rig2):
    c = loaded(rig)
    on_first(rig['unit'], 'retract', lambda: c.request_stop('stop pressed', finish_unload=True))
    assert not c.select_tool(1).ok
    other = loaded(rig2)
    assert other.unload_head('h0').ok
    assert rig['loaded'].get('h0') == rig2['loaded'].get('h0')
    assert retracts(rig) == retracts(rig2)
    assert c.loaded_tool_for_head('h0') is None and other.loaded_tool_for_head('h0') is None


def test_a_pause_intent_words_the_record_as_a_pause(rig):
    c = loaded(rig)
    c.operator_stop = "pause"                              # what the Klipper layer sets for intent "pause"
    on_first(rig['unit'], 'retract', lambda: c.request_stop('pause pressed', finish_unload=True))
    out = c.select_tool(1)
    assert not out.ok and 'feed' not in kinds(rig) and retracts(rig) == [5, 125]
    assert rig['loaded'].get('h0').state == 'empty'
    assert c.paused['stage'] == 'stopped' and c.paused['reason'] == PAUSE_TEXT


def test_resume_after_the_stop_loads_the_new_filament_into_the_empty_head(rig):
    c = loaded(rig)
    on_first(rig['unit'], 'retract', lambda: c.request_stop('stop pressed', finish_unload=True))
    assert not c.select_tool(1).ok
    assert c.resume() == 1
    rig['unit'].moves.clear()
    out = c.select_tool(1)
    assert out.ok, out
    assert retracts(rig) == []                             # nothing left to pull back
    assert rig['loaded'].get('h0').destination.slot == 1


def test_a_second_request_stops_at_once(rig):
    c = loaded(rig)
    answers = []

    def insist():
        answers.append(c.request_stop('stop pressed', finish_unload=True))
        answers.append(c.request_stop('stop pressed again', finish_unload=True))
    on_first(rig['unit'], 'retract', insist)
    out = c.select_tool(1)
    assert answers == [True, False]
    assert not out.ok and out.stage == 'unload'
    assert 125 not in retracts(rig) and 'feed' not in kinds(rig)   # the pull-back did not run on
    assert rig['loaded'].get('h0').state != 'empty'        # today's record: the old filament in transit
    assert not c.stop_deferred()


def test_a_request_during_the_feed_is_immediate(rig):
    c = loaded(rig)
    answers = []
    on_first(rig['unit'], 'feed', lambda: answers.append(c.request_stop('stop pressed', finish_unload=True)))
    out = c.select_tool(1)
    assert answers == [False]
    assert not out.ok and out.stage != 'stopped'
    assert retracts(rig)[:2] == [5, 125]
    assert c.has_active_operations() is False and not c.stop_deferred()
    assert rig['loaded'].get('h0').state != 'loaded'


def test_a_request_before_the_unload_moves_filament_is_immediate(rig):
    c = loaded(rig)
    answers = []
    on_first(rig['printer'], 'park', lambda: answers.append(c.request_stop('stop pressed', finish_unload=True)))
    out = c.select_tool(1)
    assert answers == [False] and not out.ok
    assert retracts(rig) == [] and 'feed' not in kinds(rig)
    load = rig['loaded'].get('h0')
    assert load.state == 'loaded' and load.destination.slot == 0      # nothing moved, nothing re-recorded


def test_an_unload_that_fails_while_a_stop_is_held_ends_as_the_stop(rig):
    c = loaded(rig)
    c.config.unload_retries = 0
    real = rig['unit'].retract
    calls = []

    def retract(slot, mm, *args, **kwargs):
        if not calls:
            calls.append(c.request_stop('stop pressed', finish_unload=True))
        result = real(slot, mm, *args, **kwargs)
        if mm == 125:
            c.request_abort('unit fault')                  # an abort that did not ask to wait: immediate
        return result
    rig['unit'].retract = retract
    out = c.select_tool(1)
    assert calls == [True]
    assert not out.ok and out.stage == 'unload'
    assert 'feed' not in kinds(rig)
    assert c.paused['stage'] == 'stopped' and c.paused['reason'] == STOP_TEXT
    assert not c.stop_deferred() and getattr(c, '_deferred_stop', None) is None
    assert rig['loaded'].get('h0').state != 'empty'


def test_a_later_selection_is_not_stopped_by_an_old_request(rig):
    c = loaded(rig)
    on_first(rig['unit'], 'retract', lambda: c.request_stop('stop pressed', finish_unload=True))
    assert not c.select_tool(1).ok
    assert c.resume() == 1
    assert c.select_tool(1).ok
    rig['unit'].moves.clear()
    # a request while nothing runs is not kept for the next change either
    assert c.request_stop('late tap', finish_unload=True) is False
    out = c.select_tool(0)
    assert out.ok, out
    assert 'feed' in kinds(rig) and rig['loaded'].get('h0').destination.slot == 0
    assert getattr(c, 'paused', None) is None


def test_an_abort_that_did_not_ask_to_wait_is_immediate_during_the_unload(rig):
    c = loaded(rig)
    on_first(rig['unit'], 'retract', lambda: c.request_abort('operator'))
    out = c.select_tool(1)
    assert not out.ok and out.stage == 'unload'
    assert 125 not in retracts(rig) and 'feed' not in kinds(rig)
    assert rig['loaded'].get('h0').state != 'empty'
    # and request_stop without the option is that same abort
    c2 = rig['coord']
    assert c2.request_stop('nothing running') is False


def test_a_stop_during_a_standalone_unload_is_immediate(rig):
    c = loaded(rig)
    answers = []
    on_first(rig['unit'], 'retract', lambda: answers.append(c.request_stop('stop pressed', finish_unload=True)))
    out = c.unload_head('h0')
    assert answers == [False]
    assert not out.ok and 125 not in retracts(rig)


# --- independent review, 2026-11-29 ----------------------------------------------------------------

def test_a_held_stop_waits_for_one_pull_back_and_never_for_a_retry(rig):
    """The review ran a stuck inlet under a held stop: all four retries ran (each re-seating the
    filament FORWARD), and the person was told only "The filament change was stopped". A held stop
    now waits for one pull-back; if that fails by itself the fault is reported as a fault."""
    from tests.coordinator.test_unload_typed_outcomes import stuck_sensor
    c, u, p = stuck_sensor(rig, limit=200)
    reseats = []
    real = c._reseat_for_unload

    def reseat(*args):
        reseats.append(c.stop_deferred())
        return real(*args)
    c._reseat_for_unload = reseat
    answers = []
    on_first(p, 'retract', lambda: answers.append(c.request_stop('stop pressed', finish_unload=True)))
    out = c.select_tool(1)
    assert answers == [True]                                   # it was held
    assert not out.ok and reseats == []                        # and no retry, no forward re-seat
    assert not c.unload_status.get('retries')
    assert c.paused['stage'] == 'retained'                     # the real failure (P2's alert), not "stopped"
    assert 'stopped' not in c.paused['reason'].lower()
    assert c.operator_stop is False
    assert not c.stop_deferred()


def test_a_stop_during_the_forward_re_seat_of_a_stranded_filament_is_immediate(rig):
    """The window opens after `_reseat_stranded`: forward motion is never waited through."""
    c = loaded(rig)
    seen = {}
    real = c._reseat_stranded

    def stranded(*args):
        seen['held'] = c.request_stop('stop pressed', finish_unload=True)
        return real(*args)
    c._reseat_stranded = stranded
    out = c.select_tool(1)
    assert seen['held'] is False                               # not deferred: an ordinary abort
    assert not out.ok
    assert 'feed' not in kinds(rig)


def test_the_unload_phase_reads_done_after_a_stop_that_waited_for_it(rig):
    events = []
    c = loaded(rig)
    c.config.progress = lambda event, value: events.append((event, value))
    on_first(rig['printer'], 'retract', lambda: c.request_stop('stop pressed', finish_unload=True))
    out = c.select_tool(1)
    assert not out.ok and out.stage == 'stopped'
    assert ('phase_done', 'unload') in events
