"""Route-change invariants for edits to the persistent tool table."""
from typing import Iterable, List, Tuple, Union

from .loaded import LoadedRegistry
from .topology import Topology


def check_route_change(topology_before: Topology, topology_after: Topology, loaded: LoadedRegistry,
                       job_active: bool,
                       busy_heads: Iterable[Union[str, Tuple[str, str]]]) -> List[str]:
    """Return human-readable violations of the spec section 1 wiring invariants for the proposed
    `topology_after`, or [] if the change is safe to commit. Checks, in order:
    - a head currently loaded from a slot that no longer feeds it under `topology_after`;
    - any change while a job map is active (`job_active`);
    - any changed head that is busy (`busy_heads`).

    A `busy_heads` entry is either a head id or a `(head, reason)` pair. The pair form lets the caller
    say WHY the head is busy -- reserved by an operation, or fed by a unit whose stop is unconfirmed --
    so the refusal names something the operator can act on instead of a generic "in progress".
    """
    violations = []  # type: List[str]
    for head, load in loaded.all().items():
        if load.state != "loaded" or load.destination is None:
            continue
        d = load.destination
        if not topology_after.has_destination(d):
            source = "manual feed" if d.is_direct else "%s:%d" % (d.unit, d.slot)
            violations.append("head %s is currently loaded from %s, whose tool route would be removed; "
                              "unload %s before this change" % (head, source, head))
    before = {h: frozenset(d for d in topology_before.destinations() if d.head == h)
              for h in topology_before.heads}
    after = {h: frozenset(d for d in topology_after.destinations() if d.head == h)
             for h in topology_after.heads}
    changed = {h for h in set(before) | set(after) if before.get(h, frozenset()) != after.get(h, frozenset())}
    if job_active:
        violations.append("a job map is active; wiring changes are rejected until the job completes or is cleared")
    for entry in sorted(set(busy_heads)):
        head, reason = entry if isinstance(entry, tuple) else (entry, "has a load/unload/swap in progress")
        if head in changed:
            violations.append("head %s %s; route changes are rejected until it is released" % (head, reason))
    return violations
