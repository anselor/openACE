import pytest
from tests.coordinator.test_qualify import positioned, stage, cleaned_reverse


def pending(rig, monkeypatch):
    positioned(rig)
    unit, p = rig['unit'], rig['printer']
    real = unit.feed
    def feed(*a):
        result = real(*a)
        p.set_temp('h0', 205, 'external')
        return result
    monkeypatch.setattr(unit, 'feed', feed)
    out = stage(rig, 'pair', mm=3)
    assert not out.ok and out.state == 'pair_pending', out
    monkeypatch.setattr(unit, 'feed', real)
    return rig['coord']


def test_resume_only_pending_extruder_and_keeps_completed_ace(rig, monkeypatch):
    c = pending(rig, monkeypatch)
    moves = list(rig['unit'].moves)
    assert c.qualification_status()['pending_half']['mm'] == 3
    assert not stage(rig, 'resume').ok
    assert rig['unit'].moves == moves
    rig['printer']._temps['h0'][:] = [210, 210]
    out = stage(rig, 'resume')
    assert out.ok and out.state == 'paired', out
    assert rig['unit'].moves == moves
    assert [x[1] for x in rig['printer'].extrudes] == [3]
    assert not stage(rig, 'resume').ok
    assert c.qualification_status()['pending_half'] is None


@pytest.mark.parametrize('escape', ['stop', 'abort'])
def test_escape_discards_resume_but_not_ace_account(rig, monkeypatch, escape):
    c = pending(rig, monkeypatch)
    used = c.current_trial().ace_positioning_mm
    assert stage(rig, escape).ok
    assert c.current_trial().pending_half is None
    assert c.current_trial().ace_positioning_mm == used
    assert not stage(rig, 'resume').ok


@pytest.mark.parametrize('change', ['session', 'mount', 'park', 'barrier', 'print'])
def test_pending_nonthermal_changes_stop_without_extruder(rig, monkeypatch, change):
    c = pending(rig, monkeypatch)
    p = rig['printer']
    if change == 'session':
        rig['unit'].disconnect()
    elif change == 'mount':
        p.mounted_override['h0'] = False
    elif change == 'park':
        p.at_park_result = (False, 'moved')
    elif change == 'barrier':
        p.settle_result = (False, 'unknown')
    else:
        c.qualification_guard = lambda: 'print active'
    out = stage(rig, 'resume')
    assert not out.ok and out.state == 'stopped', out
    assert not p.extrudes
    assert c.current_trial().pending_half is None


def test_d17_more_works_with_idle_heater_target_zero(rig):
    cleaned_reverse(rig)
    rig['printer']._temps['h0'][:] = [25, 0]
    out = stage(rig, 'unload_more', mm=50)
    assert out.ok, out
    assert rig['printer']._temps['h0'] == [25, 0]
