"""Typed internal storage for coordinator operations."""
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Set, Tuple


OP_ACTIVE = "active"
OP_ABORTING = "aborting"
OP_HELD = "held_for_recovery"
OP_SUPERVISED = "supervised_stopped"
OP_RESOLVED = "resolved"


@dataclass
class MotionHold:
    submission_id: str
    reason: str


@dataclass
class PrinterSubmission:
    submission_id: str
    session: int
    index: int
    highest_seq: int = -1
    stopped: bool = False


@dataclass
class OperationRecord:
    op_id: str
    head: Optional[str] = None
    kind: str = "operation"
    state: str = OP_ACTIVE
    slots: List[Tuple[str, int]] = field(default_factory=list)
    unresolved_units: Set[str] = field(default_factory=set)
    # Monotonic per-unit evidence generation. Recovery clears only the generation it inspected;
    # a fresh fault arriving while recovery yields must remain an obligation.
    unresolved_versions: Dict[str, int] = field(default_factory=dict)
    motion_hold: Optional[MotionHold] = None
    submissions: Dict[str, PrinterSubmission] = field(default_factory=dict)
    next_submission_index: int = 0
    latest_motion_index: int = -1
    assist_tokens: Set[Tuple[str, int]] = field(default_factory=set)
    assist_failure: Optional[str] = None
    quieted_head: Optional[str] = None
    printer_operation_active: bool = False
    reservation_keys: Set[str] = field(default_factory=set)
    lease_owner_id: Optional[str] = None
    guard: Optional[Callable[[], str]] = None
    guard_reason: str = ""
    terminal_decision: Optional[str] = None


class OperationRecords:
    """Sole storage for active and recovery-held operation state."""
    def __init__(self):
        self._records = {}  # type: Dict[str, OperationRecord]

    def ensure(self, op_id, head=None, kind=None):
        record = self._records.get(op_id)
        if record is None:
            record = self._records[op_id] = OperationRecord(
                op_id, head=head, kind=kind or op_id.split(":", 1)[0].split("-", 1)[0])
        elif head is not None:
            record.head = head
        return record

    def get(self, op_id): return self._records.get(op_id)
    def remove(self, op_id): return self._records.pop(op_id, None)
    def items(self): return self._records.items()
    def values(self): return self._records.values()
    def __contains__(self, op_id): return op_id in self._records
    def active_operations(self):
        return tuple(r for r in self._records.values() if r.head is not None)
