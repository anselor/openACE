"""TIP-01 step 9: the tip-profile commands through the booted extra (T4 refusals with reasons, per
head; T11 saved state across a restart; delete refused while chosen)."""
import json

import pytest

from tests.klipper.fake_klippy import FakeCommandError
from tests.klipper.test_full_extra import Rig, rig  # noqa: F401


def get(r, name=None):
    gcode = r.printer.lookup_object("gcode")
    start = len(gcode.responses)
    r.run("OPENACE_TIP_PROFILE_GET" + (" NAME=%s" % name if name else ""))
    return json.loads(gcode.responses[start])


def refused(r, line, fragment):
    with pytest.raises(FakeCommandError) as excinfo:
        r.run(line)
    assert fragment in str(excinfo.value), str(excinfo.value)
    return str(excinfo.value)


def test_set_get_select_and_delete(rig):
    r = rig()
    r.run('OPENACE_TIP_PROFILE_SET NAME=slowpla FROM=recipe:pla TEMP=235')
    one = get(r, "slowpla")
    assert one["moves"] == "20@400,10@1500,-35@3000,-5@50,25@1000,15@1500,|,-35@3300,-5@25,-100@1500"
    assert one["unload_temp_c"] == 235 and one["net_retract_mm"] == 110 and one["builtin"] is False
    r.run('OPENACE_TIP_PROFILE_SET NAME=slowpla MOVES="10@600,|,-40@2000,-5@40,-80@1500"')
    assert get(r, "slowpla")["net_retract_mm"] == 115 and get(r, "slowpla")["unload_temp_c"] == 235
    revision = get(r)["profiles_revision"]
    r.run("OPENACE_TIP_SELECT MATERIAL=PLA PROFILE=slowpla")
    r.run("OPENACE_TIP_SELECT SLOT=A2 PROFILE=recipe:abs")
    r.run("OPENACE_TIP_SELECT HEAD=2 PROFILE=slowpla")
    doc = get(r)
    assert doc["profiles_revision"] == revision + 3                      # selections bump it too
    assert doc["material_map"]["PLA"] == "slowpla" and doc["material_map"]["PETG"] == "recipe:petg"
    assert doc["slots"] == {"A2": "recipe:abs"} and doc["heads"] == {"Head 2": "slowpla"}
    message = refused(r, "OPENACE_TIP_PROFILE_DELETE NAME=slowpla", "still chosen for PLA, Head 2")
    assert "ace0" not in message and "h1" not in message                  # plain labels only
    r.run("OPENACE_TIP_SELECT MATERIAL=PLA PROFILE=DEFAULT")
    r.run("OPENACE_TIP_SELECT HEAD=h1 PROFILE=DEFAULT")
    r.run("OPENACE_TIP_PROFILE_DELETE NAME=slowpla")
    assert "slowpla" not in [p["name"] for p in get(r)["profiles"]]
    refused(r, "OPENACE_TIP_PROFILE_DELETE NAME=recipe:pla", "cannot be deleted")


@pytest.mark.parametrize("line,fragment", [
    ('OPENACE_TIP_PROFILE_SET NAME=recipe:x FROM=recipe:pla', "may not start with 'recipe:'"),
    ('OPENACE_TIP_PROFILE_SET NAME=Bad FROM=recipe:pla', "lower-case"),
    ('OPENACE_TIP_PROFILE_SET NAME=x', "needs its moves"),
    ('OPENACE_TIP_PROFILE_SET NAME=x MOVES="20@400"', "at least one retracting move"),
    ('OPENACE_TIP_PROFILE_SET NAME=x MOVES="-10@7000"', "10 to 6000 mm/min"),
    ('OPENACE_TIP_PROFILE_SET NAME=x MOVES="-200@600"', "at most 150 mm"),
    ('OPENACE_TIP_PROFILE_SET NAME=x MOVES="-10@600" TEMP=320', "outside 175..295 C"),
    ('OPENACE_TIP_PROFILE_SET NAME=x MOVES="-10 at 600"', "is not E@F"),
    ('OPENACE_TIP_PROFILE_SET NAME=x FROM=nothing', "no tip profile 'nothing'"),
    ('OPENACE_TIP_SELECT MATERIAL=PLA PROFILE=nothing', "no tip profile 'nothing'"),
    ('OPENACE_TIP_SELECT PROFILE=recipe:pla', "one MATERIAL=, SLOT= or HEAD="),
    ('OPENACE_TIP_SELECT HEAD=9 PROFILE=recipe:pla', "HEAD= must name a head"),
])
def test_refusals_name_their_reason_and_save_nothing(rig, line, fragment):
    r = rig()
    before = get(r)
    refused(r, line, fragment)
    assert get(r) == before


def test_per_head_limits_name_the_head_and_say_which_heads_were_not_checked(rig, monkeypatch):
    import tests.klipper.test_full_extra as full
    monkeypatch.setattr(full, "CFG", full.CFG.replace(
        "[extruder1]\nmin_extrude_temp: 175\nmax_extrude_only_distance: 1000",
        "[extruder1]\nmin_extrude_temp: 175\nmax_extrude_only_distance: 1000\nmax_extrude_only_velocity: 40"))
    assert "max_extrude_only_velocity: 40" in full.CFG
    r = rig()
    refused(r, 'OPENACE_TIP_PROFILE_SET NAME=fast MOVES="-40@3000,-40@1500"',
            "Head 2: move 1 (50 mm/s) is faster than max_extrude_only_velocity 40")
    r.obj.printer_actions.capture_mm["h1"] = 0                 # Head 2 cannot be checked now
    gcode = r.printer.lookup_object("gcode")
    start = len(gcode.responses)
    r.run('OPENACE_TIP_PROFILE_SET NAME=fast MOVES="-40@3000,-40@1500"')
    assert "not checked for Head 2: its capture distance is not set" in " ".join(gcode.responses[start:])


def test_t11_profiles_and_choices_survive_a_restart(rig, tmp_path):
    r = rig()
    r.run('OPENACE_TIP_PROFILE_SET NAME=mine MOVES="10@600,|,-40@2000,-80@1500" TEMP=240')
    r.run("OPENACE_TIP_SELECT SLOT=A1 PROFILE=mine")
    r.run("OPENACE_TIP_SELECT MATERIAL=PETG PROFILE=mine")
    before = get(r)
    r.close()
    again = Rig(tmp_path)                                       # the same saved-variables file
    try:
        after = get(again)
        assert after["slots"] == {"A1": "mine"} and after["material_map"]["PETG"] == "mine"
        assert [p for p in after["profiles"] if p["name"] == "mine"] == \
            [p for p in before["profiles"] if p["name"] == "mine"]
        assert after["profiles_revision"] == before["profiles_revision"]
        assert again.obj.coordinator.tip_book.slots == {"ace0:0": "mine"}
    finally:
        again.close()


def test_an_edit_of_the_running_profile_is_refused(rig):
    r = rig()
    r.obj.coordinator._tip_running = ("select-9", "h0", "recipe:pla")
    r.run('OPENACE_TIP_PROFILE_SET NAME=mine MOVES="-80@1500"')          # another profile: fine
    r.obj.coordinator._tip_running = ("select-9", "h0", "mine")
    refused(r, 'OPENACE_TIP_PROFILE_SET NAME=mine MOVES="-90@1500"', "being used on Head 1 right now")
    r.obj.coordinator._tip_running = None


# ------------------------------------------------------------------ T12 status
def test_t12_status_is_json_with_labels_and_no_move_lists(rig):
    import json as _json
    r = rig()
    r.run('OPENACE_TIP_PROFILE_SET NAME=mine MOVES="10@600,|,-40@2000,-80@1500"')
    r.run("OPENACE_TIP_SELECT SLOT=A2 PROFILE=mine")
    r.run("OPENACE_TIP_SELECT HEAD=2 PROFILE=recipe:abs")
    status = r.obj.get_status(0)
    tip = _json.loads(_json.dumps(status["tip_shaping"]))           # JSON only (the 2026-09-27 rule)
    assert tip["recipe_version"] == "v1" and tip["available"] is True
    assert not any("moves" in p for p in tip["profiles"])
    assert all(p["fan"] is None for p in tip["profiles"])
    pla = next(p for p in tip["profiles"] if p["name"] == "recipe:pla")
    assert pla == dict(pla, label="PLA (recipe v1)", builtin=True, net_retract_mm=110, forward_mm=70,
                       reverse_mm=180, unload_temp_c=None, duration_s=pla["duration_s"])
    mine = next(p for p in tip["profiles"] if p["name"] == "mine")
    assert mine["in_use_by"] == [{"kind": "slot", "id": "ace0:1", "label": "A2"}]
    abs_ = next(p for p in tip["profiles"] if p["name"] == "recipe:abs")
    assert {"kind": "head", "id": "h1", "label": "Head 2"} in abs_["in_use_by"]
    assert {"kind": "material", "id": "ABS", "label": "ABS"} in abs_["in_use_by"]
    assert tip["material_map"]["PLA"] == "recipe:pla" and tip["last"] is None
    heads = {h["id"]: h for h in status["heads"]}
    assert heads["h1"]["tip_profile"] == "recipe:abs" and heads["h0"]["tip_profile"] is None
    ui = r.obj.ui_status.get_status(0)
    slots = {s["label"]: s for u in ui["units"] for s in u["slots"]}
    assert slots["A2"]["tip_profile"] == "mine" and slots["A1"]["tip_profile"] is None
    assert {h["id"]: h["tip_profile"] for h in ui["heads"]}["h1"] == "recipe:abs"


def test_t12_in_use_by_is_built_once_per_revision(rig, monkeypatch):
    r = rig()
    calls = []
    real = r.obj.tip_book.in_use_by
    monkeypatch.setattr(r.obj.tip_book, "in_use_by", lambda name: (calls.append(name), real(name))[1])
    r.obj.get_status(0)
    first = len(calls)
    r.obj.get_status(0)
    r.obj.get_status(0)
    assert len(calls) == first                                     # no per-poll scan
    revision = r.obj.get_status(0)["tip_shaping"]["profiles_revision"]
    r.run("OPENACE_TIP_SELECT MATERIAL=PLA PROFILE=recipe:abs")    # a selection bumps the revision
    assert r.obj.get_status(0)["tip_shaping"]["profiles_revision"] == revision + 1
    assert len(calls) > first
