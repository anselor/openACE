"""RB-29: nothing was published before R1, so no pre-release alias or compatibility path survives."""
import dataclasses
from collections.abc import Mapping

import pytest

from openace.coordinator.assist_state import AssistOwner, AssistOwners, ASSIST_ENABLED
from openace.interfaces.types import HeadCapabilities


def _owner():
    return AssistOwner("o1", "h0", "ace0", 0, 1, ASSIST_ENABLED, "", None)


def test_assist_owner_is_a_record_not_a_mapping():
    owner = _owner()
    assert not isinstance(owner, Mapping)
    with pytest.raises(TypeError):
        owner["id"]
    assert not hasattr(AssistOwner, "from_mapping")


def test_assist_owners_registry_takes_only_owner_records():
    owners = AssistOwners()
    with pytest.raises(TypeError):
        owners["h0"] = {"id": "o1", "head": "h0", "unit": "ace0", "slot": 0}
    owners["h0"] = _owner()
    assert owners["h0"].owner_id == "o1"


def test_head_capability_is_named_heat_while_parked():
    names = {f.name for f in dataclasses.fields(HeadCapabilities)}
    assert "heat_while_parked" in names and "heat_while_docked" not in names
