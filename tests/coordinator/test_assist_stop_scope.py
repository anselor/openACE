"""Assist cleanup scope ports; stop mechanics are covered by executor/driver tests.

Synthetic owners and a yielding stop port isolate ownership, not physical motion.
"""
from dataclasses import replace
import pytest

from openace.coordinator.assist_state import AssistOwner, ASSIST_ENABLED
from openace.model.topology import Destination


def owners(c):
    result = []
    for slot, head in enumerate(('h0', 'h1')):
        owner = AssistOwner('scope-owner-%d' % slot, head, 'ace0', slot, 1,
                            ASSIST_ENABLED, '', Destination(head, 'ace0', slot))
        c.buffer_owners[head] = owner
        result.append(owner)
    return result


def test_filtered_cleanup_never_stops_an_unrelated_owner(rig, monkeypatch):
    c = rig['coord']
    own, other = owners(c)
    calls = []
    monkeypatch.setattr(c, '_stop_buffer', lambda head: calls.append(head) or True)
    c.stop_buffers('failed resume', owner_ids={own.owner_id}, scope_check=lambda: True)
    assert calls == ['h0']
    assert c.buffer_owners['h1'] is other and other.state == ASSIST_ENABLED


@pytest.mark.parametrize('loss', ['scope', 'replacement'])
def test_yielding_cleanup_does_not_touch_replacement_or_later_scope(rig, monkeypatch, loss):
    c = rig['coord']
    own, other = owners(c)
    active, calls = [True], []
    replacement = replace(other, owner_id='replacement-owner')
    def stop(head):
        calls.append(head)
        if loss == 'scope':
            active[0] = False
        else:
            c.buffer_owners['h1'] = replacement
        return True
    monkeypatch.setattr(c, '_stop_buffer', stop)
    c.stop_buffers('failed resume', owner_ids={own.owner_id, other.owner_id},
                   scope_check=lambda: active[0])
    assert calls == ['h0']
    assert c.buffer_owners['h1'] is (other if loss == 'scope' else replacement)


@pytest.mark.parametrize('stopped', [True, False])
def test_actual_buffer_stop_never_removes_replacement_after_confirmation_yields(stopped):
    from types import SimpleNamespace
    from openace.coordinator.assist import BufferAssistMixin
    from openace.coordinator.assist_state import AssistOwners
    c = BufferAssistMixin()
    c.buffer_owners, c._edge_stops = AssistOwners(), {}
    def owner(name, slot):
        return c.buffer_owners.create(owner_id=name, head='h0', unit='u', slot=slot,
                                     session=1, state=ASSIST_ENABLED, reason='',
                                     destination=Destination('h0', 'u', slot))
    old = owner('old', 0)
    active, resolved, pending, seen = [True], [], [], {}
    c.units = {'u': SimpleNamespace(snapshot=lambda: SimpleNamespace(connected=True),
                                    cancel_pending=lambda op: None)}
    c.config = SimpleNamespace(stop_confirm_s=1)
    c.operation_manager = SimpleNamespace(resolve=resolved.append)
    c._op = lambda kind: kind
    c._mark_stop_pending = lambda unit, op: pending.append((unit, op))
    def confirmed(*args, **kwargs):
        active[0] = False
        seen['new'] = owner('replacement', 1)
        return stopped
    c._confirmed_stop = confirmed
    c.stop_buffers('old cleanup', owner_ids={old.owner_id}, scope_check=lambda: active[0])
    assert c.buffer_owners.get('h0') is seen['new']
    assert seen['new'].state == ASSIST_ENABLED
    assert resolved == (['old'] if stopped else [])
    assert pending == ([] if stopped else [('u', 'old')])
