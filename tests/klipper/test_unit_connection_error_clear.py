"""Independent error-correlation port rechecks; no printer calls."""
import pytest
from tests.klipper.test_full_extra import rig

@pytest.mark.parametrize('case', ['same', 'other_unit', 'unrelated', 'newer_same', 'persistence'])
def test_connection_success_clears_only_owned_revision(rig, monkeypatch, case):
    r = rig(); h = r.obj
    h.last_error = 'connection error'
    h.error_scope = ('unit_connection', 'other') if case == 'other_unit' else ('unit_connection', 'ace0')
    if case == 'unrelated': h.error_scope = 'storage'
    if case == 'newer_same':
        def changed(*args):
            h.last_error = 'new connection error'
            h.error_scope = ('unit_connection', 'ace0')
        monkeypatch.setattr(h.coordinator, 'replace_unit', changed)
    if case == 'persistence':
        monkeypatch.setattr(h.store, 'unit_identity', lambda uid: {})
        def persist(*args):
            h.last_error = 'new persistence warning'
        monkeypatch.setattr(h, '_remember_identity', persist)
    h._unit_ready('ace0', True, '')
    if case == 'same': assert h.last_error is None
    elif case == 'newer_same': assert h.last_error == 'new connection error'
    elif case == 'persistence': assert h.last_error == 'new persistence warning'
    else: assert h.last_error == 'connection error'
