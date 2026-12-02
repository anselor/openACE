"""All-or-nothing resource reservations keyed by head, unit, slot, and printer motion."""
from typing import Callable, Dict, Iterable, List, Optional

from ..interfaces.types import UnitCapabilities


class Reservations:
    def __init__(self, on_change: Optional[Callable[[str, str, List[str]], None]] = None) -> None:
        self._held = {}  # type: Dict[str, str]
        self._on_change = on_change

    def acquire(self, keys: Iterable[str], op_id: str) -> bool:
        keys = list(keys)
        for k in keys:
            if self._held.get(k) not in (None, op_id):
                return False
        for k in keys:
            self._held[k] = op_id
        if self._on_change is not None:
            self._on_change("acquire", op_id, keys)
        return True

    def release(self, op_id: str) -> None:
        keys = [k for k, o in self._held.items() if o == op_id]
        for k in keys:
            del self._held[k]
        if keys and self._on_change is not None:
            self._on_change("release", op_id, keys)

    def release_keys(self, keys: Iterable[str], op_id: str) -> None:
        """Give back only `keys` (those `op_id` holds), keeping the rest of its reservation."""
        keys = [k for k in keys if self._held.get(k) == op_id]
        for k in keys:
            del self._held[k]
        if keys and self._on_change is not None:
            self._on_change("release", op_id, keys)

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
