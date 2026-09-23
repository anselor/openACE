"""Reproductions from the partner's review of the D1/D2 hardware fixes (Codex, 2026-09-17).

Three findings against `a93b9da..59cca1f`, each reduced to the smallest failing case and carried here
under the partner's names and in the partner's shape rather than rewritten, as the earlier review
rounds are (`test_review_r4.py`, `test_review_r5.py`, `test_review_signoff.py`):

  * a reopen opened a second session over a worker that was merely INSIDE its join deadline. Being
    inside a deadline is not proof of termination, and a closed port fd is not evidence of exit;
  * recovery preferred the cached sensor observation, so a `False` cached at start-up was promoted to a
    VERIFIED empty at a head where filament had since arrived without an edge;
  * a reopen that ran out of time was left running, so the attempt could complete afterwards and make a
    unit the operator had been told was down quietly become ready.
"""
import pytest

from tests.klipper.test_full_extra import rig                          # noqa: F401  (pytest fixture)
from tests.klipper.test_hw_fixes import _unplug


def test_reopen_does_not_overlap_worker_inside_join_deadline(rig):
    r = rig(); u = _unplug(r); old = u.session; before = u.driver

    class Alive:
        session = 99
        join_deadline = old._now() + 60

        def alive(self):
            return True
    worker = Alive()
    old._retiring.append(worker)
    try:
        r.run('OPENACE_RECOVER')
        assert u.driver is before, 'opened a fresh session while old worker was alive'
    finally:
        old._retiring.remove(worker)


def test_recovery_reads_fresh_even_when_startup_cached_clear(rig):
    r = rig(); r.setup_map()
    r.obj.store.loaded.mark_unknown('h0')
    assert r.obj.printer_actions._sensors['h0'] is False
    r.printer.lookup_object('filament_switch_sensor filament0').runout_helper.filament_present = True
    assert r.obj.printer_actions.read_presence('h0') is True
    try:
        r.run('OPENACE_RECOVER HEAD=h0')
    except Exception:
        pass
    assert r.obj.store.loaded.get('h0').state == 'unknown', 'stale clear cache promoted to verified empty'


def test_reopen_timeout_invalidates_late_completion(rig, monkeypatch):
    import threading
    from openace.transport import serial_port
    r = rig(); u = _unplug(r)
    r.obj.runtime.REOPEN_DEADLINE_S = .02
    entered = threading.Event(); release = threading.Event()
    original = serial_port.open_port

    def delayed_open(*args, **kwargs):
        entered.set()
        release.wait(5)
        return original(*args, **kwargs)
    monkeypatch.setattr(serial_port, 'open_port', delayed_open)
    try:
        r.run('OPENACE_RECOVER')
        assert entered.is_set()
        assert any('did not answer the reopen in time' in line
                   for line in r.printer.lookup_object('gcode').responses)
        release.set()
        reconnected = r.wait(lambda: u.status == 'ready' and u.driver.snapshot().connected, timeout=1)
        assert not reconnected, 'expired attempt connected and adopted identity after RECOVER returned'
    finally:
        release.set()


# ----------------------------------------------- fix round 2 (partner's review of e6834a0)
#
# One finding: when the fresh read comes back None, `_presence` fell back to the cached observation --
# so a head whose sensor read clear at start-up, and whose sensor can no longer be read at all, was
# recorded VERIFIED empty on the strength of a moment that had passed. The termination and
# timeout-abandonment halves of fix round 1 were judged correct.


def test_unavailable_fresh_presence_does_not_promote_cached_clear(rig):
    r = rig(); r.setup_map()
    r.obj.store.loaded.mark_unknown('h0')
    assert r.obj.printer_actions._sensors['h0'] is False
    r.obj.printer_actions.read_presence = lambda head: None
    try:
        r.run('OPENACE_RECOVER HEAD=h0')
    except Exception:
        pass
    assert r.obj.store.loaded.get('h0').state == 'unknown', 'unavailable fresh evidence fell back to cached clear and verified empty'
