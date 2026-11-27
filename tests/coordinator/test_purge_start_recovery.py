"""Codex (2026-09-20): an assist start that raised after the unit accepted it is still stopped, and
once the stop is confirmed the purge holds nothing recovery would have to release."""
from tests.conftest import rig
from tests.coordinator.test_buffer_assist import buffer,load
from openace.model.topology import Destination

def test_assist_start_exception_still_stops_accepted_assist(buffer):
    r=buffer;c=r['coord'];load(r)
    c.stop_buffers('idle')
    real=r['unit'].assist
    def assist(slot,on,op,*a,**kw):
        out=real(slot,on,op,*a,**kw)
        if on:raise RuntimeError('raised after accepted assist')
        return out
    r['unit'].assist=assist
    try:c.run_with_assist(Destination('h0','ace0',0),lambda:None)
    except RuntimeError:pass
    assert r['unit'].snapshot().slots[0].motion != 'assisting'

    r['printer'].verify_motion_stopped=lambda:(True,'')
    c.recover('h0')
    assert c.operation_manager.reservations.holder('printer:motion') is None, (
        c.operation_manager.recovery_obligations(), c.operation_manager.motion_hold_reasons())
