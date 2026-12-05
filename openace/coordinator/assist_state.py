"""Typed ownership for device-managed filament assist sessions."""
from collections.abc import MutableMapping
from dataclasses import dataclass
from typing import Dict, Iterator, Mapping, Optional

from ..model.topology import Destination


ASSIST_STARTING = "starting"
ASSIST_ENABLED = "enabled"
ASSIST_STOPPING = "stopping"
ASSIST_UNCERTAIN = "uncertain"
# TIP-02 §3: the ACE 2 ended a tip-shaping rollback assist with `assist_error`; the tip-shaping
# thread clears it after the run's barrier. Not a fault, not listed as an alert.
ASSIST_DROPPED = "dropped"


@dataclass(frozen=True)
class AssistOwnerStatus:
    owner_id: str
    head: str
    unit: str
    slot: int
    session: int
    state: str
    reason: str
    mode: str
    direction: str
    regulation: str
    edge_stop: bool

    def as_dict(self) -> dict:
        result = {
            "id": self.owner_id, "head": self.head, "unit": self.unit,
            "slot": self.slot, "session": self.session, "state": self.state,
            "reason": self.reason,
            "mode": self.mode, "direction": self.direction,
            "regulation": self.regulation,
        }
        if self.edge_stop:
            result["edge_stop"] = True
        return result


@dataclass
class AssistOwner(MutableMapping):
    """One assist session. Compatibility mapping methods are test/migration-only."""
    owner_id: str
    head: str
    unit: str
    slot: int
    session: int
    state: str
    reason: str
    destination: Destination
    mode: str = "buffer"
    direction: str = "feed"
    regulation: str = "device buffer; no length bound or USB-loss guarantee"
    edge_stop_issued: bool = False
    abort_scope: Optional[str] = None
    # A selection that borrowed this (persistent) owner's lease drives it until it hands it back.
    borrowed_by: Optional[str] = None
    # The slot ran out while feeding a loaded head: the print continues to the head sensor.
    spent: bool = False
    # TIP-02 §3: armed by tip shaping (a rollback assist); its ASSIST_READY seen; the evidence of an
    # `assist_error` ending (plain JSON values); whether its one clear was tried; and, when it could
    # not be cleared, the warning a person reads (ids inside; the binding relabels them).
    tip_shaping: bool = False
    ready_seen: bool = False
    dropped: Optional[dict] = None
    clear_tried: bool = False
    warning: str = ""
    # The token of the last assist-off `_stop_buffer` sent, and the state it stopped from (§3.3).
    stop_token: str = ""
    stopped_from: str = ""
    # The tip-shaping thread's clear is in flight: no other path stops or settles this owner (M2).
    clearing: bool = False

    _LEGACY = {
        "id": "owner_id", "edge_stop": "edge_stop_issued", "parent": "abort_scope",
    }

    def _attr(self, key):
        return self._LEGACY.get(key, key)

    def __getitem__(self, key):
        attr = self._attr(key)
        if not hasattr(self, attr):
            raise KeyError(key)
        return getattr(self, attr)

    def __setitem__(self, key, value):
        attr = self._attr(key)
        if not hasattr(self, attr):
            raise KeyError(key)
        setattr(self, attr, value)

    def __delitem__(self, key):
        raise TypeError("AssistOwner fields cannot be deleted")

    def __iter__(self) -> Iterator[str]:
        return iter(("id", "head", "unit", "slot", "session", "state", "reason",
                     "destination", "mode", "direction", "regulation",
                     "edge_stop", "parent"))

    def __len__(self):
        return 13

    def status(self) -> AssistOwnerStatus:
        return AssistOwnerStatus(
            self.owner_id, self.head, self.unit, self.slot, self.session, self.state,
            self.reason, self.mode, self.direction, self.regulation,
            self.edge_stop_issued,
        )

    @classmethod
    def from_mapping(cls, value: Mapping):
        return cls(
            owner_id=value["id"], head=value["head"], unit=value["unit"],
            slot=value["slot"], session=value.get("session", 0),
            state=value.get("state", ASSIST_STARTING), reason=value.get("reason", ""),
            destination=value.get("destination"),
            mode=value.get("mode", "buffer"), direction=value.get("direction", "feed"),
            regulation=value.get("regulation", "device buffer; no length bound or USB-loss guarantee"),
            edge_stop_issued=value.get("edge_stop", False), abort_scope=value.get("parent"),
        )


class AssistOwners(MutableMapping):
    """The sole head-keyed registry for assist sessions."""
    def __init__(self):
        self._owners = {}  # type: Dict[str, AssistOwner]

    def __getitem__(self, head):
        return self._owners[head]

    def __setitem__(self, head, owner):
        if not isinstance(owner, AssistOwner):
            owner = AssistOwner.from_mapping(owner)
        if owner.head != head:
            raise ValueError("assist owner head does not match registry key")
        self._owners[head] = owner

    def __delitem__(self, head):
        del self._owners[head]

    def __iter__(self):
        return iter(self._owners)

    def __len__(self):
        return len(self._owners)

    def create(self, **fields) -> AssistOwner:
        owner = AssistOwner(**fields)
        self[owner.head] = owner
        return owner

    def status(self) -> dict:
        return {head: owner.status().as_dict() for head, owner in self._owners.items()}

    def in_abort_scope(self, op_id):
        return [owner for owner in self._owners.values() if owner.abort_scope == op_id]

    def handoff(self, head):
        owner = self._owners.get(head)
        if owner is not None:
            owner.abort_scope = None
            owner.borrowed_by = None
