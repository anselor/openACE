"""The static declaration WM+'s offline preflight reads (agreed 2026-11-27): the rebuild speaks the
compact v1 status contract and offers none of the old in-process service objects."""
import json
import os

import openace


def test_the_marker_declares_the_v1_contract_and_no_legacy_interfaces():
    path = os.path.join(os.path.dirname(openace.__file__), "compatibility.json")
    assert json.load(open(path)) == {
        "schema_version": 1, "product": "openace", "target": "zr_ultra",
        "status_contract": "openace-status-v1", "legacy_interfaces": []}
