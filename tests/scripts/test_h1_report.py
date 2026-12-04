"""DRY-02 §1.5 / §3: `scripts/h1_report.py` on synthetic capture files (`tests/scripts/h1_capture.py`)."""
import json
import math
import random

import pytest

from tests.scripts.h1_capture import Box, capture, whole_status
import h1_report as h


def tenths(fn):
    return lambda b, t: round(fn(b, t) * 10) / 10.0


def box_t(b, t):
    return b.temp(t)


def box_rh(b, t):
    return b.rh(t)


def fine_env(age=1.0, extra=None):
    """Status 3/4 the AHT20 in whole numbers; GET_TEMP 5/6 the same sensor in tenths."""
    fields = whole_status(age)
    fields[("temp", 5)] = ("fixed32", tenths(box_t))
    fields[("temp", 6)] = ("fixed32", tenths(box_rh))
    fields.update(extra or {})
    return fields


def row(result, key):
    return next(r for r in result["fields"] if r["field"] == key)


def test_the_plan_constants_are_mirrored():
    from openace.model import drying_plan
    assert (h.TICK_S, h.AH_SLOPE_MAX, h.TREND_WINDOW_S, h.HEAT_RISE_C, h.STUCK_RH) == (
        drying_plan.TICK_S, drying_plan.AH_SLOPE_MAX, drying_plan.TREND_WINDOW_S, drying_plan.HEAT_RISE_C,
        drying_plan.STUCK_RH)
    from openace.model import humidity
    assert h.ah(31.0, 42.0) == pytest.approx(humidity.ah(31.0, 42.0))
    assert h.rh_at(45.0, 9.0) == pytest.approx(humidity.rh_at(45.0, 9.0))


# ---------------------------------------------------------------- 1. types, scale, plausibility
def test_an_integer_staircase_and_a_fractional_field_are_told_apart():
    result = h.analyse(capture(fields=fine_env()))
    status4, env6 = row(result, "status 4"), row(result, "GET_TEMP 6")
    assert status4["wire_types"] == ["varint"] and status4["integer"]
    assert status4["roles"]["rh"]["resolution"] == 1.0 and not status4["roles"]["rh"]["at_least_this_fine"]
    assert env6["wire_types"] == ["fixed32"] and not env6["integer"]
    assert env6["roles"]["rh"]["resolution"] == pytest.approx(0.1, abs=1e-3)
    assert env6["roles"]["rh"]["at_least_this_fine"]


def test_a_tenths_varint_reads_as_tenths_not_whole_numbers():
    fields = whole_status()
    fields[("temp", 6)] = ("varint", lambda b, t: b.rh(t) * 10)          # 415 -> 41.5 %
    info = row(h.analyse(capture(fields=fields)), "GET_TEMP 6")["roles"]["rh"]
    assert info["scale"] == 10 and info["resolution"] == pytest.approx(0.1)


@pytest.mark.parametrize("wire,word", [("fixed32_int", "fixed32 carrying an integer"),
                                       ("fixed64_int", "fixed64 carrying an integer")])
def test_a_fixed_field_carrying_an_integer_is_re_read(wire, word):
    fields = whole_status()
    fields[("temp", 6)] = (wire, lambda b, t: b.rh(t) * 10)
    result = h.analyse(capture(fields=fields))
    env6 = row(result, "GET_TEMP 6")
    assert env6["reread"] == word and env6["integer"]
    assert env6["roles"]["rh"]["scale"] == 10 and env6["roles"]["rh"]["resolution"] == pytest.approx(0.1)
    assert "%s)" % word in h.render(result)


def test_a_field_plausible_in_both_roles_is_a_candidate_for_both():
    fields = whole_status()
    fields[("temp", 1)] = ("fixed32", tenths(box_t))                     # 22..45: a temperature or an RH
    assert set(row(h.analyse(capture(fields=fields)), "GET_TEMP 1")["roles"]) == {"temp", "rh"}


def test_out_of_range_values_are_listed_by_field_phase_and_count():
    fields = whole_status()
    fields[("temp", 3)] = ("fixed32", lambda b, t: 22 + 3.5 * (b.temp(t) - 22))   # a heater: up to 102 C
    result = h.analyse(capture(fields=fields))
    out = row(result, "GET_TEMP 3")["roles"]["temp"]["out_of_range"]
    assert out.get("heated", 0) > 0 and "unheated" not in out
    assert "out of range" in h.render(result)


def test_scale_cross_check_catches_tenths_below_10_percent():
    box = Box(room_rh=8.0)
    fields = whole_status()
    fields[("temp", 6)] = ("varint", lambda b, t: b.rh(t) * 10)          # 80 beside a status reading of 8
    info = row(h.analyse(capture(box=box, fields=fields)), "GET_TEMP 6")["roles"]["rh"]
    assert info["cross_check"].startswith("scale mismatch") and info["scale"] == 10
    assert "status 4" in info["cross_check"]


def test_a_field_with_no_agreeing_counterpart_is_unconfirmed():
    fields = whole_status()
    fields[("temp", 2)] = ("fixed32", lambda b, t: 30.0)                  # some other, steady air
    info = row(h.analyse(capture(fields=fields)), "GET_TEMP 2")["roles"]["temp"]
    assert info["cross_check"].startswith("scale unconfirmed")


def test_change_rate_is_reported_per_phase():
    info = row(h.analyse(capture(fields=fine_env())), "GET_TEMP 6")["roles"]["rh"]["change_rate"]
    assert info["unheated"] == 0.0 and info["heated"] > 0.3 and info["cool-down"] > 0.3


# ---------------------------------------------------------------- 2. groups and pairs
def test_the_true_pair_wins_by_3x_even_when_its_ah_rises_2_g():
    box = Box(ah_rise=2.0)
    fields = whole_status()
    fields[("temp", 1)] = ("fixed32", tenths(lambda b, t: b.temp(t - 120) + 4.0))   # box1: lags, 4 C off
    fields[("temp", 3)] = ("fixed32", tenths(lambda b, t: 22 + 2.5 * (b.temp(t) - 22)))  # the heater
    result = h.analyse(capture(box=box, fields=fields))
    pairing = result["pairing"]
    assert len(pairing["groups"]["temp"]) >= 3 and len(pairing["ranking"]) >= 3
    assert pairing["passed"], pairing["verdict"]
    assert pairing["chosen"]["temperature"] == "status 3" and pairing["chosen"]["rh"] == "status 4"


def test_the_same_sensor_in_both_messages_is_one_group_pair_and_the_finer_pair_is_chosen():
    result = h.analyse(capture(fields=fine_env()))
    pairing = result["pairing"]
    groups = [sorted(g) for g in pairing["groups"]["temp"]]
    assert ["GET_TEMP 5", "status 3"] in groups
    assert ["GET_TEMP 6", "status 4"] in [sorted(g) for g in pairing["groups"]["rh"]]
    assert pairing["passed"] and result["h1_passed"]
    assert pairing["chosen"] == {"temperature": "GET_TEMP 5", "rh": "GET_TEMP 6", "source": "env",
                                 "resolution_rh": pytest.approx(0.1, abs=1e-3),
                                 "resolution_c": pytest.approx(0.1, abs=1e-3)}


def test_box1_and_box2_in_the_same_air_are_one_group_not_a_competitor():
    fields = fine_env(extra={("temp", 1): ("fixed32", tenths(box_t)),
                             ("temp", 2): ("fixed32", tenths(lambda b, t: b.temp(t) + 0.3))})
    result = h.analyse(capture(fields=fields))
    temp_groups = [sorted(g) for g in result["pairing"]["groups"]["temp"]]
    assert ["GET_TEMP 1", "GET_TEMP 2", "GET_TEMP 5", "status 3"] in temp_groups
    assert result["pairing"]["passed"]


def test_a_cross_message_winning_group_does_not_pass():
    fields = {("status", 3): ("varint", lambda b, t: 22 + 2.5 * (b.temp(t) - 22)),   # status 3: not the box
              ("status", 4): ("varint", lambda b, t: b.rh(t - 1)),
              ("temp", 1): ("fixed32", tenths(box_t))}
    pairing = h.analyse(capture(fields=fields))["pairing"]
    assert not pairing["passed"] and pairing["cross_message"]
    assert pairing["verdict"].startswith("cross-message")


def test_no_clear_winner_does_not_pass():
    fields = whole_status()
    fields[("temp", 6)] = ("fixed32", tenths(lambda b, t: b.rh(t) * 1.15))     # a second RH, 15 % high
    fields[("temp", 5)] = ("fixed32", tenths(lambda b, t: b.temp(t) + 1.6))
    pairing = h.analyse(capture(fields=fields))["pairing"]
    assert not pairing["passed"] and pairing["verdict"].startswith("no clear winner")


def test_scoring_uses_fitted_ends_so_one_noisy_endpoint_changes_nothing():
    box = Box()
    heat_end = box.unheated_s + h.WINDOW_S - 20                    # the heat window's last sample

    def fields(spike):
        out = whole_status()
        out[("status", 4)] = ("varint", lambda b, t: b.rh(t - 1) + (8.0 if spike and abs(t - heat_end) < 1 else 0))
        out[("temp", 3)] = ("fixed32", tenths(lambda b, t: 22 + 2.5 * (b.temp(t) - 22)))   # the heater
        return out
    plain = h.analyse(capture(box=box, fields=fields(False)))["pairing"]
    spiked = h.analyse(capture(box=box, fields=fields(True)))["pairing"]
    order = lambda p: [(r["temperature"], r["rh"]) for r in p["ranking"]]
    assert spiked["passed"] and plain["passed"] and order(spiked) == order(plain)
    assert spiked["chosen"]["rh"] == plain["chosen"]["rh"] == "status 4"
    assert spiked["ranking"][0]["score"] * 3 <= spiked["ranking"][1]["score"]


def test_the_null_competitor_fails_a_temperature_that_does_not_follow_the_box():
    fields = {("status", 3): ("varint", lambda b, t: 22.0), ("status", 4): ("varint", lambda b, t: b.rh(t))}
    pairing = h.analyse(capture(fields=fields))["pairing"]
    assert len(pairing["ranking"]) == 1 and pairing["null"] is not None
    assert not pairing["passed"] and pairing["verdict"].startswith("no clear winner")
    good = h.analyse(capture())["pairing"]                                   # the true pair beats it by 3x
    assert good["passed"] and good["ranking"][0]["score"] * 3 <= good["null"]["score"]


@pytest.mark.parametrize("apart,groups", [(0.3, 1), (3.0, 2)])
def test_grouping_floor_two_fine_air_sensors(apart, groups):
    fields = {("status", 3): ("varint", lambda b, t: b.temp(t - 1)), ("status", 4): ("varint", lambda b, t: b.rh(t - 1)),
              ("temp", 1): ("fixed32", tenths(box_t)),
              ("temp", 2): ("fixed32", tenths(lambda b, t: b.temp(t) + apart))}
    result = h.analyse(capture(fields=fields))
    holding = [g for g in result["pairing"]["groups"]["temp"] if "GET_TEMP 1" in g][0]
    assert (("GET_TEMP 2" in holding) == (groups == 1))
    if groups == 1:
        assert result["pairing"]["passed"]


def test_grouping_allows_for_the_age_skew_during_a_fast_heat_up():
    box = Box(rate=2.0)
    fields = {("status", 3): ("varint", lambda b, t: b.temp(t - 2.0)),     # whole C, 2 s old
              ("status", 4): ("varint", lambda b, t: b.rh(t - 2.0)),
              ("temp", 5): ("fixed32", tenths(box_t))}
    groups = h.analyse(capture(box=box, fields=fields, age=2.0))["pairing"]["groups"]["temp"]
    assert ["GET_TEMP 5", "status 3"] in [sorted(g) for g in groups]


# ---------------------------------------------------------------- phases
def test_stopping_counts_as_cool_down():
    box = Box()
    end_heat = box.unheated_s + box.heat_s

    def states(i, t):
        if t >= end_heat and t < end_heat + 60:
            return "stopping"
        return box.state(t)
    result = h.analyse(capture(box=box, states=states))
    first_cool = next(r for r in capture(box=box, states=states) if r.get("kind") == "sample"
                      and r["elapsed_s"] >= end_heat)
    assert result["phases"]["cool_down"] == sum(1 for r in capture(box=box) if r.get("kind") == "sample"
                                                and r["elapsed_s"] >= first_cool["elapsed_s"])


def test_heat_starting_at_minute_63_is_found_from_the_state():
    result = h.analyse(capture(box=Box(unheated_min=63)))
    assert result["phases"]["heat_start_minute"] == 63.0 and result["pairing"]["passed"]


def test_fewer_than_5_cool_down_minutes_scores_the_heat_window_alone():
    result = h.analyse(capture(box=Box(cool_min=4)))
    assert result["phases"]["heat_window_only"]
    assert any("heat window alone" in n for n in result["notes"])
    assert result["pairing"]["passed"]


def test_a_lone_stop_sample_mid_heat_is_a_glitch_not_cool_down():
    box = Box()
    glitch_t = box.unheated_s + 600

    def states(i, t):
        return "stop" if abs(t - glitch_t) < 1 else box.state(t)
    result = h.analyse(capture(box=box, states=states))
    plain = h.analyse(capture(box=box))
    assert [g["minute"] for g in result["phases"]["glitches"]] == [round(glitch_t / 60.0, 1)]
    assert result["phases"]["cool_down"] == plain["phases"]["cool_down"]
    assert "glitch" in h.render(result)


# ---------------------------------------------------------------- 3-7
def test_whole_staircase_refreshing_every_sample_gives_hold_1_and_10():
    ms = h.analyse(capture())["min_samples"]
    assert ms["hold"] == pytest.approx(1.0) and ms["min_samples"] == 10 and ms["field"] == "status 4"


def test_a_fine_reading_held_for_60_s_gives_hold_near_3_and_30():
    fields = {("temp", 5): ("fixed32", tenths(lambda b, t: b.temp(60 * math.floor(t / 60)))),
              ("temp", 6): ("fixed32", tenths(lambda b, t: b.rh(60 * math.floor(t / 60))))}
    result = h.analyse(capture(fields=fields))
    ms = result["min_samples"]
    assert result["pairing"]["passed"], result["pairing"]["verdict"]
    assert ms["field"] == "GET_TEMP 6" and 2.5 <= ms["hold"] <= 3.5 and 25 <= ms["min_samples"] <= 35


def test_smooth_drift_with_fresh_samples_stays_at_10_and_rho_is_information():
    box = Box(drift=lambda t: 0.4 * math.sin(2 * math.pi * t / 3600.0) if t < 3600 else 0.0)
    fields = {("temp", 5): ("fixed32", lambda b, t: round(b.temp(t) * 100) / 100.0),
              ("temp", 6): ("fixed32", lambda b, t: round(b.rh(t) * 100) / 100.0)}
    result = h.analyse(capture(box=box, fields=fields))
    ms = result["min_samples"]
    assert ms["rho"] is not None and ms["rho"] >= 0.9
    assert ms["min_samples"] == 10 and result["pairing"]["passed"]


def test_white_noise_first_differences_autocorrelate_near_minus_a_half():
    rng = random.Random(7)
    noise = {}

    def noisy(b, t):
        if t not in noise:
            noise[t] = rng.gauss(0, 0.3)
        return round((b.rh(t) + noise[t]) * 100) / 100.0
    fields = {("temp", 5): ("fixed32", lambda b, t: round(b.temp(t) * 100) / 100.0),
              ("temp", 6): ("fixed32", noisy)}
    ms = h.analyse(capture(fields=fields))["min_samples"]
    assert -0.65 <= ms["r1d"] <= -0.35


def test_a_floor_above_150_cannot_resolve_and_the_line_is_time_only(monkeypatch):
    assert h.propose_min_samples(16.0) == {"hold": 16.0, "min_samples": 160, "reachable": False}
    assert h.propose_min_samples(1.0)["min_samples"] == 10
    monkeypatch.setattr(h.Report, "_hold", lambda self, field: 16.0)
    result = h.analyse(capture())
    assert result["proposed"] is None
    assert any("cannot resolve within the 1-hour trend window" in n and "time-only" in n.lower()
               for n in result["notes"])
    assert "leave humidity_reading None" in h.render(result)


def test_the_level_test_counts_are_information_and_never_fail_h1_for_whole_data():
    result = h.analyse(capture())
    rows = {r["temp_c"]: r for r in result["level_test"]}
    assert set(rows) == {45, 55, 65}
    assert rows[65]["samples"] > 180 and not rows[65]["decides"]
    assert "the time fallback ends the plan" in rows[65]["text"]
    assert result["h1_passed"]
    assert result["proposed"] == 'humidity_reading=HumidityReading("status", 1.0, 10, resolution_c=1.0)'


def test_noise_is_measured_unheated_and_in_the_last_12_heated_minutes():
    noise = h.analyse(capture(fields=fine_env()))["noise"]
    assert noise["unheated"]["ah"] is not None and noise["last_12_heated_minutes"]["ah"] is not None
    assert noise["sigma"] == max(noise["unheated"]["ah"], noise["last_12_heated_minutes"]["ah"])


def test_the_stuck_check_passes_a_moving_rh_and_fails_a_stuck_one():
    assert h.analyse(capture())["stuck"]["result"] == "pass"
    stuck = {("status", 3): ("varint", lambda b, t: b.temp(t)), ("status", 4): ("varint", lambda b, t: 50.0)}
    result = h.analyse(capture(fields=stuck))
    assert result["stuck"]["result"] == "fail" and not result["h1_passed"]


def test_room_ah_and_a_reference_hygrometer():
    result = h.analyse(capture(fields=fine_env()), room=(22.0, 45.0))
    room = result["room"]
    assert room["temp_c"] == pytest.approx(22.0) and room["rh"] == pytest.approx(50.0, abs=0.1)
    assert room["reference_ah"] == pytest.approx(h.ah(22.0, 45.0))
    assert room["difference"] == pytest.approx(room["ah"] - room["reference_ah"])
    assert "reference hygrometer" in h.render(result)


def test_a_truncated_file_or_another_end_does_not_pass(tmp_path):
    assert not h.analyse(capture(end=None))["h1_passed"]
    stopped = h.analyse(capture(end="stopped"))
    assert stopped["pairing"]["passed"] and not stopped["h1_passed"]
    assert any("time up" in n for n in stopped["notes"])


def test_the_command_line_reads_the_file_and_names_the_firmware(tmp_path, capsys):
    path = tmp_path / "openace-dry-capture-B-20261204-1001.jsonl"
    path.write_text("".join(json.dumps(r, allow_nan=False) + "\n" for r in capture(fields=fine_env()))
                    + '{"kind": "sam')                                      # a cut line is tolerated
    assert h.main([str(path), "--room", "22", "50"]) == 0
    out = capsys.readouterr().out
    assert "firmware V1.1.31" in out and "H1 PASSED" in out
    assert 'HumidityReading("env", 0.1, 10, resolution_c=0.1)' in out


# ---------------------------------------------------------------- code-review fixes
def test_a_heater_lag_leaves_refresh_unmeasurable_and_the_report_still_renders():
    """The dryer reads `starting` 6 minutes before the box warms: the first 5 heated minutes show no RH
    change, so `hold` cannot be measured and no line is proposed."""
    box = Box()

    def states(i, t):
        if box.unheated_s - 360 <= t < box.unheated_s:
            return "starting"
        return box.state(t)
    result = h.analyse(capture(box=box, states=states))
    assert result["min_samples"]["hold"] is None and result["min_samples"]["min_samples"] is None
    assert result["proposed"] is None
    assert any("did not change in the first 5 heated minutes" in n and "leave humidity_reading None" in n
               for n in result["notes"])
    text = h.render(result)
    assert "not measurable" in text and "leave humidity_reading None" in text


def test_a_continuous_float_rh_never_proposes_a_zero_resolution():
    fields = {("temp", 5): ("fixed32", box_t), ("temp", 6): ("fixed32", box_rh)}     # unrounded floats
    result = h.analyse(capture(fields=fields))
    assert result["pairing"]["passed"]
    line = result["proposed"]
    assert line is not None and ", 0.0," not in line and "resolution_c=0.0)" not in line
    import re
    q_rh, q_c = (float(x) for x in re.search(r'"env", ([0-9.e-]+), \d+, resolution_c=([0-9.e-]+)\)', line).groups())
    assert q_rh >= h.FLOAT_STEP_FLOOR and q_c >= h.FLOAT_STEP_FLOOR
    tiny = h.Field("temp", 6, 2)
    tiny.integer, tiny.step = False, {"rh": 0.0002}
    assert h._step_for_line(tiny, "rh") == h.FLOAT_STEP_FLOOR             # never below the floor
    assert any("at least this fine" in n for n in result["notes"])


def test_number_formatting_keeps_small_steps():
    assert h._num(1.0) == "1.0" and h._num(0.1) == "0.1" and h._num(0.0004) == "0.0004"


def test_a_glitch_run_is_reported_with_its_length():
    box = Box()
    glitch_t = box.unheated_s + 600

    def states(i, t):
        return "stop" if glitch_t <= t < glitch_t + 40 else box.state(t)
    result = h.analyse(capture(box=box, states=states))
    assert [(g["minute"], g["length"]) for g in result["phases"]["glitches"]] == [(round(glitch_t / 60.0, 1), 2)]
    text = h.render(result)
    assert "2 non-heating samples from minute" in text and "lone" not in text


def test_an_infinite_best_score_never_passes():
    flat = {("status", 3): ("varint", lambda b, t: b.temp(t)), ("status", 4): ("varint", lambda b, t: 50.0)}
    pairing = h.analyse(capture(fields=flat))["pairing"]
    assert pairing["ranking"][0]["score"] is None and not pairing["passed"]
    assert pairing["verdict"].startswith("no clear winner")
