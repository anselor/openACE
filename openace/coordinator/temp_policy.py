"""Decision function behind the M104/M109 wrapper (spec section 2 consensus 2026-09-13)."""
from dataclasses import dataclass
from typing import Optional

from ..model.maps import DefaultToolMap, JobMap, resolve


@dataclass(frozen=True)
class TempAction:
    kind: str            # "apply" | "defer" | "passthrough"
    head: Optional[str]
    target: float
    wait: bool


def route_temp_command(tool: Optional[int], target: float, wait: bool, current_tool: Optional[int],
                       active_head: Optional[str], job: Optional[JobMap], default: DefaultToolMap,
                       policy: str) -> TempAction:
    if tool is None:
        return TempAction("passthrough", None, target, wait)
    d = resolve(tool, job, default)
    if d is None:
        raise ValueError("T%d is unassigned" % tool)
    if policy == "defer_same_head" and d.head == active_head and tool != current_tool:
        return TempAction("defer", d.head, target, False)
    return TempAction("apply", d.head, target, wait)
