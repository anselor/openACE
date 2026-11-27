from openace.model.topology import Destination
"""Learned hub clearances are fingerprinted observations keyed by HEAD, never authoritative wiring.

Operator (2026-09-20): keyed to the head, not the slot, so a spool change or an identity edit
never wipes what the head learned about its hub."""
import ast
import copy

import pytest

from openace.model.persistence import PersistenceError, RuntimeState, from_document, to_document
from tests.binding.test_state_store import make_store


def wired():
    # 2026-09-24: a tool IS the route. Both slots reach h0, declared by the tools that use them.
    store = make_store()
    store.default_map.assign(0, Destination('h0', 'ace0', 0), store.topology)
    store.default_map.assign(1, Destination('h0', 'ace0', 1), store.topology)
    return store


def cache(store, head='h0', clearance=125, fingerprint='fp-1'):
    candidate = store.learned_path_candidate(head, clearance, fingerprint)
    literal = repr(to_document(candidate))  # root persists this BEFORE applying candidate
    store.apply_learned_path(candidate)
    return literal


def test_old_document_loads_with_optional_empty_cache():
    # The route comes from a TOOL now; wiring alone is dropped as meaningless (see test_state_store).
    state = RuntimeState(wiring={('ace0', 0): 'h0'}, default_map={0: Destination('h0', 'ace0', 0)})
    doc = to_document(state)
    doc.pop('learned_paths')
    restored = from_document(doc)
    assert restored.learned_paths == {}
    store = make_store()
    assert store.load_document(doc) == []
    assert store.topology.head_for_slot('ace0', 0) == 'h0'
    assert store.read_learned_path('h0', 'fp-1') is None


def test_candidate_is_detached_and_revision_unchanged_after_persist_apply():
    store = wired()
    store.config_revision = 17
    candidate = store.learned_path_candidate('h0', 125.5, 'fp-1')
    assert store.learned_paths == {}  # persistence failure or omission must change nothing
    assert store.config_revision == 17
    doc = to_document(candidate)
    assert doc['learned_paths']['h0']['clearance_mm'] == 125.5
    store.apply_learned_path(candidate)
    candidate.learned_paths['h0']['clearance_mm'] = 999
    assert store.read_learned_path('h0', 'fp-1') == 125.5
    assert store.read_learned_path('h0', 'fp-other') is None
    assert store.config_revision == 17 and store.document_status == 'ok'
    snapshot = store.snapshot()
    snapshot.learned_paths['h0']['fingerprint'] = 'changed'
    assert store.read_learned_path('h0', 'fp-1') == 125.5


def test_cache_roundtrips_and_multiple_heads_survive_incremental_write():
    store = wired()
    cache(store, clearance=0)
    literal = cache(store, head='h1', clearance=10000, fingerprint='fp-2')
    restored = make_store()
    assert restored.load_document(ast.literal_eval(literal)) == []
    assert restored.read_learned_path('h0', 'fp-1') == 0
    assert restored.read_learned_path('h1', 'fp-2') == 10000
    assert restored.config_revision == 0


def test_legacy_slot_keyed_entries_are_dropped_and_reported_without_migration():
    """The deployed ZR state is head-keyed; stale pre-release slot entries are not trusted."""
    store = wired()
    doc = to_document(store.snapshot())
    doc['learned_paths'] = {'ace0:3': {'head': 'h0', 'clearance_mm': 1118, 'fingerprint': 'fp'},
                            'ace0:0': {'head': 'h0', 'clearance_mm': 1094, 'fingerprint': 'fp'}}
    warnings = store.load_document(doc)
    assert store.learned_paths == {}
    assert len(warnings) == 2 and all("dropped learned path 'ace0:" in w for w in warnings)
    assert store.read_learned_path('h0', 'fp') is None


@pytest.mark.parametrize('value', [-1, 10000.01, True, False, float('nan'), float('inf'), '120', None, 10**500])
def test_bad_clearance_refused_without_mutating_store(value):
    store = wired()
    with pytest.raises(PersistenceError):
        store.learned_path_candidate('h0', value, 'fp')
    assert store.learned_paths == {} and store.config_revision == 0


@pytest.mark.parametrize('head,fp', [('', 'fp'), ('h9', 'fp'), ('h0', None)])
def test_bad_head_or_fingerprint_refused(head, fp):
    store = wired()
    with pytest.raises(PersistenceError):
        store.learned_path_candidate(head, 100, fp)
    assert not store.learned_paths


@pytest.mark.parametrize('raw', [None, [], False, 'bad', {'h0': []},
                                  {'h0': {'clearance_mm': float('nan'), 'fingerprint': 'fp'}},
                                  {'h9': {'clearance_mm': 100, 'fingerprint': 'fp'}},
                                  {'ace9:0': {'head': 'h9', 'clearance_mm': 100, 'fingerprint': 'fp'}}])
def test_invalid_optional_cache_is_dropped_with_warning_not_config_corruption(raw):
    store = wired()
    doc = to_document(store.snapshot())
    doc['learned_paths'] = raw
    original = copy.deepcopy(doc)
    warnings = store.load_document(doc)
    assert warnings and 'learned' in warnings[0]
    assert store.document_status == 'ok' and store.learned_paths == {}
    assert store.topology.head_for_slot('ace0', 0) == 'h0'
    # No edits to caller's stored evidence, including malformed entries.
    assert repr(doc) == repr(original)


def test_normal_edit_keeps_learned_paths_for_configured_heads():
    """Identity, map and name edits never move the hub; the geometry fingerprint catches wiring."""
    store = wired()
    cache(store)
    copies = store.copies()
    assert ast.literal_eval(store.candidate_literal(*copies))['learned_paths']['h0']['clearance_mm'] == 125
    store.apply(*copies, revision=1)
    assert store.read_learned_path('h0', 'fp-1') == 125 and store.config_revision == 1


def test_edit_that_removes_the_head_drops_its_entry():
    store = wired()
    cache(store)
    topology, default_map, identities, unit_names, layout = store.copies()
    # A tool IS the route, so removing a head means removing the tools that name it as well.
    for tool, d in list(default_map.assigned().items()):
        if d.head == 'h0':
            default_map.unassign(tool, topology)
    topology.heads.pop('h0')
    store.apply(topology, default_map, identities, unit_names, layout, revision=1)
    assert store.learned_paths == {}


def test_stale_cache_candidate_cannot_apply_after_config_edit():
    store = wired()
    candidate = store.learned_path_candidate('h0', 100, 'fp')
    store.apply(*store.copies(), revision=1)
    with pytest.raises(PersistenceError, match='stale'):
        store.apply_learned_path(candidate)
    assert store.learned_paths == {} and store.config_revision == 1


@pytest.mark.parametrize('status', ['corrupt', 'incompatible'])
def test_cache_does_not_write_over_untrusted_document(status):
    store = wired()
    candidate = store.learned_path_candidate('h0', 100, 'fp')
    store.document_status = status
    with pytest.raises(PersistenceError):
        store.learned_path_candidate('h0', 100, 'fp')
    with pytest.raises(PersistenceError):
        store.apply_learned_path(candidate)
    assert store.read_learned_path('h0', 'fp') is None


def test_invalid_live_cache_is_always_a_miss():
    store = wired()
    cache(store)
    store.learned_paths['h0']['clearance_mm'] = float('nan')
    assert store.read_learned_path('h0', 'fp-1') is None


def test_bad_entry_does_not_hide_other_valid_cache_or_mutate_persisted_evidence():
    store = wired()
    cache(store)
    doc = to_document(store.snapshot())
    doc['learned_paths']['h1'] = {'clearance_mm': -1, 'fingerprint': 'bad'}
    assert store.load_document(doc)
    assert store.read_learned_path('h0', 'fp-1') == 125
    assert store.read_learned_path('h1', 'bad') is None
    assert doc['learned_paths']['h1']['clearance_mm'] == -1


def test_learned_clearance_is_shared_by_every_source_on_the_head():
    """Same head, same hub: a distance learned while ace0:0 occupied h0 applies to every source
    wired to h0 (operator, 2026-09-19); other heads and other fingerprints do not see it."""
    store = wired()
    cache(store, clearance=1195, fingerprint='fp-1')
    assert store.read_learned_path_for_head('h0', 'fp-1') == 1195
    assert store.read_learned_path_for_head('h1', 'fp-1') is None
    assert store.read_learned_path_for_head('h0', 'fp-2') is None
