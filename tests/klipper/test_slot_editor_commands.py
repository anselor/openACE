"""The forms the WM+ slot editor and unit setup send."""
from tests.klipper.test_full_extra import rig  # noqa: F401


def test_set_filament_for_a_slot_needs_no_head_and_ignores_screen_tokens(rig):
    r = rig()
    r.setup_map()
    r.run('OPENACE_SET_FILAMENT UNIT=ace0 SLOT=1 MATERIAL=PLA COLOR=00CCCC TEMP=220 VENDOR=ELEGOO '
          'COLOR_NAME=Teal TEMP_MIN=190 TEMP_MAX=230')
    identity = r.obj.store.identities["ace0:1"]
    assert identity.material == "PLA" and identity.color == "#00CCCC" and identity.vendor == "ELEGOO"


def test_editor_lookup_follows_edits_and_shares_the_ui_signal(rig):
    r = rig()
    r.setup_map()
    before = r.obj.editor_status.get_status()
    assert before["schema"] == 1 and "ace0" in before["units"]
    assert before["write_fence"] == 1 and before["tool_maps"] == 1
    assert before["max_virtual_tools"] >= 4 and before["units"]["ace0"]["unidentified"] is False
    assert "replacement" not in before["units"]["ace0"]
    assert r.obj.editor_status.get_status() is before                    # unchanged: same object
    r.run('OPENACE_SET_FILAMENT UNIT=ace0 SLOT=1 MATERIAL=PETG COLOR=112233 TEMP=240 VENDOR=Acme')
    after = r.obj.editor_status.get_status()
    assert after["revision"] > before["revision"]
    slot = after["units"]["ace0"]["slots"][1]
    assert slot["filament"]["material"] == "PETG" and slot["filament"]["temp"] == 240
    assert slot["index"] == 1 and "head" in slot and isinstance(slot["tools"], list)
    assert r.obj._ui_content()["editor_revision"] == after["revision"]
    import json
    json.dumps(after)


def test_a_write_against_superseded_editor_data_is_refused(rig):
    import pytest
    from tests.klipper.fake_klippy import FakeCommandError
    r = rig()
    r.setup_map()
    read = r.obj.editor_status.get_status()
    r.run('OPENACE_SET_FILAMENT UNIT=ace0 SLOT=1 MATERIAL=PLA COLOR=00CCCC TEMP=220 '
          'EXPECT_SESSION=%s EXPECT_REVISION=%d' % (read["session"], read["revision"]))
    with pytest.raises(FakeCommandError, match="editor data changed"):
        r.run('OPENACE_SET_FILAMENT UNIT=ace0 SLOT=1 MATERIAL=PETG COLOR=00CCCC TEMP=240 '
              'EXPECT_SESSION=%s EXPECT_REVISION=%d' % (read["session"], read["revision"]))
    assert r.obj.store.identities["ace0:1"].material == "PLA"
    with pytest.raises(FakeCommandError, match="earlier session"):
        r.run('OPENACE_SET_FILAMENT UNIT=ace0 SLOT=1 MATERIAL=PETG COLOR=00CCCC TEMP=240 EXPECT_SESSION=nope')


def test_tool_map_rows_commit_together_or_not_at_all(rig):
    r = rig()
    r.setup_map()
    before = dict(r.obj.store.default_map.assigned())
    revision = r.obj.store.config_revision
    stale = r.obj.tool_maps.apply(revision - 1, [{"tool": 9, "head": "h0", "unit": "ace0", "slot": 0}])
    assert stale["ok"] is False and stale["state"] == "refused" and "changed since" in stale["reason"]
    bad = r.obj.tool_maps.apply(revision, [{"tool": 9, "head": "h0", "unit": "ace0", "slot": 0},
                                           {"tool": 10, "head": "nope", "unit": None, "slot": None}])
    assert bad["ok"] is False and dict(r.obj.store.default_map.assigned()) == before
    tool = sorted(before)[0]
    good = r.obj.tool_maps.apply(revision, [{"tool": tool, "remove": True}])
    assert good["ok"] and good["state"] == "committed" and good["config_revision"] == revision + 1
    assert tool not in r.obj.store.default_map.assigned()
