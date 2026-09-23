from tests.emulator.clock import FakeClock


def test_nested_advance_does_not_move_time_backwards():
    """Item 7: a callback that itself calls advance() (e.g. a chained scheduled action) can move
    time forward past the outer call's target. The outer call must not then set self._t = target,
    which would move time BACKWARDS relative to what the nested call already reached."""
    clock = FakeClock()
    late_fired = []
    clock.schedule(3.5, lambda: late_fired.append(clock.now()))

    def chained():
        clock.advance(3.0)   # fires the t=3.5 callback and lands the clock at t=4.0

    clock.schedule(1.0, chained)
    clock.advance(2.0)       # from t=0: outer target is t=2.0, well short of where chained() lands it

    assert clock.now() == 4.0
    assert late_fired == [3.5]   # fired exactly once, at its scheduled time
