import pytest
from openace.coordinator.temp_policy import route_temp_command


def test_no_tool_argument_passes_through(rig):
    a = route_temp_command(None, 200, False, 0, "h0", None, rig["default"], "standard")
    assert a.kind == "passthrough"


def test_standard_policy_applies_immediately_to_resolved_head(rig):
    a = route_temp_command(1, 230, True, 0, "h0", None, rig["default"], "standard")   # T1 -> h0 (same head as T0)
    assert a.kind == "apply" and a.head == "h0" and a.target == 230 and a.wait is True


def test_defer_policy_defers_only_same_head_other_tool(rig):
    a = route_temp_command(1, 230, True, 0, "h0", None, rig["default"], "defer_same_head")
    assert a.kind == "defer" and a.head == "h0" and a.wait is False
    b = route_temp_command(0, 230, True, 0, "h0", None, rig["default"], "defer_same_head")   # current tool
    assert b.kind == "apply" and b.wait is True
    c = route_temp_command(2, 230, True, 0, "h0", None, rig["default"], "defer_same_head")   # other head
    assert c.kind == "apply" and c.head == "h1" and c.wait is True


def test_unassigned_tool_is_an_error(rig):
    with pytest.raises(ValueError, match="T9"):
        route_temp_command(9, 200, False, 0, "h0", None, rig["default"], "standard")
