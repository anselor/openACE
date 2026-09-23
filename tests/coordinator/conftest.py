

import pytest as _pytest


@_pytest.fixture(autouse=True)
def _two_stall_moves_for_legacy_fixtures(request):
    """The production stall threshold is MotionProgress.STALL_MOVES (5: worn filament sections
    need several attempts). The emulator fixtures in this directory script exactly two
    no-progress observations, so they run with a threshold of 2 unless a test opts out with
    the `production_stall_moves` marker."""
    from openace.coordinator.edge_feed import MotionProgress
    if request.node.get_closest_marker("production_stall_moves"):
        yield
        return
    saved = MotionProgress.STALL_MOVES
    MotionProgress.STALL_MOVES = 2
    try:
        yield
    finally:
        MotionProgress.STALL_MOVES = saved
