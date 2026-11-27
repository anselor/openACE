"""Stage receipts prove progress; they never substitute for fresh release readiness."""
import pytest

from openace.interfaces.continuation import ContinuationPlan, ContinuationStage, StageResult
from openace.binding.continuation import ContinuationJournal


def plan():
    return ContinuationPlan('test-target-v1', 'source-and-settings-hash', (
        ContinuationStage('heat', 'HEAT', kind='heat', repeat_each_attempt=True),
        ContinuationStage('retract', 'RETRACT', repairable=True),
        ContinuationStage('wipe', 'WIPE', repairable=True),
        ContinuationStage('return', 'RETURN', kind='return', repeat_each_attempt=True),
        ContinuationStage('release', 'RELEASE', kind='release', repeat_each_attempt=True),
    ))


def completed(stage):
    return StageResult(True, submitted=True, completed=True, evidence={'stage': stage.name})


@pytest.mark.parametrize('malformed', [[], None, 42])
def test_nonmapping_diagnostic_evidence_cannot_partially_grant_repair(malformed):
    journal = ContinuationJournal(plan())
    result = journal.run(lambda s: (StageResult(False, 'partial', submitted=True, evidence=malformed)
                                   if s.name == 'retract' else completed(s)),
                         lambda: True, lambda: True)
    assert not result.ok
    before = journal.status()['stages']['retract']
    try:
        repaired = journal.confirm_repair('retract', (1,), {'head': 'target-validated'})
    except Exception:
        assert journal.status()['stages']['retract'] == before, 'failed confirmation granted permission'
        raise
    assert repaired.ok
    receipt = journal.status()['stages']['retract']
    assert receipt['state'] == 'operator_repaired' and receipt['repair_count'] == 1
    assert receipt['travel_unknown'] and receipt['completed_runs'] == 0
    assert receipt['evidence']['repair'] == {'head': 'target-validated'}
    calls = []
    assert journal.run(lambda s: calls.append(s.name) or completed(s),
                       lambda: True, lambda: True, revision_key=lambda: (1,)).ok
    assert 'retract' not in calls


def test_new_fault_after_completed_barrier_retains_progress_and_blocks_next_stage():
    journal = ContinuationJournal(plan())
    ready, calls = [True], []
    def execute(stage):
        calls.append(stage.name)
        if stage.name == 'retract':
            ready[0] = False
        return completed(stage)
    result = journal.run(execute, lambda: True, lambda: ready[0])
    assert not result.ok and calls == ['heat', 'retract']
    assert journal.status()['stages']['retract']['state'] == 'completed'
    ready[0] = True
    assert journal.run(execute=lambda s: calls.append(s.name) or completed(s),
                       still_owned=lambda: True, ready=lambda: True).ok
    assert calls == ['heat', 'retract', 'heat', 'wipe', 'return', 'release']


@pytest.mark.parametrize('stage_name', ['retract', 'wipe', 'return'])
def test_partial_motion_keeps_uncertainty_and_does_not_repeat_unsafe_stages(stage_name):
    journal, calls = ContinuationJournal(plan()), []
    original = RuntimeError('motion barrier failed')
    def execute(stage):
        calls.append(stage.name)
        if stage.name == stage_name:
            raise original
        return completed(stage)
    with pytest.raises(RuntimeError) as caught:
        journal.run(execute, lambda: True, lambda: True)
    assert caught.value is original
    assert journal.status()['stages'][stage_name]['state'] == 'uncertain'
    before = calls.count(stage_name)
    result = journal.run(lambda s: calls.append(s.name) or completed(s), lambda: True, lambda: True)
    if stage_name == 'return':
        assert result.ok  # only a declared repeatable return contract permits this
        assert calls.count(stage_name) == before + 1
    else:
        assert not result.ok
        assert calls.count(stage_name) == before
        assert calls[-1] == 'heat'


def test_scope_loss_during_stage_does_not_publish_completion_or_release():
    journal, owned, calls = ContinuationJournal(plan()), [True], []
    def execute(stage):
        calls.append(stage.name)
        if stage.name == 'retract':
            owned[0] = False
        return completed(stage)
    assert not journal.run(execute, lambda: owned[0], lambda: True).ok
    assert calls == ['heat', 'retract']
    assert journal.status()['stages']['retract']['state'] == 'executing'


def test_success_without_completion_evidence_never_advances_motion():
    journal, calls = ContinuationJournal(plan()), []
    def execute(stage):
        calls.append(stage.name)
        return StageResult(True, submitted=True, completed=False) if stage.name == 'retract' else completed(stage)
    assert not journal.run(execute, lambda: True, lambda: True).ok
    assert calls == ['heat', 'retract']
    assert journal.status()['stages']['retract']['state'] == 'uncertain'


def test_completed_return_is_refreshed_after_operator_correction():
    journal, calls, ready = ContinuationJournal(plan()), [], [True]
    def first(stage):
        calls.append(stage.name)
        if stage.name == 'return':
            ready[0] = False
        return completed(stage)
    assert not journal.run(first, lambda: True, lambda: ready[0]).ok
    assert 'release' not in calls
    # Correction can move the head/change modes; target's fresh return runs again.
    assert journal.run(lambda s: calls.append(s.name) or completed(s), lambda: True, lambda: True).ok
    assert calls == ['heat', 'retract', 'wipe', 'return', 'heat', 'return', 'release']
    assert journal.status()['stages']['return']['completed_runs'] == 2


def test_changed_contract_cannot_replace_existing_progress():
    journal = ContinuationJournal(plan())
    changed = ContinuationPlan('test-target-v1', 'different-source', plan().stages)
    assert not journal.matches(changed)


@pytest.mark.parametrize('wrong', [(), (ContinuationStage('release', 'RELEASE', kind='release', repeat_each_attempt=True),),
                                   (ContinuationStage('release', 'RELEASE', kind='release', repeat_each_attempt=True),
                                    ContinuationStage('return', 'RETURN', kind='return', repeat_each_attempt=True))])
def test_plan_requires_fresh_return_and_terminal_release(wrong):
    with pytest.raises(ValueError):
        ContinuationPlan('test', 'digest', wrong)


def test_return_contract_cannot_claim_once_only_position_readiness():
    with pytest.raises(ValueError):
        ContinuationStage('return', 'RETURN', kind='return')


def partial_retract(journal):
    return journal.run(lambda s: StageResult(False, 'partial retract', submitted=True)
                       if s.name == 'retract' else completed(s), lambda: True, lambda: True)


def test_qualified_operator_repair_skips_unknown_remainder_without_certifying_travel():
    journal, calls = ContinuationJournal(plan()), []
    assert not partial_retract(journal).ok
    key = (1, 'pause-identity', 3, 7)
    assert journal.confirm_repair('retract', key, {'disposition': 'operator repaired; skip remainder'}).ok
    assert journal.run(lambda s: calls.append(s.name) or completed(s), lambda: True, lambda: True,
                       revision_key=lambda: key).ok
    assert calls == ['heat', 'wipe', 'return', 'release']
    status = journal.status()['stages']['retract']
    assert status['state'] == 'operator_repaired' and status['completed_runs'] == 0
    assert status['travel_unknown'] is True


@pytest.mark.parametrize('changed_index', [0, 1, 2, 3])
def test_repair_confirmation_expires_without_refunding_unknown_exposure(changed_index):
    journal, calls = ContinuationJournal(plan()), []
    assert not partial_retract(journal).ok
    key = (1, 'pause-identity', 3, 7)
    assert journal.confirm_repair('retract', key, {'operator_note': 'removed ooze'}).ok
    newer = tuple('changed' if i == changed_index else value for i, value in enumerate(key))
    result = journal.run(lambda s: calls.append(s.name) or completed(s), lambda: True, lambda: True,
                         revision_key=lambda: newer)
    assert not result.ok and calls == ['heat']
    status = journal.status()['stages']['retract']
    assert status['state'] == 'uncertain' and status['travel_unknown']
    assert status['completed_runs'] == 0 and status['repair_count'] == 1
    assert status['evidence']['repair']['operator_note'] == 'removed ooze'


@pytest.mark.parametrize('stage', ['heat', 'return', 'release', 'no-such-stage'])
def test_undeclared_or_unstarted_repair_cannot_authorize_a_stage(stage):
    journal = ContinuationJournal(plan())
    assert not journal.confirm_repair(stage, (1, 2, 3), {}).ok
    assert all(r['state'] == 'not_started' for r in journal.status()['stages'].values())


class BrokenEvidence:
    def __deepcopy__(self, memo):
        raise RuntimeError('diagnostic copy failed')


def test_failed_repair_evidence_cannot_grant_skip_permission():
    journal = ContinuationJournal(plan())
    assert not partial_retract(journal).ok
    result = journal.confirm_repair('retract', (1, 2, 3), {'bad': BrokenEvidence()})
    assert not result.ok
    receipt = journal.status()['stages']['retract']
    assert receipt['state'] == 'uncertain' and receipt['repair_count'] == 0
    assert not journal.run(completed, lambda: True, lambda: True, revision_key=lambda: (1, 2, 3)).ok


def test_bad_diagnostics_do_not_erase_completed_motion_or_break_status_json():
    import json
    journal = ContinuationJournal(plan())
    def execute(stage):
        return StageResult(True, submitted=True, completed=True,
                           evidence={'exception': RuntimeError('detail'), 'callable': lambda: None,
                                     'object': BrokenEvidence(), 'nonfinite': float('nan')})
    assert journal.run(execute, lambda: True, lambda: True).ok
    status = journal.status()
    assert status['stages']['retract']['state'] == 'completed'
    assert status['stages']['retract']['completed_runs'] == 1
    json.dumps(status, allow_nan=False)


def test_completed_motion_receipt_survives_an_independent_failure_result():
    journal, calls = ContinuationJournal(plan()), []
    def execute(stage):
        calls.append(stage.name)
        return StageResult(False, 'post-completion reporting failed', submitted=True, completed=True) if stage.name == 'retract' else completed(stage)
    assert not journal.run(execute, lambda: True, lambda: True).ok
    assert journal.status()['stages']['retract']['state'] == 'completed'
    assert journal.run(lambda s: calls.append(s.name) or completed(s), lambda: True, lambda: True).ok
    assert calls.count('retract') == 1


def test_once_only_e_motion_cannot_be_declared_repeatable():
    with pytest.raises(ValueError):
        ContinuationStage('retract', 'RETRACT', kind='motion', repeat_each_attempt=True)


def test_reentrant_ready_callback_cannot_start_another_dispatch():
    journal, entered, calls = ContinuationJournal(plan()), [False], []
    def ready():
        if not entered[0]:
            entered[0] = True
            result = journal.run(lambda s: calls.append('nested:'+s.name) or completed(s), lambda: True, lambda: True)
            assert not result.ok
        return True
    assert journal.run(lambda s: calls.append(s.name) or completed(s), lambda: True, ready).ok
    assert calls == ['heat', 'retract', 'wipe', 'return', 'release']
    assert not journal.release_authorized()


def test_oversized_or_cyclic_diagnostics_are_bounded_and_json_safe():
    import json
    journal = ContinuationJournal(plan())
    cycle = []; cycle.append(cycle)
    data = {'large': list(range(10000)), 'cycle': cycle}
    assert journal.run(lambda s: StageResult(True, submitted=True, completed=True, evidence=data),
                       lambda: True, lambda: True).ok
    status = journal.status()['stages']['retract']
    assert len(status['evidence']['large']) <= 4096
    assert status['evidence_warnings']
    json.dumps(journal.status(), allow_nan=False)
