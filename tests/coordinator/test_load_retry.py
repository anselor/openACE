"""Every feeding error: pull back and retry up to load_attempts, then pause (operator, 2026-09-28)."""
from openace.model.loaded import Evidence
from openace.model.topology import Destination


def test_a_failed_purge_is_pulled_back_and_retried_then_loads(rig):
    coord, printer = rig["coord"], rig["printer"]
    coord.config.load_attempts = 3
    printer.fail_next("finish_load", reason="purge failed")
    out = coord.select_tool(0)
    assert out.ok, out
    methods = [m for m, _h, _o in printer.calls]
    assert methods.count("finish_load") == 2                 # the failed one and the retry
    assert "unload_prep" in methods                          # the pull-back between them
    load = coord.loaded.get("h0")
    assert load.state == "loaded" and load.verified
    assert "attempt 2 of 3" in coord.last_note
    assert not getattr(coord, "paused", None)


def test_attempts_exhausted_pauses_and_keeps_the_source(rig):
    coord, printer = rig["coord"], rig["printer"]
    coord.config.load_attempts = 2
    real = printer.finish_load
    def always_fails(*args, **kwargs):
        printer.fail_next("finish_load", reason="purge failed")
        return real(*args, **kwargs)
    printer.finish_load = always_fails
    out = coord.select_tool(0)
    assert not out.ok and out.stage == "finish_load" and "attempt 2 of 2" in out.reason, out
    assert coord.paused and coord.paused["tool"] == 0
    load = coord.loaded.get("h0")
    assert load.evidence is Evidence.IN_TRANSIT and load.destination.slot == 0


def test_one_attempt_does_not_retry(rig):
    coord, printer = rig["coord"], rig["printer"]
    assert coord.config.load_attempts == 1
    printer.fail_next("finish_load", reason="purge failed")
    out = coord.select_tool(0)
    assert not out.ok
    assert [m for m, _h, _o in printer.calls].count("finish_load") == 1


def test_a_short_purge_is_not_judged_starved():
    from openace.coordinator.load_verification import LoadVerification, VERIFY_FAILED
    from openace.coordinator.select import Coordinator
    short = LoadVerification(1, 5, VERIFY_FAILED, extruded_mm=15.0, required_mm=4.5, ace_lower_bound_mm=0.0)
    full = LoadVerification(1, 5, VERIFY_FAILED, extruded_mm=100.0, required_mm=30.0, ace_lower_bound_mm=0.0)
    assert Coordinator._purge_starved(None, short) == ""
    assert "30 mm" in Coordinator._purge_starved(None, full)


def _stalling(coord, distances):
    """Make every load attempt stall in the feed at the next of `distances` (mm from the unit)."""
    from openace.coordinator.select import _LoadFailure
    calls = []

    def attempt(tool, d, ident, old, load_temp, op, unit, adaptive_sources, n, alt=0):
        mm = distances[min(len(calls), len(distances) - 1)]
        calls.append(mm)
        coord.adaptive_status = {"state": "failed", "attempts": [{"source": str(d), "probe": {"travel_mm": mm}}]}
        return _LoadFailure("feed", "met resistance", pause="feed")
    coord._load_attempt = attempt
    coord._pull_back_for_retry = lambda *a, **k: ""
    return calls


def test_a_stalled_feed_says_where_it_stopped_and_still_uses_every_attempt(rig):
    """Live 2026-11-27: five attempts all stopped ~70 mm out, against a broken piece in the hub. The
    distance is reported; the attempts are not cut short (owner: a later try can succeed)."""
    coord = rig["coord"]
    coord.config.load_attempts = 5
    calls = _stalling(coord, [70.0, 68.0, 71.0, 69.0, 70.0])
    out = coord.select_tool(0)
    assert not out.ok and len(calls) == 5, (out, calls)
    assert "about 70 mm from the unit" in out.reason and "broken piece" in out.reason and coord.paused


def test_a_load_that_misses_at_the_head_retries_from_the_alternate_positions_and_returns(rig):
    """Owner, 2026-11-27: after a failed load at the head, try again with the head at the centre of
    the right side, then at the centre of the front; always back at the purge position for the purge."""
    coord, printer = rig["coord"], rig["printer"]
    coord.config.load_attempts = 4
    printer.feed_position_count = 2
    seen, real = [], printer.feed_position
    printer.feed_position = lambda head, index, op_id: (seen.append(index), real(head, index, op_id))[1]
    attempts = []
    original = coord._arrive_and_capture

    def arrive(unit, d, old, caps, load_temp, op, adaptive_sources):
        from openace.coordinator.select import _LoadFailure
        attempts.append(list(seen))
        if len(attempts) < 3:
            return _LoadFailure("capture", "the extruder did not take the filament")
        return original(unit, d, old, caps, load_temp, op, adaptive_sources)
    coord._arrive_and_capture = arrive
    coord._pull_back_for_retry = lambda *a, **k: ""
    out = coord.select_tool(0)
    assert out.ok, out
    # attempt 1 at the purge position; attempt 2 at position 1 and back; attempt 3 at position 2 and back
    assert attempts == [[], [1], [1, 0, 2]] and seen == [1, 0, 2, 0]
    methods = [m for m, _h, _o in printer.calls]
    assert methods.index("finish_load") > len(methods) - 1 - methods[::-1].index("feed_position")


def test_no_alternate_positions_means_retries_stay_at_the_purge_position(rig):
    coord, printer = rig["coord"], rig["printer"]
    coord.config.load_attempts = 3
    from openace.coordinator.select import _LoadFailure
    calls = []
    coord._arrive_and_capture = lambda *a: (calls.append(1), _LoadFailure("capture", "no grip"))[1]
    coord._pull_back_for_retry = lambda *a, **k: ""
    out = coord.select_tool(0)
    assert not out.ok and len(calls) == 3
    assert "feed_position" not in [m for m, _h, _o in printer.calls]


def test_every_failed_feed_moves_on_round_the_alternate_positions(rig):
    """Owner, 2026-11-29: B1 into Head 4 (no learned route) stalled with the filament in the head and
    the tube at an angle; no attempt moved the head. Every feeding error takes the next position."""
    coord, printer = rig["coord"], rig["printer"]
    coord.config.load_attempts = 3
    printer.feed_position_count = 2
    _stalling(coord, [70.0, 70.0, 70.0])
    alts, stub = [], coord._load_attempt
    coord._load_attempt = lambda *a, alt=0: (alts.append(alt), stub(*a, alt=alt))[1]
    assert not coord.select_tool(0).ok
    assert alts == [0, 1, 2], alts           # purge position, then each alternate in turn


def test_a_load_lost_at_the_head_is_pulled_back_before_the_retry_even_with_a_clear_sensor(rig):
    """Live 2026-11-27: the attempt reached the head, the sensor then read clear, and the retry fed
    from where the filament stood, 1.5 m out, straight into the head."""
    from openace.coordinator.select import _LoadFailure
    coord, printer = rig["coord"], rig["printer"]
    coord.config.load_attempts = 2
    printer.feed_position_count = 2
    pulled, calls = [], []
    coord._load_pull_back = lambda d, op, serial, forward, frozen: (pulled.append(round(forward)), (serial, ""))[1]

    def attempt(tool, d, ident, old, load_temp, op, unit, adaptive_sources, n, alt=0):
        calls.append(alt)
        coord.adaptive_status = {"state": "arrived", "attempts": [{"source": str(d), "probe": {"travel_mm": 1400.0}},
                                                                  {"source": str(d), "probe": {"travel_mm": 150.0}}]}
        printer.set_sensor(d.head, False)
        return _LoadFailure("finish_load", "head h0: inlet sensor reads clear, so continuity is not established")
    coord._load_attempt = attempt
    assert not coord.select_tool(0).ok
    assert pulled and pulled[0] >= 1550                       # what was fed, plus the capture's feed
    assert calls == [0, 1]                                    # and the retry used the first alternate position


def test_the_retry_pull_back_uses_the_learned_route_when_the_head_was_empty(rig):
    """Live 2026-11-27: a load into an empty head carries no hub candidates, and the pull-back before
    the retry then had no distance: "path_clear_mm must be measured"."""
    coord, printer = rig["coord"], rig["printer"]
    coord.config.load_attempts = 3
    key = "ace0:0"
    coord.config.path_clear_mm.pop(key, None)                 # nothing configured ...
    coord.config.read_learned_path = lambda d, fingerprint: 125.0   # ... but the route was learned
    printer.fail_next("finish_load", reason="purge failed")
    out = coord.select_tool(0)
    assert out.ok, out
    assert "attempt 2 of 3" in coord.last_note


def test_a_pull_back_two_millimetres_short_is_complete(rig):
    """Live 2026-11-27: "could not be pulled all the way back (1517 of 1519 mm)" ended a load."""
    coord = rig["coord"]
    d = coord.loaded.get("h0").destination or __import__("openace.model.topology", fromlist=["Destination"]).Destination("h0", "ace0", 0)
    coord._overfeed_retract = lambda d, op, serial, fed, frozen, command_limit=None: {
        "reason": "catch-up budget exhausted", "withdrawn_mm": 1517.0, "remaining_mm": 2.0, "command_count": 3}
    assert coord._load_pull_back(d, "op", 0, 1519.0, None)[1] == ""
    coord._overfeed_retract = lambda d, op, serial, fed, frozen, command_limit=None: {
        "reason": "no progress", "withdrawn_mm": 400.0, "remaining_mm": 1119.0, "command_count": 3}
    assert "could not be pulled all the way back" in str(coord._load_pull_back(d, "op", 0, 1519.0, None)[1])


def test_feeds_that_miss_at_the_head_go_round_one_lap_without_coming_home_in_between(rig):
    """Owner, 2026-11-27 ("Why did you go on a circle?"): the tries are along the way -- purge
    position, right side, front, and only then home. Going home between two feeds meant a full
    second lap past the docked heads."""
    from openace.coordinator.select import _LoadFailure
    coord, printer = rig["coord"], rig["printer"]
    coord.config.load_attempts = 3
    printer.feed_position_count = 2
    seen, real = [], printer.feed_position
    printer.feed_position = lambda head, index, op_id: (seen.append(index), real(head, index, op_id))[1]
    at = []

    def arrive(unit, d, old, caps, load_temp, op, adaptive_sources):
        at.append(list(seen))
        coord.adaptive_status = {"state": "failed", "attempts": [{"source": str(d), "probe": {"travel_mm": 125.0}}]}
        return _LoadFailure("feed", "met resistance", pause="feed")
    coord._arrive_and_capture = arrive
    coord._pull_back_for_retry = lambda *a, **k: ""
    coord.config.read_learned_path = lambda d, fingerprint: 125.0
    assert not coord.select_tool(0).ok
    assert at == [[], [1], [1, 2]]             # no trip home between the attempts
    assert seen == [1, 2, 0]                   # and home once the attempts are spent


def test_a_fourth_miss_is_fed_from_the_purge_position_again(rig):
    coord, printer = rig["coord"], rig["printer"]
    printer.feed_position_count = 2
    assert [coord._alternate_feed_position(Destination("h0", "ace0", 0), n) for n in range(6)] == [0, 1, 2, 0, 1, 2]


def test_a_long_pull_back_stops_short_of_everything_and_is_not_chased(rig):
    """Live 2026-11-27: the ACE under-reads reverse travel, so pulling back "all" 1956 mm by its own
    count, then chasing the last 155 mm, drew slot 4's filament out of the unit on the second attempt."""
    coord = rig["coord"]
    d = Destination("h0", "ace0", 0)
    asked = []

    def pull(dd, op, serial, mm, frozen, command_limit=None):
        asked.append(mm)
        return {"reason": "", "withdrawn_mm": float(mm), "remaining_mm": 0.0, "command_count": 1}
    coord._overfeed_retract = pull
    assert coord._load_pull_back(d, "op", 0, 1956.0, None)[1] == ""
    assert asked == [1858.0]                              # 95 %, one request, nothing after it
    assert coord._load_pull_back(d, "op", 0, 120.0, None)[1] == "" and asked[-1] == 120.0   # short moves in full
    # and the retry does not go back for the share left on purpose
    coord.adaptive_status = {"attempts": [{"probe": {"travel_mm": 1956.0}}, {"overfeed_retract": {"actual_mm": 1801.0}}]}
    rig["printer"].set_sensor("h0", False)
    del asked[:]
    assert coord._pull_back_for_retry(d, None, 0, "op", [], "feed") == "" and asked == []


def test_a_capture_failure_is_pulled_back_and_retried_like_any_other_load_failure(rig):
    """Refusal audit 2026-11-28: `_capture` closed the operation on failure, so the capture stage
    never got its retries (owner's rule: every feeding error pulls back and retries, then pauses)."""
    coord, printer = rig["coord"], rig["printer"]
    coord.config.load_attempts = 3
    printer.fail_next("extrude", reason="extruder did not turn")
    out = coord.select_tool(0)
    assert out.ok, out
    assert "attempt 2 of 3" in coord.last_note


def test_a_retry_pull_back_never_uses_an_earlier_attempts_distances(rig):
    """Refusal audit 2026-11-28 (missing limit, the slot 4 class): the feed record was never reset,
    so an attempt that failed before it fed anything was "pulled back" by the previous attempt's
    1.4 m, on a filament that was already home."""
    coord = rig["coord"]
    d = Destination("h0", "ace0", 0)
    asked = []
    coord._overfeed_retract = lambda dd, op, serial, mm, frozen, command_limit=None: (
        asked.append(mm), {"reason": "", "withdrawn_mm": float(mm), "remaining_mm": 0.0, "command_count": 1})[1]
    rig["printer"].set_sensor("h0", False)
    coord.adaptive_status = {"attempts": [{"source": str(d), "probe": {"travel_mm": 1400.0}}]}
    assert coord._pull_back_for_retry(d, None, 0, "op", [], "feed") == "" and asked == [1330.0]
    # the next attempt fails before feeding: nothing new on record, so nothing is pulled
    del asked[:]
    assert coord._pull_back_for_retry(d, None, 0, "op", [], "feed") == "" and asked == []
    # another source's feed is not this source's to pull back
    other = Destination("h0", "ace0", 1)
    coord.adaptive_status = {"attempts": [{"source": str(other), "probe": {"travel_mm": 900.0}}]}
    assert coord._pull_back_for_retry(d, None, 0, "op", [], "feed") == "" and asked == []
    # and a fresh feed after the mark is seen again
    coord.adaptive_status = {"attempts": [{"source": str(d), "probe": {"travel_mm": 500.0}}]}
    assert coord._pull_back_for_retry(d, None, 0, "op", [], "feed") == "" and asked == [475.0]


def test_a_pull_back_that_does_not_complete_does_not_end_the_remaining_attempts(rig):
    """Refusal audit 2026-11-28: with the head reading clear the filament is short of the head, and
    the next attempt feeds it to the sensor from wherever it stands."""
    coord, printer = rig["coord"], rig["printer"]
    coord.config.load_attempts = 3
    calls = []
    real = coord._pull_back_for_retry
    coord._pull_back_for_retry = lambda *a, **k: (calls.append(1), "could not be pulled all the way back")[1]
    printer.fail_next("finish_load", reason="purge failed")
    printer.set_sensor_after_failure = None
    original = coord._load_attempt

    def attempt(tool, d, ident, old, load_temp, op, unit, adaptive_sources, n, alt=0):
        result = original(tool, d, ident, old, load_temp, op, unit, adaptive_sources, n, alt)
        if n == 1:
            printer.set_sensor(d.head, False)          # the failed attempt left the head clear
        return result
    coord._load_attempt = attempt
    out = coord.select_tool(0)
    assert out.ok, out
    assert calls == [1] and "attempt 2 of 3" in coord.last_note
