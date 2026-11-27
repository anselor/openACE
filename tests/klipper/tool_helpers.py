"""Test helpers for the tools-are-routes model (2026-09-24).

`OPENACE_WIRE` and `OPENACE_MAP_DEFAULT` are gone: a tool IS the route, so there is no separate wiring
step, and with no wiring table there is nothing for a default map to enumerate. Many tests were written
against those commands and depend on the TOOL NUMBERS the default map produced, so this defines the same
tools, in the same order, explicitly -- each head in configuration order with its slots sorted, then every
head with no slot, loaded by hand.

This is a test convenience only. openACE itself never infers which head a slot reaches.
"""


def define_tools(gcode, heads, routes):
    """Define tools the way the removed OPENACE_MAP_DEFAULT numbered them.

    `heads` is every configured head id, in configuration order. `routes` maps a head to the ACE slots
    that feed it, e.g. {"h0": [("ace0", 0), ("ace0", 1)]}. A head with no routes gets one hand-fed tool.
    Returns {tool_number: (head, unit, slot)} so a test can see what it got.
    """
    made, tool = {}, 0
    for head in heads:
        for unit, slot in sorted(routes.get(head, ())):
            gcode.run("OPENACE_MAP_TOOL TOOL=%d HEAD=%s UNIT=%s SLOT=%d" % (tool, head, unit, slot))
            made[tool] = (head, unit, slot)
            tool += 1
    for head in heads:
        if not routes.get(head):
            gcode.run("OPENACE_MAP_TOOL TOOL=%d HEAD=%s" % (tool, head))
            made[tool] = (head, None, None)
            tool += 1
    return made


def heads_of(obj):
    """The host's configured heads, in configuration order."""
    return list(obj.store.topology.heads)
