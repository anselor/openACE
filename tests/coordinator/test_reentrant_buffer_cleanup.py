"""An in-flight owner stop is neither a second stop nor failed confirmation."""
import pytest
from tests.coordinator.test_buffer_assist import buffer,load
from openace.coordinator.assist_state import ASSIST_STOPPING,ASSIST_UNCERTAIN


@pytest.mark.parametrize('verdict',['confirmed','failed','raised'])
def test_parallel_batch_cleanup_leaves_result_to_original_stop(buffer,monkeypatch,verdict):
    c=buffer['coord'];c.config.print_active=lambda:True
    load(buffer)
    before=c.loaded.get('h0');owner=c.buffer_owners['h0'];original=c._confirmed_stop
    during=[]
    def stopping(*args,**kwargs):
        assert owner.state==ASSIST_STOPPING
        c.stop_buffers('parallel pause poll')
        during.append(c.loaded.get('h0'))
        if verdict=='raised':raise RuntimeError('stop confirmation raised')
        return original(*args,**kwargs) if verdict=='confirmed' else False
    monkeypatch.setattr(c,'_confirmed_stop',stopping)
    c.stop_buffers('original pause')
    assert during==[before]
    if verdict=='confirmed':
        assert c.loaded.get('h0')==before
        assert not c.buffer_owners and not any(c.stop_pending.values())
        assert not c.operation_manager.reservations.all()
    else:
        assert not c.loaded.get('h0').verified and c.loaded.get('h0').destination is not None   # RB-28: source kept
        assert c.buffer_owners['h0'] is owner and owner.state==ASSIST_UNCERTAIN
        assert c.stop_pending['ace0'] and c.operation_manager.reservations.all()


def test_shutdown_does_not_skip_an_already_stopping_owner(buffer,monkeypatch):
    c=buffer['coord'];c.config.print_active=lambda:True
    load(buffer)
    owner=c.buffer_owners['h0'];owner.state=ASSIST_STOPPING
    cancellations=[];original=buffer['unit'].cancel_pending
    def cancel(op):
        cancellations.append(op);return original(op)
    monkeypatch.setattr(buffer['unit'],'cancel_pending',cancel)
    c.stop_buffers('shutdown',uncertain=True)
    assert cancellations==[owner.owner_id]
    assert not c.loaded.get('h0').verified and c.loaded.get('h0').destination is not None   # RB-28: source kept
    assert c.buffer_owners['h0'] is owner and owner.state==ASSIST_UNCERTAIN
    assert c.stop_pending['ace0'] and c.operation_manager.reservations.all()


def test_explicit_second_stop_still_refuses_inflight_owner(buffer):
    c=buffer['coord'];c.config.print_active=lambda:True
    load(buffer)
    owner=c.buffer_owners['h0'];before=c.loaded.get('h0');owner.state=ASSIST_STOPPING
    assert c._stop_buffer('h0') is False
    assert c.loaded.get('h0')==before and c.buffer_owners['h0'] is owner
