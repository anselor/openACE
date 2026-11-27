"""Reproductions from the partner's review round 4 (Codex, 2026-09-16), kept as they were written.

Three findings, each reduced to the smallest failing case:

  * an abort left every later waiter cancelled, so recovery could never confirm a stop (R37);
  * an abort delivered during the purge barrier did not stop the wipe that followed it (R38);
  * an identity observation wrote a document built from defaults over a CORRUPT stored one (R40).

They are carried here under the partner's names and in the partner's shape rather than rewritten, so
the regressions stay recognisably theirs.
"""
import pytest
from tests.klipper.test_full_extra import rig
from tests.klipper.fake_klippy import FakeCommandError

def test_review_recovery_after_abort_can_confirm_a_stop(rig):
    r=rig();r.setup_map();c=r.obj.coordinator
    c.request_abort('previous operation aborted')
    c._mark_stop_pending('ace0')
    r.run('OPENACE_RECOVER')
    assert not c.stop_pending['ace0']

def test_review_abort_during_purge_barrier_does_not_wipe(rig):
    r=rig();r.setup_map();p=r.printer
    th=p.lookup_object('toolhead');old=th.wait_moves;fired=[]
    def wait():
        old()
        if p.lookup_object('gcode_macro _OPENACE_ZRU_PURGE').calls and not fired:
            fired.append(True);r.obj.abort_operation('abort during purge')
    th.wait_moves=wait
    with pytest.raises(FakeCommandError):r.run('OPENACE_SELECT TOOL=0')
    assert fired
    assert not p.lookup_object('gcode_macro WIPE_NOZZLE').calls

def test_review_corrupt_identity_observation_does_not_persist_defaults(rig):
    r=rig();r.obj.persistence='corrupt';r.obj.store.document_status='corrupt'
    r.obj.store.unit_identities={}
    writes=[];r.obj._persist_candidate=lambda *args:writes.append(args)
    r.obj._unit_ready('ace0',True,'')
    assert not writes
