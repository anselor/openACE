"""Wiring-change invariants (spec section 1). Pure, stateless checks against a proposed post-change
topology; the phase-2 OPENACE_WIRE/OPENACE_UNWIRE commands must call check_wiring_change before
committing any topology edit and refuse the edit if it returns any violation."""
from typing import Iterable, List, Tuple, Union

from .loaded import LoadedRegistry
from .maps import DefaultToolMap
from .topology import Topology


def check_wiring_change(topology_after: Topology, default_map: DefaultToolMap, loaded: LoadedRegistry,
                        job_active: bool,
                        busy_heads: Iterable[Union[str, Tuple[str, str]]]) -> List[str]:
    """Return human-readable violations of the spec section 1 wiring invariants for the proposed
    `topology_after`, or [] if the change is safe to commit. Checks, in order:
    - a head currently loaded from a slot that no longer feeds it under `topology_after`;
    - a default-map entry whose destination no longer exists under `topology_after`;
    - any change while a job map is active (`job_active`);
    - any change touching a busy head (`busy_heads`).

    A `busy_heads` entry is either a head id or a `(head, reason)` pair. The pair form lets the caller
    say WHY the head is busy -- reserved by an operation, or fed by a unit whose stop is unconfirmed --
    so the refusal names something the operator can act on instead of a generic "in progress".
    """
    violations = []  # type: List[str]
    for head, load in loaded.all().items():
        if load.state != "loaded" or load.destination is None or load.destination.is_direct:
            continue
        d = load.destination
        if topology_after.head_for_slot(d.unit, d.slot) != head:
            violations.append("head %s is currently loaded from %s:%d, which would no longer feed it; "
                              "unload %s before this change" % (head, d.unit, d.slot, head))
    for tool, d in sorted(default_map.assigned().items()):
        if not topology_after.has_destination(d):
            violations.append("default map T%d -> %s would no longer be a valid destination" % (tool, d))
    if job_active:
        violations.append("a job map is active; wiring changes are rejected until the job completes or is cleared")
    for entry in sorted(set(busy_heads)):
        head, reason = entry if isinstance(entry, tuple) else (entry, "has a load/unload/swap in progress")
        violations.append("head %s %s; wiring changes are rejected until it is released" % (head, reason))
    return violations
