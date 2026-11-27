"""Job-owned progress journal; the printer target owns every physical stage and its limits."""
from copy import deepcopy
from dataclasses import dataclass, field
import logging
import math

from openace.interfaces.continuation import StageResult


def _evidence(value):
    """Copy plain diagnostic values without invoking foreign deepcopy/repr methods."""
    warnings, ancestors, budget = [], set(), [4096]
    def copy(item, path, depth=0):
        budget[0] -= 1
        def unreadable(reason):
            if len(warnings) < 32:
                warnings.append('%s: %s' % (path, reason))
            return {'unreadable': reason}
        if budget[0] < 0 or depth > 32:
            return unreadable('diagnostic size/depth bound exceeded')
        if item is None or type(item) is bool or type(item) is str:
            if type(item) is str and len(item) > 4096:
                return unreadable('diagnostic string bound exceeded')
            return item
        if type(item) is int:
            return item if item.bit_length() <= 4096 else unreadable('diagnostic integer bound exceeded')
        if type(item) is float:
            return item if math.isfinite(item) else unreadable('non-finite number')
        if type(item) is not dict and type(item) is not list and type(item) is not tuple:
            return unreadable('unsupported diagnostic object')
        if id(item) in ancestors:
            return unreadable('cyclic diagnostic data')
        ancestors.add(id(item))
        try:
            if type(item) is dict:
                out = {}
                for key, part in item.items():
                    budget[0] -= 1
                    if budget[0] < 0:
                        unreadable('diagnostic size bound exceeded')
                        break
                    if type(key) is not str or len(key) > 256:
                        unreadable('unsupported diagnostic key')
                        continue
                    out[key] = copy(part, path + '.' + key, depth + 1)
                return out
            out = []
            for i, part in enumerate(item):
                if budget[0] <= 0:
                    out.append(unreadable('diagnostic size bound exceeded'))
                    break
                out.append(copy(part, '%s[%d]' % (path, i), depth + 1))
            return out
        finally:
            ancestors.remove(id(item))
    result = copy(value, 'evidence')
    return result, warnings


@dataclass
class _Receipt:
    state: str = 'not_started'
    reason: str = ''
    evidence: dict = field(default_factory=dict)
    completed_runs: int = 0
    travel_unknown: bool = False
    repair_count: int = 0
    repair_key: tuple = ()
    evidence_warnings: list = field(default_factory=list)
    last_completed_execution: int = 0

    def status(self):
        return dict(state=self.state, reason=self.reason, evidence=deepcopy(self.evidence),
                    completed_runs=self.completed_runs, travel_unknown=self.travel_unknown,
                    repair_count=self.repair_count, evidence_warnings=list(self.evidence_warnings))


class ContinuationJournal:
    def __init__(self, plan):
        self.plan = plan
        self._receipts = {s.name: _Receipt() for s in plan.stages}
        self._execution = 0
        self._active_stage = None
        self._running = False

    def matches(self, plan):
        return self.plan == plan

    def status(self):
        return dict(contract=self.plan.contract_id, fingerprint=self.plan.fingerprint,
                    stages={name: receipt.status() for name, receipt in self._receipts.items()})

    def confirm_repair(self, stage_name, revision_key, evidence):
        """Record a TARGET-validated disposition, not a guessed completion or travel amount.

        The caller must establish the target's repair conditions before this call, rechecking
        its scope after any yield. The journal binds that permission to a scalar revision key;
        it cannot establish physical repair by itself and exposes no generic bypass command.
        """
        stage = next((s for s in self.plan.stages if s.name == stage_name), None)
        if self._running:
            return StageResult(False, 'repair confirmation is refused during continuation dispatch')
        if stage is None or not stage.repairable:
            return StageResult(False, 'this target does not declare repair for %s' % stage_name)
        receipt = self._receipts[stage_name]
        if receipt.state not in ('executing', 'uncertain', 'operator_repaired'):
            return StageResult(False, '%s has no uncertain remainder to repair' % stage_name)
        if (not isinstance(revision_key, tuple) or not revision_key
                or any(all(type(value) is not kind for kind in (int, str, bool, type(None)))
                       for value in revision_key)):
            return StageResult(False, 'repair confirmation requires an immutable revision key')
        plain, warnings = _evidence(evidence)
        if warnings or type(plain) is not dict:
            return StageResult(False, 'repair evidence is not plain, finite diagnostic data')
        # Build the complete diagnostic replacement before granting a disposition. A bad
        # prior diagnostic root must never make confirmation fail after permission changes.
        replacement = (deepcopy(receipt.evidence) if type(receipt.evidence) is dict
                       else {'diagnostic': _evidence(receipt.evidence)[0]})
        replacement['repair'] = plain
        receipt.evidence = replacement
        receipt.state = 'operator_repaired'
        receipt.repair_count += 1
        receipt.repair_key = revision_key
        return StageResult(True, evidence={'disposition': 'operator_repaired'})

    def release_authorized(self):
        stage = self._active_stage
        returned = next(s for s in self.plan.stages if s.kind == 'return')
        receipt = self._receipts[returned.name]
        return (self._running and stage is not None and stage.kind == 'release' and receipt.state == 'completed'
                and receipt.last_completed_execution == self._execution)

    def run(self, execute, still_owned, ready, revision_key=lambda: None):
        if self._running:
            return StageResult(False, 'continuation dispatch is already in progress')
        self._running = True
        try:
            return self._run(execute, still_owned, ready, revision_key)
        finally:
            self._active_stage = None
            self._running = False

    def _run(self, execute, still_owned, ready, revision_key):
        """Execute target stages with distinct ownership and fault/readiness checks.

        still_owned identifies this record/execution even if a new fault arrives. Completion
        after a successful barrier belongs to that execution and survives such a fault. ready
        then prohibits another stage. A scope change prohibits post-yield mutation entirely.
        Repeatable return is a target-qualified absolute/frame action, never a generic replay.
        Its historical completions survive, but its current readiness must be established again.
        """
        if self._active_stage is not None:
            return StageResult(False, 'continuation dispatch is already in progress')
        self._execution += 1
        for stage in self.plan.stages:
            if not still_owned():
                return StageResult(False, 'the continuation transaction changed')
            if not ready():
                return StageResult(False, 'a new fault or readiness change blocks continuation')
            receipt = self._receipts[stage.name]
            if not stage.repeat_each_attempt:
                if receipt.state == 'completed':
                    continue
                if receipt.state == 'operator_repaired':
                    if receipt.repair_key == revision_key():
                        continue
                    receipt.state = 'uncertain'
                    receipt.reason = '%s repair confirmation expired; motion remains unknown' % stage.name
                if receipt.state in ('executing', 'uncertain'):
                    return StageResult(False, '%s has uncertain motion; target-specific repair is required' % stage.name)
            receipt.state = 'executing'
            receipt.reason = ''
            try:
                self._active_stage = stage
                result = execute(stage)
                if not isinstance(result, StageResult):
                    raise TypeError('target continuation must return StageResult')
            except Exception as exc:
                if still_owned():
                    receipt.state = 'uncertain' if stage.physical else 'not_started'
                    receipt.travel_unknown = receipt.travel_unknown or stage.physical
                    receipt.reason = '%s: %s' % (type(exc).__name__, exc)
                raise  # preserve native safety and trusted boundary carriers verbatim
            finally:
                self._active_stage = None
            if not still_owned():
                return StageResult(False, 'the continuation transaction changed')
            # Diagnostic failures cannot annul independent action/barrier completion.
            receipt.evidence, receipt.evidence_warnings = _evidence(result.evidence)
            if type(receipt.evidence) is not dict:
                receipt.evidence = {'diagnostic': receipt.evidence}
                receipt.evidence_warnings.append('evidence: diagnostic root is not a mapping')
            if receipt.evidence_warnings:
                logging.error('openace: malformed target continuation evidence for %s: %s',
                              stage.name, '; '.join(receipt.evidence_warnings))
            if not result.completed:
                receipt.state = 'uncertain' if stage.physical and result.submitted else 'not_started'
                receipt.travel_unknown = receipt.travel_unknown or (stage.physical and result.submitted)
                receipt.reason = result.reason or '%s completion was not established' % stage.name
                return StageResult(False, receipt.reason, result.submitted, evidence=deepcopy(receipt.evidence))
            receipt.state = 'completed'
            receipt.completed_runs += 1
            receipt.last_completed_execution = self._execution
            if not result.ok:
                receipt.reason = result.reason or '%s completed but continuation was refused' % stage.name
                return StageResult(False, receipt.reason, result.submitted, completed=True,
                                   evidence=receipt.evidence)
            # Check fault freshness only AFTER recording independently proven completion.
            if not ready():
                return StageResult(False, 'a new fault or readiness change blocks continuation')
        return StageResult(True, completed=True)
