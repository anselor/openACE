"""Isolate error publication: reporting must not mask retained native safety."""
from types import SimpleNamespace as S
import pytest
from openace.binding.resume import ResumeTransaction
from tests.klipper.fake_klippy import FakeCommandError


def test_cleanup_reporting_does_not_mask_original_native_safety():
    original = FakeCommandError('original native safety')
    cleanup = RuntimeError('ordinary cleanup failure')
    reporting = RuntimeError('response publication failed')
    def fail(exc):
        raise exc
    host = S(_fault_sequence=0, _job_generation=1, job_active=True,
             last_error=None, error_revision=0, _current_tool=0, _print_tool=0,
             _resume_tool=lambda: 0)
    host._job_identity = lambda: ('file', 1, 'frozen')
    host._resume_is_paused = lambda: True
    host.printer = S(is_shutdown=lambda: False)
    host.printer_actions = S(is_safety_exception=lambda exc: isinstance(exc, FakeCommandError))
    held = []
    host.coordinator = S(buffer_status=lambda: {'h0': {'id': 'new'}},
                         stop_buffers=lambda *a, **kw: fail(cleanup),
                         hold_assist_cleanup=lambda ids, reason, **kw: held.append(set(ids)))
    tx = ResumeTransaction(host)
    host.resume_transaction = tx
    record = tx.retain(0)
    command = S(respond_raw=lambda text: fail(reporting))
    with pytest.raises(FakeCommandError) as raised:
        tx._stop_unreleased_assist(command, record, set(), lambda: True, original)
    assert raised.value is original
    assert held == [{'new'}]
