"""PURGE-01: the ZR-Ultra purge position is read from `save_variables.purge_position` at use time.

docs/design/2026-12-02-purge-position.md. The screen firmware writes `purge_position = [x, y]`
(default [-13.0, 285.0]); openACE copies a valid value into `_OPENACE_ZRU_PARK`'s `park_x`/`park_y`
right before every park and feed-position move, so a change needs no restart. An invalid value never
fails anything: the default is used, logged once, and published in status.
"""
import logging
import math

import pytest

from tests.klipper.test_zr_ultra_printer import build_rig, kinds
from openace.interfaces.types import EventKind

PARK = "gcode_macro _OPENACE_ZRU_PARK"
FEED = "gcode_macro _OPENACE_ZRU_FEED_POSITION"


@pytest.fixture
def make(tmp_path):
    made = []

    def build(**kwargs):
        r = build_rig(tmp_path, **kwargs)
        made.append(r)
        return r
    yield build
    for r in made:
        r["adapter"].stop()


def save(r, value):
    r["printer"].lookup_object("save_variables").allVariables["purge_position"] = value


def seen_at_park(r):
    """The park macro's variables AT THE MOMENT it runs (what its G0 would render)."""
    seen = []
    macro = r["printer"].lookup_object(PARK)
    macro.on_call = lambda gcmd: seen.append((macro.variables["park_x"], macro.variables["park_y"]))
    return seen


def park_ok(r, op="op-1:park"):
    result = r["adapter"].park("h0", op)
    assert result.ok
    assert not kinds(r["events"], EventKind.ACTION_FAILED)
    return result


def test_a_saved_purge_position_is_where_park_goes(make):
    r = make()
    save(r, [290.5, 150.0])
    seen = seen_at_park(r)
    park_ok(r)
    assert seen == [(290.5, 150.0)]
    assert r["adapter"].target_status()["purge_position"] == {
        "x": 290.5, "y": 150.0, "source": "saved", "problem": ""}


def test_no_saved_value_parks_at_the_default(make):
    r = make()
    seen = seen_at_park(r)
    park_ok(r)
    assert seen == [(-13.0, 285.0)]
    assert r["adapter"].target_status()["purge_position"] == {
        "x": -13.0, "y": 285.0, "source": "default", "problem": ""}


def test_no_save_variables_section_at_all_parks_at_the_default(make):
    r = make()
    del r["printer"].objects["save_variables"]
    seen = seen_at_park(r)
    park_ok(r)
    assert seen == [(-13.0, 285.0)]


def test_a_change_takes_effect_on_the_next_park_without_a_restart(make):
    r = make()
    seen = seen_at_park(r)
    park_ok(r, "op-1:park")
    save(r, [250, 60])
    park_ok(r, "op-2:park")
    save(r, [-13.0, 285.0])
    park_ok(r, "op-3:park")
    assert seen == [(-13.0, 285.0), (250.0, 60.0), (-13.0, 285.0)]


def test_at_park_compares_with_where_park_actually_went(make):
    r = make()
    save(r, [200.0, 120.0])
    park_ok(r)
    move = r["printer"].lookup_object("gcode_move")
    move.gcode_position[0], move.gcode_position[1] = 200.0, 120.0
    ok, why = r["adapter"].at_park("h0")
    assert ok, why
    # The screen changes the spot after the park: the tool is still where park left it.
    save(r, [-13.0, 285.0])
    ok, why = r["adapter"].at_park("h0")
    assert ok, why


@pytest.mark.parametrize("value, fragment", [
    ("[-13, 80]", "not a list of two numbers"),
    ([1.0], "not a list of two numbers"),
    ([1.0, 2.0, 3.0], "not a list of two numbers"),
    ({"x": 1, "y": 2}, "not a list of two numbers"),
    (None, "not a list of two numbers"),
    ([True, 80.0], "is not a number"),
    (["10", 80.0], "is not a number"),
    ([float("nan"), 80.0], "is not finite"),
    ([10.0, float("inf")], "is not finite"),
    ([301.0, 80.0], "X 301 is outside the travel limits -20..300"),
    ([-21.0, 80.0], "X -21 is outside the travel limits -20..300"),
    ([10.0, -0.5], "Y -0.5 is outside the travel limits 0..300"),
    ([10.0, 300.5], "Y 300.5 is outside the travel limits 0..300"),
])
def test_an_invalid_value_parks_at_the_default_and_fails_nothing(make, value, fragment):
    r = make()
    save(r, value)
    seen = seen_at_park(r)
    park_ok(r)
    assert seen == [(-13.0, 285.0)]
    status = r["adapter"].target_status()["purge_position"]
    assert (status["x"], status["y"], status["source"]) == (-13.0, 285.0, "default")
    assert fragment in status["problem"]
    assert status["problem"].startswith("purge_position ")


def test_the_travel_limits_are_inclusive(make):
    r = make()
    save(r, [300.0, 0.0])
    seen = seen_at_park(r)
    park_ok(r)
    assert seen == [(300.0, 0.0)]


def test_the_limits_apply_in_the_machine_frame_of_the_mounted_tool(make):
    """The value is a G-code coordinate (the macro's G0). A tool offset of +5 X puts G-code X 296 at
    machine X 301, past the 300 limit: Klipper would refuse that move, so openACE does not use it."""
    r = make()
    move = r["printer"].lookup_object("gcode_move")
    move.base_position[0] = 5.0
    save(r, [296.0, 80.0])
    seen = seen_at_park(r)
    park_ok(r)
    assert seen == [(-13.0, 285.0)]
    assert "X 296 is outside the travel limits -25..295" in r["adapter"].target_status()["purge_position"]["problem"]


def test_unreadable_limits_skip_the_range_check_only(make):
    r = make()
    del r["printer"].objects["toolhead"].axis_minimum
    save(r, [1000.0, 80.0])
    seen = seen_at_park(r)
    park_ok(r)
    assert seen == [(1000.0, 80.0)]
    save(r, [float("nan"), 80.0])
    park_ok(r, "op-2:park")
    assert seen[-1] == (-13.0, 285.0)


def test_an_invalid_value_is_logged_once_not_on_every_park(make, caplog):
    r = make()
    save(r, [999.0, 80.0])
    with caplog.at_level(logging.WARNING):
        park_ok(r, "op-1:park")
        park_ok(r, "op-2:park")
        park_ok(r, "op-3:park")
    lines = [rec.getMessage() for rec in caplog.records if "purge_position" in rec.getMessage()]
    assert len(lines) == 1
    assert "using the default X-13 Y285" in lines[0]
    # A DIFFERENT bad value is news, and is logged.
    save(r, [998.0, 80.0])
    with caplog.at_level(logging.WARNING):
        park_ok(r, "op-4:park")
    lines = [rec.getMessage() for rec in caplog.records if "purge_position" in rec.getMessage()]
    assert len(lines) == 2


def test_fixing_the_value_clears_the_problem(make):
    r = make()
    save(r, ["bad"])
    park_ok(r, "op-1:park")
    assert r["adapter"].target_status()["purge_position"]["problem"]
    save(r, [100.0, 100.0])
    park_ok(r, "op-2:park")
    assert r["adapter"].target_status()["purge_position"] == {
        "x": 100.0, "y": 100.0, "source": "saved", "problem": ""}


def test_status_is_empty_before_the_first_use(make):
    r = make()
    assert r["adapter"].target_status() == {}


def test_status_values_are_json_numbers(make):
    import json
    r = make()
    save(r, [float("nan"), 1.0])
    park_ok(r)
    text = json.dumps(r["adapter"].target_status(), allow_nan=False)
    assert "NaN" not in text


def test_an_operators_own_park_macro_is_never_rewritten(make, tmp_path):
    r = make()
    adapter = r["adapter"]
    printer = r["printer"]
    own = type(printer.lookup_object(PARK))("MY_PARK", variables={"park_x": 5, "park_y": 6})
    printer.add_object("gcode_macro MY_PARK", own)
    printer.lookup_object("gcode").register_command("MY_PARK", own.cmd)
    adapter.macros["park"] = "MY_PARK"
    save(r, [100.0, 100.0])
    assert adapter.park("h0", "op-1:park").ok
    assert own.variables == {"park_x": 5, "park_y": 6}
    assert printer.lookup_object(PARK).variables["park_x"] == -13


def _feed_rig(make):
    r = make()
    printer = r["printer"]
    from tests.klipper.fake_klippy import FakeGCodeMacro
    feed = FakeGCodeMacro("_OPENACE_ZRU_FEED_POSITION", variables={"positions": 2, "at": 0})
    printer.add_object(FEED, feed)
    printer.lookup_object("gcode").register_command("_OPENACE_ZRU_FEED_POSITION", feed.cmd)
    park = printer.lookup_object(PARK)
    seen = []
    feed.on_call = lambda gcmd: seen.append((park.variables["park_x"], park.variables["park_y"]))
    return r, seen


@pytest.mark.parametrize("index", [1, 2, 0])
def test_a_change_after_the_park_does_not_move_the_feed_position_loop(make, index):
    """Review (1): the alternate-position loop starts from, and returns to, where the LAST PARK went.
    A value changed on the screen between the park and a retry must not make the first leg a straight
    move from the old spot to the new one across the bed."""
    r, seen = _feed_rig(make)
    save(r, [-13.0, 230.0])
    park_ok(r)
    save(r, [295.0, 40.0])
    assert r["adapter"].feed_position("h0", index, "op-1:feed_position").ok
    assert seen == [(-13.0, 230.0)]
    assert not kinds(r["events"], EventKind.ACTION_FAILED)
    # The NEXT park picks the new value up.
    park_ok(r, "op-2:park")
    assert r["adapter"].target_status()["purge_position"]["x"] == 295.0


def test_a_huge_int_or_long_value_is_described_safely(make):
    r = make()
    save(r, [10 ** 5000, 80])
    park_ok(r)
    status = r["adapter"].target_status()["purge_position"]
    assert (status["x"], status["y"], status["source"]) == (-13.0, 285.0, "default")
    assert status["problem"] == "purge_position <unprintable list>: X is not finite"
    save(r, list(range(1000)))
    park_ok(r, "op-2:park")
    problem = r["adapter"].target_status()["purge_position"]["problem"]
    assert "not a list of two numbers" in problem and len(problem) < 200
    save(r, [10 ** 400, 80])          # fits repr, overflows float
    park_ok(r, "op-3:park")
    assert "X is not finite" in r["adapter"].target_status()["purge_position"]["problem"]


def test_a_status_read_error_never_fails_the_park(make):
    r = make()

    class Broken:
        def get_status(self, eventtime):
            raise RuntimeError("boom")
    r["printer"].objects["save_variables"] = Broken()
    seen = seen_at_park(r)
    park_ok(r)
    assert seen == [(-13.0, 285.0)]
    assert "could not be read" in r["adapter"].target_status()["purge_position"]["problem"]


def test_the_default_is_finite_and_matches_the_shipped_config():
    import os
    from tests.klipper.loader import load_extra
    module = load_extra("openace_printer_zr_ultra")
    assert module.DEFAULT_PURGE_POSITION == (-13.0, 285.0)
    assert all(math.isfinite(v) for v in module.DEFAULT_PURGE_POSITION)
    root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    text = open(os.path.join(root, "config", "openace-zr_ultra.cfg")).read()
    assert "variable_park_x: -13\n" in text and "variable_park_y: 285\n" in text


# ------------------------------------------------------------------ published through printer.openace
from tests.klipper.test_full_extra import rig   # noqa: E402,F401  (pytest fixture)


def test_the_booted_extra_publishes_the_purge_position_it_used(rig):
    import json
    r = rig()
    status = r.obj.get_status(r.printer.get_reactor().monotonic())
    assert status["printer_target"] == {}
    r.printer.lookup_object("save_variables").allVariables["purge_position"] = [500.0, 80.0]
    assert r.obj.printer_actions.park("h0", "op-1:park").ok
    status = r.obj.get_status(r.printer.get_reactor().monotonic())
    published = status["printer_target"]["purge_position"]
    assert (published["x"], published["y"], published["source"]) == (-13.0, 285.0, "default")
    assert "X 500 is outside the travel limits" in published["problem"]
    json.dumps(status["printer_target"], allow_nan=False)


# ------------------------------------------------------------------ dock_lane_y (shared with the screen)

def save_lane(r, value):
    r["printer"].lookup_object("save_variables").allVariables["dock_lane_y"] = value


def lane_at_park(r):
    seen = []
    macro = r["printer"].lookup_object(PARK)
    macro.on_call = lambda gcmd: seen.append(macro.variables["lane_y"])
    return seen


def test_no_saved_lane_parks_with_the_default_260(make):
    r = make()
    seen = lane_at_park(r)
    park_ok(r)
    assert seen == [260.0]
    assert r["adapter"].target_status()["dock_lane_y"] == {"y": 260.0, "source": "default", "problem": ""}


def test_a_saved_lane_is_the_lane_the_park_uses_and_a_change_needs_no_restart(make):
    r = make()
    seen = lane_at_park(r)
    save_lane(r, 250.0)
    park_ok(r, "op-1:park")
    save_lane(r, 255)
    park_ok(r, "op-2:park")
    assert seen == [250.0, 255.0]
    assert r["adapter"].target_status()["dock_lane_y"] == {"y": 255.0, "source": "saved", "problem": ""}


@pytest.mark.parametrize("value, fragment", [
    ("260", "is not a number"),
    (True, "is not a number"),
    ([260.0], "is not a number"),
    (None, "is not a number"),
    (float("nan"), "is not finite"),
    (float("-inf"), "is not finite"),
    (10 ** 400, "is not finite"),
    (300.5, "is outside the Y travel limits 0..300"),
    (-0.5, "is outside the Y travel limits 0..300"),
])
def test_an_invalid_lane_uses_the_default_and_fails_nothing(make, value, fragment):
    r = make()
    save_lane(r, value)
    save(r, [100.0, 100.0])
    seen = lane_at_park(r)
    park_ok(r)
    assert seen == [260.0]
    status = r["adapter"].target_status()
    assert (status["dock_lane_y"]["y"], status["dock_lane_y"]["source"]) == (260.0, "default")
    assert status["dock_lane_y"]["problem"].startswith("dock_lane_y ")
    assert fragment in status["dock_lane_y"]["problem"]
    # The purge position is resolved on its own: a bad lane does not reject a good spot.
    assert status["purge_position"] == {"x": 100.0, "y": 100.0, "source": "saved", "problem": ""}
    import json
    json.dumps(status, allow_nan=False)


def test_the_lane_limits_are_the_machine_limits_not_shifted_by_the_tool_offset(make):
    r = make()
    r["printer"].lookup_object("gcode_move").base_position[1] = 5.0
    save_lane(r, 300.0)
    seen = lane_at_park(r)
    park_ok(r)
    assert seen == [300.0]


def test_a_bad_spot_does_not_reject_a_good_lane(make):
    r = make()
    save(r, "nonsense")
    save_lane(r, 250.0)
    seen = lane_at_park(r)
    park_ok(r)
    assert seen == [250.0]
    assert r["adapter"].target_status()["purge_position"]["source"] == "default"


def test_an_invalid_lane_is_logged_once_per_distinct_value(make, caplog):
    r = make()
    save_lane(r, float("nan"))
    with caplog.at_level(logging.WARNING):
        park_ok(r, "op-1:park")
        park_ok(r, "op-2:park")
    lines = [rec.getMessage() for rec in caplog.records if "dock_lane_y" in rec.getMessage()]
    assert len(lines) == 1 and "using the default Y260" in lines[0]
    save_lane(r, 999.0)
    with caplog.at_level(logging.WARNING):
        park_ok(r, "op-3:park")
    lines = [rec.getMessage() for rec in caplog.records if "dock_lane_y" in rec.getMessage()]
    assert len(lines) == 2


@pytest.mark.parametrize("index", [1, 2, 0])
def test_a_lane_change_after_the_park_does_not_change_the_feed_position_loop(make, index):
    r, _seen = _feed_rig(make)
    park = r["printer"].lookup_object(PARK)
    feed = r["printer"].lookup_object(FEED)
    seen = []
    feed.on_call = lambda gcmd: seen.append(park.variables["lane_y"])
    save_lane(r, 250.0)
    park_ok(r)
    save_lane(r, 200.0)
    assert r["adapter"].feed_position("h0", index, "op-1:feed_position").ok
    assert seen == [250.0]


def test_a_read_error_defaults_both_settings(make):
    r = make()

    class Broken:
        def get_status(self, eventtime):
            raise RuntimeError("boom")
    r["printer"].objects["save_variables"] = Broken()
    seen = lane_at_park(r)
    park_ok(r)
    assert seen == [260.0]
    status = r["adapter"].target_status()
    assert status["dock_lane_y"]["problem"] == "dock_lane_y could not be read: boom"
    assert status["purge_position"]["problem"] == "purge_position could not be read: boom"


def test_the_lane_default_matches_the_shipped_park_macro():
    import os
    from tests.klipper.loader import load_extra
    from tests.klipper.macro_harness import load_macros
    module = load_extra("openace_printer_zr_ultra")
    root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    macros = load_macros(os.path.join(root, "config", "openace-zr_ultra.cfg"))
    assert macros["_OPENACE_ZRU_PARK"]["variables"]["lane_y"] == module.DEFAULT_DOCK_LANE_Y == 260.0
