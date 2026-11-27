"""Reproduce lifecycle polling inside a public pause's real assist-stop path."""
from tests.klipper.test_full_extra import rig
from tests.klipper.test_wm_staged_resume_operational import actual_wm_resume


def test_confirmed_pause_stop_keeps_verified_source_through_lifecycle_poll(rig,tmp_path,monkeypatch):
    r,pr,gcode,native,events=actual_wm_resume(rig,tmp_path)
    r.run('RESUME')
    assert not pr.is_paused and r.obj.store.loaded.get('h0').verified
    before=r.obj.store.loaded.get('h0')
    unit=r.obj.coordinator.units['ace0'];original=unit.assist;reconciled=[]
    def assist(slot,on,op,*args,**kw):
        result=original(slot,on,op,*args,**kw)
        if not on and not reconciled:
            reconciled.append(True)
            # SD work observes native suspension during this yielding stop.
            r.printer.lookup_object('print_stats').note_pause()
            r.obj.lifecycle._reconcile_print_state()
        return result
    monkeypatch.setattr(unit,'assist',assist)
    r.obj.pause_print(gcode.create_gcode_command('PAUSE','PAUSE',{}),'ordinary-pause-reproduction')
    assert reconciled and pr.is_paused
    assert not r.obj.coordinator.buffer_owners and not any(r.obj.coordinator.stop_pending.values())
    assert r.obj.store.loaded.get('h0')==before
    r.run('RESUME')
    assert not pr.is_paused and r.obj.resume_transaction.pending is None
    assert r.obj.store.loaded.get('h0').destination==before.destination
    assert r.obj.store.loaded.get('h0').verified
    r.printer.lookup_object('virtual_sdcard').run_sd_line(gcode,'G1 X7 Y8')
    assert r.printer.lookup_object('gcode_move').gcode_position[:2]==[7.,8.]
