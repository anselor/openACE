"""Paused source correction changes metadata, never the frozen route or busy source."""
import pytest

from openace.binding.commands import Editor
from tests.binding.test_commands import Saver
from tests.binding.test_state_store import make_store


@pytest.mark.parametrize('patch', [False, True])
@pytest.mark.parametrize('paused,busy,allowed', [(True, False, True),
                                               (False, False, False),
                                               (True, True, False)])
def test_paused_identity_permission_preserves_job_and_source_guards(patch, paused, busy, allowed):
    store = make_store()
    job, heads = [False], []
    saver = Saver()
    editor = Editor(store, lambda: heads, lambda: job[0], persist=saver,
                    identity_edits_allowed=lambda: paused)
    assert editor.map_tool(0, 'h0', 'ace0', 0).ok
    before_map = store.default_map.assigned()
    before_routes = dict(store.topology.wiring)
    revision = store.config_revision
    job[0] = True
    if busy:
        heads.append(('h0', 'reserved by select-7, an operation in progress'))
    if patch:
        result = editor.patch_filament('h0', 'ace0', 0, 'PLA', None, False, False)
    else:
        result = editor.set_filament('h0', 'ace0', 0, 'PLA', 'ff0000', 210, 60,
                                     '', None, False, False)
    assert result.ok is allowed
    assert store.config_revision == revision + int(allowed)
    assert store.default_map.assigned() == before_map
    assert dict(store.topology.wiring) == before_routes
    if busy:
        assert 'an operation in progress' in result.message
    # Paused metadata permission never permits a map edit during this job.
    result = editor.map_tool(1, 'h1', None, None)
    assert not result.ok and 'job map is active' in result.message
    assert store.default_map.assigned() == before_map
