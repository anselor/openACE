"""The contract fixtures are what the producer emits: regenerate with OPENACE_WRITE_FIXTURES=1."""
import json
import os
from pathlib import Path

from openace.binding.ui_status import UiPublication, build_ui
from openace.model.loaded import Evidence, FilamentIdentity, HeadLoad
from openace.model.topology import Destination

FIXTURES = Path(__file__).resolve().parents[2] / "docs" / "contracts" / "openace-status-v1"
GREEN = FilamentIdentity("PLA", "#008060", 220, 0, "", None, None, "user", "eSUN", "", "Green")
TEAL = FilamentIdentity("PLA", "#00CCCC", 220, 0, "", None, None, "user", "ELEGOO", "", "Teal")
RED = FilamentIdentity("PLA", "#CD001A", 220, 0, "", None, None, "user", "IC3D", "", "Red")
CLEAR = FilamentIdentity("PLA", "#FFFFFF00", 210, 0, "", None, None, "user", "Generic", "", "Clear")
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
    loaded.set("h0", HeadLoad.loaded(Destination("h0"), RED, Evidence.TOOLHEAD_SENSOR))
    loaded.commit_load("h1", HeadLoad.loaded(G, GREEN, Evidence.BOTH))
    # COLOR-01: A4 (presence unknown, so its record shows) holds clear filament: #FFFFFF + transparent.
    idle = check("openace_ui.idle.json",
                 scene(ui_rig, identities={"ace0:0": GREEN, "ace0:1": TEAL, "ace0:3": CLEAR, "h0": RED}), 7)
    slots = idle["units"][0]["slots"]
    assert (slots[3]["color"], slots[3]["transparent"]) == ("#FFFFFF", True)
    assert (slots[0]["transparent"], slots[2]["transparent"]) == (False, False)
    assert idle["busy"] is None and idle["attention"] is None
    # PURGE-02 §D: the filament last through each nozzle; unknown is all null and known false.
    rows = {h["id"]: h for h in idle["heads"]}
    assert rows["h1"]["last_through"] == {"material": "PLA", "color": "#008060", "transparent": False,
                                          "additional_colors": [], "appearance": None, "nozzle_temp": 220,
                                          "known": True}
    assert rows["h0"]["last_through"]["known"] is False and rows["h0"]["last_through"]["color"] is None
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
    assert paused["job"] == {"active": True, "paused_tool": 2, "resuming": None}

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


def test_a_strand_no_longer_held_by_its_slot_is_standing_attention(ui_rig):
    ui_rig["store"].loaded.mark_in_transit("h1", T, TEAL)
    doc = check("openace_ui.slot_empty.json", scene(
        ui_rig, presence={"ace0:0": True, "ace0:1": False, "ace0:2": False, "ace0:3": None}), 15)
    assert doc["attention"]["code"] == "slot_empty" and doc["attention"]["head"] == "h1"
    assert doc["attention"]["resume"] is False and doc["tools"]["2"]["blocked"] == "slot_empty"


def test_a_spool_running_out_at_the_ace_mid_print_says_what_happens_next(ui_rig):
    """Owner, 2026-11-27: an alert that the runout was detected, and the action the printer will take."""
    ui_rig["store"].loaded.set("h1", HeadLoad.loaded(T, TEAL, Evidence.BOTH))
    doc = check("openace_ui.runout_pending.json", scene(
        ui_rig, job_active=True, presence={"ace0:0": True, "ace0:1": False, "ace0:2": False, "ace0:3": None}), 16)
    a = doc["attention"]
    assert a["code"] == "runout_pending" and a["head"] == "h1" and a["source"] == "ace0:1"
    assert a["resume"] is False and a["next"] == "pause" and "pauses for a new spool" in a["message"]
    # A replacement pushed into the slot before the tail reaches the head: it will be loaded and the
    # print continues, with no RESUME.
    refilled = scene(ui_rig, job_active=True, spent=["ace0:1"])
    r = refilled["attention"]
    assert r["code"] == "runout_pending" and r["next"] == "load" and "loads the new spool" in r["message"]
    # ... and a slot that never ran out says nothing.
    assert scene(ui_rig, job_active=True)["attention"] is None
    # Outside a print an empty slot under a loaded head is not a runout in progress.
    idle = scene(ui_rig, presence={"ace0:0": True, "ace0:1": False, "ace0:2": False, "ace0:3": None})
    assert idle["attention"] is None


def test_a_pause_names_the_source_the_print_was_using_not_the_configured_one(ui_rig):
    """WM+ review, 2026-11-27: the job mapped T1 to slot 2, the configured map says slot 1, and the
    paused attention told the operator to look at slot 1."""
    doc = check("openace_ui.paused_job_map.json", scene(
        ui_rig, job_active=True, job_tools={1: T},
        paused={"tool": 1, "stage": "feed", "head": "h1", "reason": "ace0:1 met resistance"}), 17)
    a = doc["attention"]
    assert a["source"] == "ace0:1" and a["tool"] == 1
    assert a["message"].startswith("Slot A2 is not feeding.") and "press Resume." in a["message"]
    assert "met resistance" not in a["message"] and "A2 met resistance" in a["detail"]   # detail, not the message


def test_endless_spool_names_the_slot_the_print_continues_on(ui_rig):
    """Owner, 2026-11-27: another slot on the head with the same maker, material and colour takes over."""
    from openace.binding.ui_status import same_filament_source
    ui_rig["store"].loaded.set("h1", HeadLoad.loaded(T, TEAL, Evidence.BOTH))
    presence = {"ace0:0": True, "ace0:1": False, "ace0:2": False, "ace0:3": None}
    same = {"ace0:0": TEAL, "ace0:1": TEAL, "h0": RED}          # slot 1 relabelled as the same Teal
    doc = check("openace_ui.runout_pending_endless.json",
                scene(ui_rig, job_active=True, presence=presence, identities=same), 18)
    a = doc["attention"]
    assert a["code"] == "runout_pending" and a["next"] == "load" and a["next_source"] == "ace0:0"
    assert "then loads A1, which holds the same filament" in a["message"]
    wiring = ui_rig["store"].topology.wiring
    assert same_filament_source("ace0:1", wiring, {"ace0:0": GREEN, "ace0:1": TEAL}, presence) is None   # other colour
    assert same_filament_source("ace0:1", wiring, same, dict(presence, **{"ace0:0": False})) is None      # not present


def test_an_empty_slot_shows_no_filament_details(ui_rig):
    """Owner, 2026-11-27: the last filament's details are kept as the editing default, but shown on an
    empty slot they "would be kind of a lie"."""
    doc = scene(ui_rig, presence={"ace0:0": True, "ace0:1": False, "ace0:2": False, "ace0:3": None})
    slots = doc["units"][0]["slots"]
    assert slots[0]["material"] == "PLA" and slots[0]["color"] == "#008060"
    assert slots[1]["present"] is False and slots[1]["material"] == "" and slots[1]["color"] == "" and slots[1]["temp"] == 0


def test_an_unload_that_did_not_clear_the_head_says_what_to_do_first(ui_rig):
    """Owner, 2026-11-27: "inlet did not provide a fresh clear edge within reverse envelope ..." was
    what the screen showed when a spool could not take its filament back."""
    ui_rig["store"].loaded.mark_in_transit("h1", G, GREEN, outgoing=True)
    doc = check("openace_ui.unload_stuck.json", scene(
        ui_rig, job_active=True, job_tools={2: T},
        paused={"tool": 2, "stage": "unload", "head": "h1",
                "reason": "inlet did not provide a fresh clear edge within reverse envelope (118 mm; head "
                          "sensor on h1 reads present after extruder 118 mm, ACE 0 mm commanded)"}), 19)
    m = doc["attention"]["message"]
    assert doc["attention"]["code"] == "unload_stuck"
    assert m.startswith("Head 2 could not unload the filament from A1: it is still at the head.")
    assert m.endswith("then press Resume.") and "Details" not in m and "inlet" not in m
    assert "by hand" not in m                                  # RB-28: never "pull it back by hand"
    assert "inlet did not" in doc["attention"]["detail"] and "Head 2 reads present" in doc["attention"]["detail"]


def test_the_retained_filament_alert_is_the_screen_message(ui_rig):
    """RB-28 P2: after the pull-back and the purge, the alert itself is the message; what openACE
    measured stays in `detail`."""
    ui_rig["store"].loaded.mark_in_transit("h1", G, GREEN, outgoing=True)
    reason = ("head h1 still reads filament after pulling ace0:1 back and purging 100 mm. There may be "
              "broken filament in head h1's tube, or head h1's filament sensor may be faulty. Check them, "
              "then press Resume (what openACE saw: inlet sensor still reads present after 50 mm)")
    doc = scene(ui_rig, job_active=True, job_tools={2: T},
                paused={"tool": 2, "stage": "retained", "head": "h1", "reason": reason})
    m = doc["attention"]["message"]
    assert doc["attention"]["code"] == "unload_stuck"
    assert "broken filament" in m and "sensor may be faulty" in m and m.endswith("press Resume.")
    assert "what openACE saw" not in m and "50 mm" in doc["attention"]["detail"]
    # Keyed on the stage, not the words: the same text under the plain `unload` stage is not promoted.
    plain = scene(ui_rig, job_active=True, job_tools={2: T},
                  paused={"tool": 2, "stage": "unload", "head": "h1", "reason": reason})
    assert "could not unload" in plain["attention"]["message"]
    unreadable = scene(ui_rig, job_active=True, job_tools={2: T},
                       paused={"tool": 2, "stage": "sensor_unreadable", "head": "h1",
                               "reason": "head h1's filament sensor cannot be read. Check it, then press Resume"})
    assert unreadable["attention"]["code"] == "unload_stuck"
    assert unreadable["attention"]["message"] == "Head 2's filament sensor cannot be read. Check it, then press Resume."


def test_identification_and_hand_loaded_pauses_have_their_codes(ui_rig):
    for stage, code in (("identify", "unknown_filament"), ("hand_loaded", "hand_loaded")):
        doc = scene(ui_rig, job_active=True, job_tools={2: T},
                    paused={"tool": 2, "stage": stage, "head": "h1", "reason": "x"})
        assert doc["attention"]["code"] == code


def test_a_swap_that_failed_because_the_unit_dropped_says_the_unit_is_disconnected(ui_rig):
    """Owner on hardware, 2026-11-28: the ACE was unplugged mid-swap and the screen said "could not
    unload ... check that its spool can turn", with the internal failure text after it. The cause is the
    link; say that, and say when it is back."""
    paused = {"tool": 2, "stage": "unload", "head": "h1", "unit_lost": "ace0",
              "reason": "ACE reverse failed: cancelled; stop unconfirmed; run OPENACE_RECOVER"}
    down = scene(ui_rig, job_active=True, paused=paused, connected={"ace0": False})["attention"]
    assert down["code"] == "unit_disconnected" and down["resume"] is False   # nothing to resume until it is back
    assert down["message"].startswith("ACE A is disconnected. Check its USB cable and its power") and "OPENACE_RECOVER" not in down["message"]
    assert "ACE reverse failed" in down["detail"]
    back = scene(ui_rig, job_active=True, paused=paused, connected={"ace0": True})["attention"]
    assert back["code"] == "unit_disconnected" and back["message"] == "ACE A reconnected. Press Resume to continue."
    assert back["resume"] is True
    # a unit removed while paused is nothing to wait for
    assert scene(ui_rig, job_active=True, paused=paused, connected={})["attention"]["resume"] is True


def test_a_slot_waiting_at_the_hub_says_so(ui_rig):
    """RB-25 (owner decision 2026-11-30 point 4): openACE remembers whether each slot is at the hub or
    at home; the screen shows "Waiting at hub" for `position` "hub"."""
    loaded = ui_rig["store"].loaded
    loaded.set("h1", HeadLoad.loaded(T, TEAL, Evidence.BOTH))
    loaded.set_parked(G, 1150.0, exact=True)                  # Green pulled back to just behind the hub
    doc = check("openace_ui.slot_at_hub.json", scene(ui_rig), 17)
    slots = {s["label"]: s["position"] for s in doc["units"][0]["slots"]}
    assert slots == {"A1": "hub", "A2": "rest", "A3": "rest", "A4": "rest"}
    assert "slot_position" in doc["features"]
    loaded.set_parked(G, None)
    assert {s["label"]: s["position"] for s in scene(ui_rig)["units"][0]["slots"]}["A1"] == "unknown"
    loaded.clear_parked(G)
    assert all(s["position"] == "rest" for s in scene(ui_rig)["units"][0]["slots"])


def test_the_held_unload_text_is_the_screen_message(ui_rig):
    """UNLOAD-01 case (c): nothing was pushed forward; the coordinator's evidence text is the message,
    under the same `unload_stuck` code, worded with labels, never the generic spool-can-turn line."""
    ui_rig["store"].loaded.mark_in_transit("h1", G, GREEN, outgoing=True)
    reason = ("head h1 could not unload ace0:1: the filament did not come back. The extruder pulled back 70 mm "
              "over 2 tries, ace0:1's encoder measured 0 mm, and head h1's filament sensor read filament the "
              "whole time. Possible causes: filament held at the nozzle (a blob or swollen tip), filament held "
              "in the tube between ace0:1 and head h1, the extruder slipping on the filament, or head h1's "
              "filament sensor. Nothing was pushed forward. Check head h1 and ace0:1's tube, then press "
              "Resume to try again")
    doc = scene(ui_rig, job_active=True, job_tools={2: T},
                paused={"tool": 2, "stage": "held", "head": "h1", "reason": reason})
    m = doc["attention"]["message"]
    assert doc["attention"]["code"] == "unload_stuck"
    assert m.startswith("Head 2 could not unload A2: the filament did not come back."), m
    assert "Nothing was pushed forward" in m and m.endswith("press Resume to try again."), m
    assert "spool can turn" not in m and "ace0" not in m and "h1" not in m, m
