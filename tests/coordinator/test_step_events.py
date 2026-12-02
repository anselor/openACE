"""UX-11 review 2026-12-02: no step text outlives the motion it described."""
from tests.coordinator.test_hub_stall_check import blocked_tube
from tests.coordinator.test_slot_distances import A, B, seed


def events_of(c):
    events = []
    c.config.progress = lambda event, value: events.append((event, value))
    return events


def after(events, marker):
    i = events.index(marker)
    return events[i + 1:]


def test_after_moving_to_another_feed_position_the_step_is_the_feed_again(rig):
    from openace.coordinator.select import _LoadFailure
    coord, printer = rig["coord"], rig["printer"]
    coord.config.load_attempts = 2
    printer.feed_position_count = 1
    seen = []
    original = coord._arrive_and_capture

    def arrive(*args):
        seen.append(1)
        if len(seen) == 1:
            return _LoadFailure("capture", "no grip")
        return original(*args)
    coord._arrive_and_capture = arrive
    coord._pull_back_for_retry = lambda *a, **k: ""
    events = events_of(coord)
    assert coord.select_tool(0).ok
    rest = after(events, ("detail", "reposition"))
    assert rest[0] == ("step", ("feed", None)), rest[:3]


def test_after_a_short_re_push_the_step_is_the_feed_again(rig, monkeypatch):
    from tests.coordinator.test_assist_nudge import STALL, _rig, nudge_result
    c, d, probes, calls = _rig(rig, monkeypatch, nudge_result(False, 0.0, [1, 2], True, 'no-progress', STALL))
    steps = iter([(1400.0, False), (0.0, False), (62.0, True)])

    def probe(dd, op, serial, time_s, frozen, **kw):
        mm, arrived = next(steps)
        return {'reason': '', 'travel_mm': mm, 'arrived': arrived, 'contact': not arrived and mm < 5}
    c._adaptive_assist_probe = probe
    c._overfeed_retract = lambda dd, op, serial, mm, frozen, command_limit=None: {
        'reason': '', 'withdrawn_mm': float(mm), 'remaining_mm': 0.0, 'command_count': 1}
    events = events_of(c)
    assert c._assist_load(d, 'load', retries=0) == ''
    assert after(events, ("detail", "repush"))[0] == ("step", ("feed", None)), events


def test_the_retry_pull_backs_heat_wait_says_heating(rig):
    coord, printer = rig["coord"], rig["printer"]
    coord.config.load_attempts = 2
    printer.fail_next("finish_load", reason="purge failed")
    events = events_of(coord)
    assert coord.select_tool(0).ok
    rest = after(events, ("detail", "pull_back"))
    assert ("step", ("heat", None)) in rest[:2], rest[:4]


def test_each_hub_check_probe_names_the_slot_it_checks(rig):
    c, u, p, tube, store = blocked_tube(rig)
    seed(c, store, A, hub=1200, head=1650)
    seed(c, store, B, hub=950, head=1400)
    tube.pos[1] = 1100.0
    events = events_of(c)
    assert c.select_tool(0).ok
    rest = after(events, ("detail", "hub_check"))
    assert ("step", ("hub_check", "ace0:1")) in rest, rest[:6]
