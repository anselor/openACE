"""A maintenance MM request bounds commanded travel, independently of encoder progress."""
import pytest
from tests.coordinator.test_adaptive_probe import ready, reverse


@pytest.mark.production_stall_moves
@pytest.mark.parametrize('requested,observed', [(1,0),(5,1),(10,0),(10,1),(50,0)])
def test_operator_retract_never_adds_motion_after_short_encoder_reading(rig,requested,observed):
    c,p,u,d=ready(rig)
    c.operation_manager.reservations.release('select-test')
    c.operation_manager.resolve('select-test')
    u.observed_reverse=reverse(requested,observed)
    before=len(u.moves);printer_before=list(p.calls)
    out=c.ace_retract('ace0',1,requested,confirm=True)
    moves=[m for m in u.moves[before:] if m[0]=='retract']
    assert [m[2] for m in moves]==[requested],out
    assert out['total_commanded_mm']==requested
    # RB-32: a reading that shows progress (1 mm of 5 or 10) answers as a short pull-back; zero still fails.
    # Either way no further motion is added.
    assert out['actual_mm']==observed and out['ok']==(observed>0)
    assert p.calls==printer_before
    assert not any(c.stop_pending.values()) and not c.operation_manager.reservations.all()
