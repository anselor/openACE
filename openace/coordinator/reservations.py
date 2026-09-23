"""All-or-nothing resource reservations keyed by head, unit, slot, and printer motion."""
from typing import Dict, Iterable, List, Optional

from ..interfaces.types import UnitCapabilities


class Reservations:
    def __init__(self) -> None:
        self._held = {}  # type: Dict[str, str]

    def acquire(self, keys: Iterable[str], op_id: str) -> bool:
        keys = list(keys)
        for k in keys:
            if self._held.get(k) not in (None, op_id):
                return False
        for k in keys:
            self._held[k] = op_id
        return True

    def release(self, op_id: str) -> None:
        for k in [k for k, o in self._held.items() if o == op_id]:
            del self._held[k]

    def holder(self, key: str) -> Optional[str]:
        return self._held.get(key)

    def held_by(self, op_id: str) -> List[str]:
        return sorted(k for k, o in self._held.items() if o == op_id)

    def all(self) -> Dict[str, str]:
        """Every key held right now, key -> holding op. A copy: callers only ever read it."""
        return dict(self._held)


def unit_keys(unit_id: str, slot: int, caps: UnitCapabilities) -> List[str]:
    if caps.concurrent_slots:
        return ["unit:%s:slot:%d" % (unit_id, slot)]
    return ["unit:%s" % unit_id]
