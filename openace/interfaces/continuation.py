"""Target-declared print continuation values, independent of Klipper and binding state."""
from dataclasses import dataclass, field
from typing import Any, Dict, Tuple


@dataclass(frozen=True)
class ContinuationStage:
    name: str
    command: str
    kind: str = 'motion'
    repeat_each_attempt: bool = False
    repairable: bool = False

    def __post_init__(self):
        if (not self.name or not self.command or '\n' in self.command or '\r' in self.command
                or self.kind not in ('heat', 'metadata', 'motion', 'return', 'release')):
            raise ValueError('invalid target continuation stage')
        if self.kind in ('heat', 'metadata', 'return', 'release') and not self.repeat_each_attempt:
            raise ValueError('continuation prerequisites must be freshly established each attempt')
        if self.kind == 'motion' and self.repeat_each_attempt:
            raise ValueError('once-only motion cannot be repeated from uncertain progress')
        if self.kind != 'motion' and self.repairable:
            raise ValueError('repair dispositions apply only to declared once-only motion stages')

    @property
    def physical(self):
        return self.kind in ('motion', 'return')


@dataclass(frozen=True)
class ContinuationPlan:
    contract_id: str
    fingerprint: str
    stages: Tuple[ContinuationStage, ...]
    off_target_safe: bool = False

    def __post_init__(self):
        object.__setattr__(self, 'stages', tuple(self.stages))
        if type(self.off_target_safe) is not bool:
            raise ValueError('off-target continuation must be a declared target fact')
        names = [s.name for s in self.stages]
        kinds = [s.kind for s in self.stages]
        if (not self.contract_id or not self.fingerprint or not self.stages
                or len(names) != len(set(names)) or kinds.count('return') != 1
                or kinds.count('release') != 1 or kinds[-1] != 'release'
                or kinds[-2] != 'return'):
            raise ValueError('continuation requires one fresh return immediately before terminal release')


@dataclass(frozen=True)
class StageResult:
    ok: bool
    reason: str = ''
    submitted: bool = False
    completed: bool = False
    evidence: Dict[str, Any] = field(default_factory=dict)

    def __post_init__(self):
        if any(type(v) is not bool for v in (self.ok, self.submitted, self.completed)) or type(self.reason) is not str:
            raise ValueError('continuation result flags must be booleans and its reason must be text')
