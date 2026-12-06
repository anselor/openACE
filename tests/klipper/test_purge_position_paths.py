"""PURGE-01, owner's interim spot (2026-12-02): purge just BEHIND the wiper brush, `[-13, 285]`.

The brush runs X-13 Y240..275 (`WIPE_NOZZLE` strokes wipe_y..wipe_y+35); the ZR-Ultra's travel is
[stepper_x] -15..312 and [stepper_y] -3..350. Y285 is behind the lane in front of the docks, so the
owner's condition applies: "Y=285 is *probably* okay as long as motion stays front-to-back". Rule
tested here: **every move with an X component runs at or in front of the lane** (`lane_y`, a machine
coordinate, declared by `_OPENACE_ZRU_PARK`), from print positions all over the bed, with each head's
tool offset; behind the lane the tool moves only front-to-back.

These tests render the SHIPPED macros (config/openace-zr_ultra.cfg) and the screen firmware's
`WIPE_NOZZLE` (tests/klipper/fixtures/wm_resume_20261012.cfg), and drive the adapter with the real
limits.
"""
import os

import pytest

from tests.klipper.loader import ROOT
from tests.klipper.macro_harness import MacroHarness, default_printer, load_macros
from tests.klipper.test_purge_position import make, park_ok, save, seen_at_park   # noqa: F401

TEMPLATE = os.path.join(ROOT, "config", "openace-zr_ultra.cfg")
WM_WIPE = os.path.join(ROOT, "tests", "klipper", "fixtures", "wm_resume_20261012.cfg")
MACROS = load_macros(TEMPLATE, WM_WIPE)
X_LIMITS = (-15.0, 312.0)
Y_LIMITS = (-3.0, 350.0)
BRUSH = (240.0, 275.0)
SPOT = (-13.0, 285.0)
FRONT = (-13.0, 80.0)      # a spot in front of the lane (the old vendor spot; the default is SPOT)
LANE = MACROS["_OPENACE_ZRU_PARK"]["variables"]["lane_y"]
FEED_LANE = MACROS["_OPENACE_ZRU_FEED_POSITION"]["variables"]["back_y"]
# The ZR-Ultra's four heads, (X, Y) offsets from its saved_variables.cfg (Z ignored), plus a larger
# synthetic offset for generality. Used as the (machine - G-code) offset of the mounted tool.
HEAD_OFFSETS = {"Head 1": (0.0, 0.0), "Head 2": (0.389063, -0.05), "Head 3": (0.857813, 0.196875),
                "Head 4": (-0.034375, 0.657813), "synthetic": (2.5, 4.0)}
# Start positions in the G-code frame: a grid from left of the bed (X<0, the brush column) to the right
# edge and from the front to Y350, the back rows the owner named included.
BED = [(float(x), float(y)) for x in (-13, -5, 0, 50, 100, 150, 200, 250, 300, 310)
       for y in (0, 50, 100, 150, 200, 240, 255, 260, 265, 270, 275, 280, 285, 290, 295, 300, 320, 350)]
X_TOLERANCE = 0.01      # the park macro's "X has to change" threshold


def test_the_park_lane_is_the_screen_firmwares_260_and_the_feed_loop_keeps_its_own_270():
    assert LANE == 260
    assert FEED_LANE == 270     # proven on hardware; left alone


# ------------------------------------------------------------------ validation with the real limits

def zru_limits(r):
    toolhead = r["printer"].lookup_object("toolhead")
    toolhead.axis_minimum = (X_LIMITS[0], Y_LIMITS[0], 0.0)
    toolhead.axis_maximum = (X_LIMITS[1], Y_LIMITS[1], 400.0)


@pytest.mark.parametrize("value", [[-13, 285], [-13.0, 285.0], [-15.0, -3.0], [312.0, 350.0], [-13.0, 80.0]])
def test_the_interim_spot_and_the_limit_corners_are_accepted(make, value):
    r = make()
    zru_limits(r)
    save(r, value)
    seen = seen_at_park(r)
    park_ok(r)
    assert seen == [(float(value[0]), float(value[1]))]
    assert r["adapter"].target_status()["purge_position"]["source"] == "saved"


@pytest.mark.parametrize("value, fragment", [
    ([-15.5, 285.0], "X -15.5 is outside the travel limits -15..312"),
    ([312.5, 285.0], "X 312.5 is outside the travel limits -15..312"),
    ([-13.0, -3.5], "Y -3.5 is outside the travel limits -3..350"),
    ([-13.0, 350.5], "Y 350.5 is outside the travel limits -3..350"),
])
def test_just_outside_the_real_limits_falls_back_to_the_default(make, value, fragment):
    r = make()
    zru_limits(r)
    save(r, value)
    seen = seen_at_park(r)
    park_ok(r)
    assert seen == [SPOT]                  # the default is the wiper spot (owner, 2026-12-06)
    assert fragment in r["adapter"].target_status()["purge_position"]["problem"]


# ------------------------------------------------------------------ the rendered paths

def harness_at(x, y, at=0, spot=SPOT, offset=(0.0, 0.0)):
    """The shipped macros plus the screen firmware's WIPE_NOZZLE; the tool at G-code (x, y) with the
    given (machine - G-code) offset; the real limits; mid-print."""
    printer = default_printer()
    printer["toolhead"].update(axis_minimum={"x": X_LIMITS[0], "y": Y_LIMITS[0]},
                               axis_maximum={"x": X_LIMITS[1], "y": Y_LIMITS[1]})
    printer["gcode_move"] = {"position": {"x": x + offset[0], "y": y + offset[1]},
                             "gcode_position": {"x": x, "y": y}}
    printer["print_stats"]["state"] = "printing"
    printer["save_variables"]["variables"] = {"wipe_position": [-13.0, 240.0], "purge_position": list(spot)}
    h = MacroHarness({k: v for k, v in MACROS.items()
                      if k.startswith("_OPENACE_ZRU_") or k == "WIPE_NOZZLE"}, printer)
    # What the adapter does before every park: copy the spot into the park macro's variables.
    h.macros["_OPENACE_ZRU_PARK"]["variables"].update(park_x=spot[0], park_y=spot[1])
    h.macros["_OPENACE_ZRU_FEED_POSITION"]["variables"]["at"] = at
    return h


def xy_path(h, start):
    """Every XY point the tool passes through (G-code frame), in order, from `start`."""
    points = [start]
    for move in h.moves:
        if "X" in move or "Y" in move:
            points.append((move.get("X", points[-1][0]), move.get("Y", points[-1][1])))
    return points


def lateral_legs_behind_the_lane(path, offset, lane=LANE):
    """Legs that change X while either end is behind `lane` (machine frame). A straight leg's Y
    lies between its ends', so checking both ends covers the whole leg."""
    bad = []
    for (x0, y0), (x1, y1) in zip(path, path[1:]):
        if abs(x1 - x0) > X_TOLERANCE and max(y0, y1) + offset[1] > lane + 1e-9:
            bad.append(((x0, y0), (x1, y1)))
    return bad


def within_limits(points, offset=(0.0, 0.0)):
    return all(X_LIMITS[0] <= x + offset[0] <= X_LIMITS[1] and Y_LIMITS[0] <= y + offset[1] <= Y_LIMITS[1]
               for x, y in points)


@pytest.mark.parametrize("spot", [SPOT, FRONT], ids=["spot_y285", "front_y80"])
@pytest.mark.parametrize("head", sorted(HEAD_OFFSETS))
def test_park_never_moves_sideways_behind_the_lane_from_anywhere_on_the_bed(head, spot):
    offset = HEAD_OFFSETS[head]
    starts = [start for start in BED if within_limits([start], offset)]   # where this head can be
    assert len(starts) > 150
    for start in starts:
        h = harness_at(*start, spot=spot, offset=offset)
        h.run("_OPENACE_ZRU_PARK")
        path = xy_path(h, start)
        assert path[-1] == spot, (head, start, path)
        assert not lateral_legs_behind_the_lane(path, offset), (head, start, path)
        assert within_limits(path[1:], offset), (head, start, path)


def test_park_from_the_back_of_the_bed_goes_forward_sideways_then_back():
    h = harness_at(200.0, 295.0)
    h.run("_OPENACE_ZRU_PARK")
    assert [l for l in h.lines if l.startswith("G0")] == [
        "G0 Y260.0 F15000", "G0 X-13.0 F15000", "G0 X-13.0 Y285.0 F15000"]


@pytest.mark.parametrize("start", [SPOT, (-13.0, 275.0), (-13.0, 300.0), (-13.004, 285.0)],
                         ids=["re_park_at_the_spot", "from_the_wipe_end", "from_behind_the_spot", "within_tolerance"])
def test_a_park_in_the_spots_column_goes_straight_there_without_a_dip_through_the_brush(start):
    """Review A: a re-park from the spot (retry_park, back-to-back parks) or from the wipe's end
    (X-13 Y275) needs no X change, so it must not go forward to the lane and back through the brush."""
    h = harness_at(*start)
    h.run("_OPENACE_ZRU_PARK")
    assert [l for l in h.lines if l.startswith("G0")] == ["G0 X-13.0 Y285.0 F15000"]
    path = xy_path(h, start)
    assert min(y for _, y in path) >= min(start[1], SPOT[1])      # never forward of where it started


def test_park_from_in_front_of_the_lane_goes_sideways_then_back():
    h = harness_at(150.0, 150.0)
    h.run("_OPENACE_ZRU_PARK")
    assert xy_path(h, (150.0, 150.0)) == [(150.0, 150.0), (-13.0, 150.0), SPOT]


def test_park_to_a_spot_in_front_of_the_lane_from_in_front_stays_one_straight_move():
    """A spot in front of the lane (Y80, the old vendor default), from in front of the lane: the single diagonal it always was."""
    h = harness_at(150.0, 150.0, spot=FRONT)
    h.run("_OPENACE_ZRU_PARK")
    assert [l for l in h.lines if l.startswith("G0")] == ["G0 X-13.0 Y80.0 F15000"]


def test_the_lane_is_corrected_for_the_tool_y_offset():
    """Machine Y = G-code Y + 3: the lane (machine 260) is G-code 257."""
    h = harness_at(100.0, 290.0, offset=(0.0, 3.0))
    h.run("_OPENACE_ZRU_PARK")
    assert xy_path(h, (100.0, 290.0))[1:] == [(100.0, 257.0), (-13.0, 257.0), SPOT]


@pytest.mark.parametrize("head", sorted(HEAD_OFFSETS))
@pytest.mark.parametrize("at", [1, 2])
def test_the_return_from_an_alternate_feed_position_never_moves_sideways_behind_the_park_lane(at, head):
    """The return leg of the loop (POS=0) runs along the front and straight up the left side."""
    offset = HEAD_OFFSETS[head]
    h = harness_at(*SPOT, at=at, offset=offset)
    h.run("_OPENACE_ZRU_PARK")
    path = xy_path(h, (0.0, 0.0))[1:]
    assert path[-1] == SPOT and path[-2] == SPOT     # the loop ends at the spot; the park G0 is a no-op
    assert not lateral_legs_behind_the_lane(path, offset), path
    assert within_limits(path, offset)


@pytest.mark.parametrize("head", sorted(HEAD_OFFSETS))
@pytest.mark.parametrize("pos", [1, 2])
def test_leaving_for_an_alternate_feed_position_goes_forward_to_its_own_lane_before_any_sideways_move(pos, head):
    """The loop is unchanged (owner/lead 2026-12-02: its 270 lane is proven on hardware): from Y285 it
    first runs straight forward to its back lane, Y270, and only then sideways along it. That sideways
    leg is behind the PARK lane (260) by design; it is the loop's existing lane."""
    offset = HEAD_OFFSETS[head]
    h = harness_at(*SPOT, at=0, offset=offset)
    h.run("_OPENACE_ZRU_FEED_POSITION POS=%d" % pos)
    path = xy_path(h, SPOT)
    assert path[1] == (SPOT[0], FEED_LANE - offset[1])     # straight forward to the lane first
    assert not lateral_legs_behind_the_lane(path, offset, lane=FEED_LANE), path
    assert within_limits(path, offset)


def test_the_purge_then_wipe_from_y285_is_front_to_back_only():
    """Purge makes no XY move, so WIPE_NOZZLE starts at the spot: Y first to wipe_y 240 (forward along
    X-13 across the brush), then X (already -13, no sideways motion), then four strokes 240<->275."""
    h = harness_at(*SPOT)
    h.run("_OPENACE_ZRU_PURGE PURGE=0")
    assert not [m for m in h.moves if "X" in m or "Y" in m]
    h.moves.clear()
    h.run("WIPE_NOZZLE")
    path = xy_path(h, SPOT)
    assert all(x == SPOT[0] for x, _ in path)          # never sideways
    assert path[1] == (-13.0, 240.0)
    assert [y for _, y in path[3:]] == [240.0, 275.0] * 4
    assert all(BRUSH[0] <= y <= SPOT[1] for _, y in path)
