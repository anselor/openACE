"""Endless spool: the print's map moves every tool on a spent slot to the slot that takes over."""
from openace.model.maps import JobMap
from openace.model.topology import Destination

A, B, C = Destination("h1", "ace0", 0), Destination("h1", "ace0", 1), Destination("h1", "ace0", 3)


def test_tools_on_the_old_destination_move_and_others_stay():
    job = JobMap({5: B}, {1: A, 2: B, 4: C})
    moved = job.with_substitution(B, C)
    assert moved.resolve(2) == C and moved.resolve(5) == C
    assert moved.resolve(1) == A and moved.resolve(4) == C
    assert job.resolve(2) == B and job.resolve(5) == B          # the original is untouched
