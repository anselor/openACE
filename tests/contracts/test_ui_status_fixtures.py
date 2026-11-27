"""The contract fixtures are what the producer emits: regenerate with OPENACE_WRITE_FIXTURES=1."""
import json
import os
from pathlib import Path

from openace.binding.ui_status import UiPublication, build_ui
from openace.model.loaded import Evidence, FilamentIdentity, HeadLoad
from openace.model.topology import Destination

FIXTURES = Path(__file__).resolve().parents[2] / "docs" / "contracts" / "wmplus-status-v1"
GREEN = FilamentIdentity("PLA", "#008060", 220, 0, "", None, None, "user", "eSUN", "", "Green")
TEAL = FilamentIdentity("PLA", "#00CCCC", 220, 0, "", None, None, "user", "ELEGOO", "", "Teal")
RED = FilamentIdentity("PLA", "#CD001A", 220, 0, "", None, None, "user", "IC3D", "", "Red")
G, T = Destination("h1", "ace0", 0), Destination("h1", "ace0", 1)


def scene(rig, **over):
    """The printer as installed: Head 2 (h1) fed by ace0 slots 0 and 1 through a hub, h0 hand-fed."""
    store = rig["store"]
    args = dict(session="268000", config_revision=3, store=store, operation=None, job_active=False,
                paused=None, connected={"ace0": True},
                presence={"ace0:0": True, "ace0:1": True, "ace0:2": False, "ace0:3": None},
                sensors={"h0": True, "h1": True}, identities={"ace0:0": GREEN, "ace0:1": TEAL, "h0": RED},
                dryer_units=["ace0"], alerts=[], editor_revision=4)
    args.update(over)
    return build_ui(**args)


def check(name, content, revision):
    doc = dict(content, revision=revision)
    path = FIXTURES / name
    text = json.dumps(doc, indent=2, sort_keys=True) + "\n"
    if os.environ.get("OPENACE_WRITE_FIXTURES"):
        path.write_text(text)
    assert json.loads(path.read_text()) == doc, "regenerate %s with OPENACE_WRITE_FIXTURES=1" % name
    return doc


def test_openace_ui_fixtures(ui_rig):
    loaded = ui_rig["store"].loaded
    loaded.set("h0", HeadLoad.loaded(Destination("h0"), RED, Evidence.USER_CONFIRMED))
    loaded.set("h1", HeadLoad.loaded(G, GREEN, Evidence.BOTH))
    idle = check("openace_ui.idle.json", scene(ui_rig), 7)
    assert idle["busy"] is None and idle["attention"] is None
    assert idle["tools"]["1"] == {"head": "h1", "source": "ace0:0"}      # usable: no `blocked` key

    loaded.mark_in_transit("h1", T, TEAL)
    running = check("openace_ui.running.json",
                    scene(ui_rig, operation="select T2", job_active=True, sensors={"h0": True, "h1": False},
                          job_tools={1: G, 2: T}), 9)
    # The active print map, published separately from the configured one.
    assert running["job"]["tools"] == {"1": {"head": "h1", "source": "ace0:0"},
                                       "2": {"head": "h1", "source": "ace0:1"}}
    assert "tools" not in idle["job"]
    assert running["busy"] == {"kind": "select", "head": "h1", "source": "ace0:1", "tool": 2}
    assert [h for h in running["heads"] if h["id"] == "h1"][0]["state"] == "in_transit"

    paused = check("openace_ui.paused.json", scene(
        ui_rig, job_active=True, sensors={"h0": True, "h1": False},
        paused={"tool": 2, "stage": "feed", "head": "h1",
                "reason": "ace0:1 met resistance before reaching the h1 inlet on 5 attempts; filament "
                          "pulled back; inspect the spool and path, then RESUME"}), 12)
    assert paused["attention"]["code"] == "feed_failed" and paused["attention"]["resume"] is True
    assert paused["job"] == {"active": True, "paused_tool": 2}

    down = check("openace_ui.disconnected.json", scene(ui_rig, connected={"ace0": False}), 13)
    assert down["units"][0]["connected"] is False
    assert all(slot["present"] is None for slot in down["units"][0]["slots"])
    assert down["tools"]["2"]["blocked"] == "unit_disconnected"
    assert down["attention"]["code"] == "unit_disconnected"


def test_revision_moves_only_when_content_changes(ui_rig):
    now = [0.0]
    content = [scene(ui_rig)]
    pub = UiPublication(lambda: content[0], lambda: now[0])
    first = pub.get_status()
    assert first["revision"] == 1
    now[0] += 1.0
    content[0] = scene(ui_rig)                       # rebuilt, identical
    assert pub.get_status() is first                 # same object: nothing to send
    now[0] += 1.0
    content[0] = scene(ui_rig, operation="unload h1")
    changed = pub.get_status()
    assert changed["revision"] == 2 and changed["busy"]["kind"] == "unload"
    now[0] += 0.1                                     # inside the minimum interval: not even rebuilt
    content[0] = scene(ui_rig)
    assert pub.get_status() is changed
