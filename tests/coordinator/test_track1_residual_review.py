"""Independent residual-gap review of track1 06e6fa1."""
from openace.model.topology import Destination
from tests.drivers.test_ace2_driver import rig as ace2_rig  # noqa: F401


def test_interrupted_unattributed_manual_head_cannot_promote_presence(rig):
    c, p, loaded = rig['coord'], rig['printer'], rig['loaded']
    d = Destination('h0')
    rig['default'].assign(5, d, rig['topo'])
    rig['identities']['h0'] = rig['identities']['ace0:0']
    loaded.mark_unknown('h0', interrupted=True)
    assert loaded.get('h0').destination is None
    p.set_sensor('h0', True)
    out = c.select_tool(5)
    assert not out.ok, out
    assert not loaded.get('h0').verified


def test_ace2_external_same_slot_stop_invalidates_owned_exemption(rig, ace2_rig):
    made = ace2_rig()
    assert made.open().ok
    driver = made.driver
    ex = rig['coord'].motion_executor
    own = ex.begin_stop(driver, 0, 'select-7:rollback:edge-stop')
    assert own.accepted
    assert ex.owned_stop_slots(driver, 'select-7') == {0}
    assert driver.stop(0, 'other-operation:stop').ok
    assert 0 in driver.stop_obligations()
    assert ex.owned_stop_slots(driver, 'select-7') == set()
    ex.cancel_stop(own)


def test_failed_ace_purge_cannot_be_relabelled_by_a_manual_tool(rig):
    c, p, loaded = rig['coord'], rig['printer'], rig['loaded']
    rig['default'].assign(5, Destination('h0'), rig['topo'])
    rig['identities']['h0'] = rig['identities']['ace0:0']
    p.fail_next('finish_load', reason='purge failed')
    failed = c.select_tool(0)
    assert not failed.ok and failed.stage == 'finish_load', failed
    # The failed change keeps naming the only source that can be in the head (2026-11-26).
    assert loaded.is_held_unknown('h0') and loaded.get('h0').destination == Destination('h0', 'ace0', 0)
    assert loaded.get('h0').evidence.value == 'in_transit'
    c.recover('h0')
    out = c.select_tool(5)
    assert not out.ok, out
    # RB-28 P4: the ACE filament is unloaded first; it is never recorded as hand-fed.
    assert not (loaded.get('h0').verified and loaded.get('h0').destination == Destination('h0'))
