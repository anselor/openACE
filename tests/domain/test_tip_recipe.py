"""TIP-01 step 1: the recipe model. T2 (segment split), T3 (net/remainder arithmetic), T4 (validation)."""
import json

import pytest

from openace.domain import tip_recipe as tr
from openace.domain.tip_recipe import BARRIER, HeadLimits, Move, Profile


@pytest.fixture(scope="module")
def recipe():
    return tr.load_recipe()


def limits(label="Head 1", distance=150.0, velocity=120.0, load=100.0, capture=20.0, lo=170.0, hi=300.0):
    return HeadLimits(label, distance, velocity, load, capture, 10.0, lo, hi)


def user(text, name="mine", temp=None):
    return Profile(name, tr.parse_moves(text), temp)


# ------------------------------------------------------------------ loading
def test_builtin_profiles_are_the_four_classes(recipe):
    built = tr.builtin_profiles(recipe)
    assert sorted(built) == ["recipe:abs", "recipe:petg", "recipe:pla", "recipe:soft"]
    assert built["recipe:pla"].label == "PLA (recipe v1)" and built["recipe:pla"].builtin


def test_unknown_version_and_missing_file_are_refused(tmp_path, recipe):
    with pytest.raises(tr.RecipeError, match="could not be read"):
        tr.load_recipe(str(tmp_path / "missing.json"))
    bad = tmp_path / "bad.json"
    bad.write_text("{")
    with pytest.raises(tr.RecipeError, match="not valid JSON"):
        tr.load_recipe(str(bad))
    data = json.load(open(tr.RECIPE_PATH))
    data["recipe_version"] = "v9"
    with pytest.raises(tr.RecipeError, match="v9"):
        tr.parse_recipe(data)


def test_a_fan_field_in_the_recipe_is_refused():
    data = json.load(open(tr.RECIPE_PATH))
    data["classes"]["pla"]["moves"][0] = {"e": 20, "f": 400, "fan": 1.0}
    with pytest.raises(tr.RecipeError, match="fan"):
        tr.parse_recipe(data)


# ------------------------------------------------------------------ T2: segments
def _segs(profile):
    return [[(m.e, m.f) for m in s.moves] for s in tr.segments(profile)], [s.arm for s in tr.segments(profile)]


@pytest.mark.parametrize("cls,last", [("pla", (-100, 1500)), ("abs", (-47, 1500))])
def test_pla_and_abs_arm_at_their_barrier_after_the_re_plunge(recipe, cls, last):
    """TIP-01 review (NO, blocker): the assist is armed where the recipe's macro arms it, at the M400
    after the re-plunge; the re-plunge never runs with the ACE paying out (the ACE 2 raises
    assist_error about 1 s after pulling stops)."""
    segs, arms = _segs(tr.profile_from_class(recipe, cls))
    assert [[e for e, _f in seg] for seg in segs] == [[20, 10, -35, -5, 25, 15], [-35, -5, last[0]]]
    assert segs[1][2] == last
    assert arms == [False, True]
    assert tr.armed_span_problems(tr.profile_from_class(recipe, cls)) == []


def test_classes_whose_first_pull_follows_the_barrier_have_no_extra_split(recipe):
    segs, arms = _segs(tr.profile_from_class(recipe, "soft"))
    assert segs == [[(5, 600)], [(-27, 2700), (-5.5, 40), (-29.5, 1500)]] and arms == [False, True]
    segs, arms = _segs(tr.profile_from_class(recipe, "petg"))
    assert len(segs) == 2 and segs[1][0] == (-40, 3600) and arms == [False, True]


def test_a_user_profile_without_a_marker_is_still_split_before_its_first_pull():
    segs, arms = _segs(user("10@600,-20@1200,5@300,-40@1500"))
    assert segs == [[(10, 600)], [(-20, 1200), (5, 300), (-40, 1500)]] and arms == [False, True]


def test_a_profile_that_starts_with_a_pull_arms_before_its_first_segment():
    segs, arms = _segs(user("|,-20@1200,|,|,-40@1500"))
    assert segs == [[(-20, 1200)], [(-40, 1500)]] and arms == [True, False]


# ------------------------------------------------------------------ T3: net and remainder
def test_net_and_remainder(recipe):
    pla = tr.profile_from_class(recipe, "pla")
    assert tr.totals(pla) == tr.Totals(70, 180, 110)
    assert tr.remainder_mm(pla, limits(load=100, capture=20)) == 100 + 20 + 10 - 110


def test_remainder_outside_the_head_envelope_is_refused(recipe):
    pla = tr.profile_from_class(recipe, "pla")
    assert any("nothing to clear" in p for p in tr.head_problems(pla, limits(load=60, capture=20)))
    assert any("pull-back after the tip shape (160 mm) exceeds" in p
               for p in tr.head_problems(pla, limits(load=150, capture=110, distance=150)))
    assert tr.head_problems(pla, limits()) == []


# ------------------------------------------------------------------ T4: validation
@pytest.mark.parametrize("text,needle", [
    ("", "at least one move"),
    ("0@400,-10@400", "non-zero"),
    ("-151@400", "at most 150 mm"),
    ("-10@5", "10 to 6000 mm/min"),
    ("-10@7000", "10 to 6000 mm/min"),
    ("-10@400:31", "pause must be 0 to 30 s"),
    ("10@400", "at least one retracting move"),
    ("30@400,-20@400", "pull back more than it pushes"),
    ("100@6000,60@6000,-150@6000,-150@6000", "forward moves add up to 160 mm"),
    ("-100@40,-50@40", "takes about 225 s"),
    ("-10@400:5,-10@400", "not qualified: 5.0 s without pulling (from move 1)"),
    ("-10@400,10@100,-10@400", "not qualified: 6.0 s without pulling (from move 2)"),
    ("-10@400,10@200,10@300,-10@400", "not qualified: 5.0 s without pulling (from move 2)"),
])
def test_each_shape_rule_refuses_with_its_reason(text, needle):
    problems, _notes = tr.validate_profile(user(text), {"h0": limits()})
    assert any(needle in p for p in problems), problems


def test_too_many_moves():
    problems, _ = tr.validate_profile(user(",".join(["-1@400"] * 41)), {})
    assert any("at most 40 moves" in p for p in problems)


@pytest.mark.parametrize("name", ["recipe:x", "UPPER", "", "x" * 25, "sp ace"])
def test_bad_names(name):
    problems, _ = tr.validate_profile(user("-10@400", name=name), {})
    assert problems and ("name" in problems[0])


def test_fan_is_refused_until_checked():
    profile = Profile("fanny", (Move(-10, 400, 0, 0.5),))
    problems, _ = tr.validate_profile(profile, {})
    assert any("fan" in p for p in problems)


def test_per_head_limits_name_the_head_and_skip_unconfigured_heads():
    profile = user("-60@3000,-20@1500")
    problems, notes = tr.validate_profile(profile, {
        "h0": limits("Head 1", distance=150, velocity=120),
        "h1": limits("Head 2", distance=50, velocity=40),
        "h3": "not checked for Head 4: not configured"})
    assert "Head 2: move 1 (-60 mm) exceeds max_extrude_only_distance 50" in problems
    assert "Head 2: move 1 (50 mm/s) is faster than max_extrude_only_velocity 40" in problems
    assert not any(p.startswith("Head 1") for p in problems)
    assert notes == ["not checked for Head 4: not configured"]


def test_temperature_window():
    problems = tr.head_problems(user("-10@400,-100@1500", temp=299), limits(hi=300))
    assert any("outside 170..295 C" in p for p in problems)
    assert tr.head_problems(user("-10@400,-100@1500", temp=295), limits(hi=300)) == []


def test_every_builtin_class_passes_its_own_rules(recipe):
    for profile in tr.builtin_profiles(recipe).values():
        problems, _ = tr.validate_profile(profile, {"h0": limits()})
        assert problems == [], (profile.name, problems)


def test_text_round_trip():
    profile = user("20@400,10@1500,-35@3000,|,-35@3300,-5@25:2")
    assert tr.format_moves(profile) == "20@400,10@1500,-35@3000,|,-35@3300,-5@25:2"
    assert tr.profile_from_dict("mine", tr.profile_to_dict(profile)).moves == profile.moves
    with pytest.raises(ValueError, match="E@F"):
        tr.parse_moves("20 at 400")


def test_time_without_pulling_is_added_up_across_moves_and_reset_by_a_pull():
    ok = user("-10@400,10@300,10@300,-10@400,10@150,-10@400")        # 2 + 2 s, then 4 s
    assert tr.armed_span_problems(ok) == []
    before_the_arm = user("20@100,|,-10@400,-80@1500")                # 12 s, but before the barrier
    assert tr.armed_span_problems(before_the_arm) == []


def test_a_marker_only_after_the_last_pull_means_a_forced_split():
    segs, arms = _segs(user("10@600,-20@1200,-60@1500,|,5@300"))
    assert segs == [[(10, 600)], [(-20, 1200), (-60, 1500)], [(5, 300)]] and arms == [False, True, False]


def test_the_recipes_own_unassisted_pull_is_40_mm_and_stays_at_its_marker(recipe):
    for cls in ("pla", "abs"):
        profile = tr.profile_from_class(recipe, cls)
        steps = list(profile.moves)
        assert tr.unassisted_pull_mm(steps[:steps.index(tr.BARRIER)]) == 40
        assert [s.arm for s in tr.segments(profile)] == [False, True]


@pytest.mark.parametrize("text,arms_before_first_pull", [
    ("20@400,-35@3000,-5@50,40@1000,|,-80@1500", False),     # 40 mm, undone: the marker arms
    ("20@400,-35@3000,-10@50,45@1000,|,-80@1500", True),     # 45 mm before the marker: forced split
    ("20@400,-30@3000,20@600,-30@3000,40@1000,|,-80@1500", False),  # 30 - 20 + 30 = 40 at its deepest
    ("20@400,-30@3000,19@600,-30@3000,41@1000,|,-80@1500", True),   # 30 - 19 + 30 = 41
    ("20@400,-30@3000,30@600,-30@3000,30@1000,|,-80@1500", False),  # never deeper than 30
])
def test_a_user_profile_that_pulls_more_than_40_mm_before_its_marker_is_armed_before_its_first_pull(
        text, arms_before_first_pull):
    """TIP-01 review guard: pull travel before the arm marker that a following forward move does not
    undo is capped at the recipe's own 40 mm; above it the assist arms before the first pull."""
    profile = user(text)
    segs = tr.segments(profile)
    armed = next(s for s in segs if s.arm)
    assert (armed.moves[0].e < 0 and armed.moves[0] == tr.moves_of(profile)[1]) == arms_before_first_pull
