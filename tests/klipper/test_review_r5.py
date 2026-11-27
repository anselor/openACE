"""Reproductions from the partner's review round 5 (Codex, 2026-09-16), kept as they were written.

  * an abort could not end a thermal wait, so a cancel took up to `heat_timeout_s` to be noticed (R45);
  * cancelling an operation left its queued `op:feed` request in the transport queue, because the
    driver matched the operation token against the sub-op id it had been handed (R46).

Carried under the partner's names and in the partner's shape, so the regressions stay theirs.
"""
from tests.klipper.test_full_extra import rig

def test_review_abort_interrupts_thermal_readiness(rig):
    r=rig();r.setup_map();c=r.obj.coordinator;reactor=r.printer.get_reactor()
    heater=r.printer.lookup_object('extruder').get_heater()
    heater.get_status=lambda t:{'temperature':25.,'target':210.,'power':0.}
    c.config.heat_timeout_s=1.
    c.operation_manager.ensure('op','h0')
    start=reactor.monotonic()
    def abort(t):
        c.request_abort('stop during heating');return reactor.NEVER
    reactor.register_timer(abort,start+.1)
    assert not c.motion_executor.heater_ready('h0',210.,'op:heat', c.config.heat_timeout_s, c.config.ready_band_c).ok
    assert reactor.monotonic()-start < .5

def test_review_abort_cancels_real_suboperation_request(rig):
    import threading
    from openace.transport.session import SerialSession,_Worker
    from openace.protocol.v2 import V2Framing
    from openace.drivers.ace2 import Ace2Driver
    r=rig();r.setup_map();c=r.obj.coordinator
    session=SerialSession('ace0',V2Framing(),lambda:None,lambda cb:None)
    session._session=1;session._connected=True
    session._worker=_Worker(1,wake=threading.Event(),stop=threading.Event())
    driver=Ace2Driver('ace0',session);driver._connected=True;driver._present[0]=True
    assert driver.feed(0,50,5,'op:feed').ok
    c.units={'ace0':driver};c.operation_manager.ensure('op','h0');c.operation_manager.track_slot('op','ace0',0)
    c.request_abort('stop now')
    assert session.queued()==0
