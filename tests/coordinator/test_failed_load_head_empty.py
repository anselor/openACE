"""UX-11 (owner, 2026-11-29): a failed load whose last pull-back completed, with the head sensor reading
clear, leaves the head recorded EMPTY ("Why is there confusion at all about the state?"), and the slot's
own position on record says where the pull-back left it (RB-25, RB-28). Anything weaker leaves the
in-transit record as it was."""
from openace.binding.ui_status import slot_position
from openace.model.loaded import Evidence
from tests.coordinator.test_slot_distances import A, tube_rig

NEVER = {0: 99999.0, 1: 1400.0}       # slot 0's filament never reaches the head's sensor


def test_a_failed_load_pulled_back_with_the_sensor_clear_leaves_the_head_empty(rig):
    c, u, p, tube, store = tube_rig(rig, head_at=NEVER)
    out = c.select_tool(0)
    assert not out.ok and out.stage == "feed", out
    load = c.loaded.get("h0")
    assert load.state == "empty" and load.evidence is Evidence.TOOLHEAD_SENSOR, load
    record = c.loaded.parked(A)
    # Pulled back towards where it started (rest), as a withdrawal home records it: near rest, with
    # what the ACE counted back and from how far out.
    assert record["exact"] and record["out_mm"] == 0.0, record
    assert record["from_mm"] == 3000.0 and 0 < record["back_mm"] <= 3000.0, record
    assert c._position(A)[0] == "rest"
    assert slot_position(c.loaded.parked_records(), "ace0", 0) == "rest"


def test_after_several_attempts_the_head_is_settled_only_with_a_narrow_position(rig):
    """A retry starts from a range (RB-27). The head is recorded empty only when the slot's position
    after the last pull-back is known within a safe span; otherwise it stays in transit."""
    c, u, p, tube, store = tube_rig(rig, head_at=NEVER, under_read=1.0)
    c.config.load_attempts = 2
    out = c.select_tool(0)
    assert not out.ok, out
    load, record = c.loaded.get("h0"), c.loaded.parked(A)
    if load.state == "empty":
        assert record is not None and record["exact"] and record["out_mm"] is not None, record
        assert record["out_mm"] - record.get("low_mm", record["out_mm"]) <= 250, record
    else:
        assert load.evidence is Evidence.IN_TRANSIT and load.destination == A, load


def test_an_incomplete_pull_back_keeps_the_head_in_transit(rig):
    c, u, p, tube, store = tube_rig(rig, head_at=NEVER)
    real = c._overfeed_retract

    def short(*args, **kwargs):
        summary = real(*args, **kwargs)
        summary["remaining_mm"] = 500.0                      # half a metre still out
        return summary
    c._overfeed_retract = short
    out = c.select_tool(0)
    assert not out.ok
    load = c.loaded.get("h0")
    assert load.evidence is Evidence.IN_TRANSIT and load.destination == A, load


def test_a_head_sensor_reading_filament_keeps_the_head_in_transit(rig):
    c, u, p, tube, store = tube_rig(rig, head_at=NEVER)
    real = c._load_pull_back

    def then_present(*args, **kwargs):
        result = real(*args, **kwargs)
        p.set_sensor("h0", True)
        return result
    c._load_pull_back = then_present
    out = c.select_tool(0)
    assert not out.ok
    assert c.loaded.get("h0").evidence is Evidence.IN_TRANSIT


def test_a_feed_after_the_pull_back_spoils_the_evidence(rig):
    """A completed pull-back followed by more forward feed (the assisted load's own retry) is not the
    last motion: no empty record from it."""
    c, u, p, tube, store = tube_rig(rig, head_at=NEVER)
    c._ux11_pulled_home = None
    real = c._load_pull_back

    def then_feed(d, op, serial, forward, frozen):
        result = real(d, op, serial, forward, frozen)
        c.adaptive_status["attempts"].append({"source": str(d), "probe": {"travel_mm": 10.0}})
        return result
    c._load_pull_back = then_feed
    out = c.select_tool(0)
    assert not out.ok
    assert c.loaded.get("h0").evidence is Evidence.IN_TRANSIT


# ----- review 2026-12-02: several attempts, under-reading reverse counts, then the other slot -------
import pytest  # noqa: E402

from tests.coordinator.test_slot_distances import B, HUB_AT, UNDER_READS, distances  # noqa: E402


@pytest.mark.parametrize("attempts", [2, 5])
@pytest.mark.parametrize("under_read", UNDER_READS)
def test_after_several_failed_attempts_an_empty_head_has_a_true_narrow_slot_position(rig, attempts, under_read):
    """Review blocker 2026-12-02: a wide reverse-reading range (low 0, upper 1140-2850 mm) became a
    "rest" record; a reload learned 1050 mm for a 1650 mm route and B jammed into A at the hub. The head
    is recorded empty only with a narrow position that contains where the filament really is; the
    other slot then loads without meeting it. Otherwise the in-transit record stands, as before."""
    c, u, p, tube, store = tube_rig(rig, head_at=NEVER, under_read=under_read)
    c.config.load_attempts = attempts
    out = c.select_tool(0)
    assert not out.ok
    if c.loaded.get("h0").state != "empty":
        assert c.loaded.get("h0").evidence is Evidence.IN_TRANSIT
        return
    record = c.loaded.parked(A)
    assert record is not None and record["exact"] and record["out_mm"] is not None, record
    low, high = record.get("low_mm", record["out_mm"]), record["out_mm"]
    assert high - low <= 250, record
    fraction = c._fraction()
    slack = (1.0 - fraction) * float(record.get("from_mm") or 0.0) + 10.0   # a near-rest record's error
    assert low - 10.0 <= tube.pos[0] <= high + slack, (tube.pos[0], record)
    out = c.select_tool(1)
    assert out.ok, out
    assert c.loaded.get("h0").destination == B
    assert tube.pos[0] < HUB_AT[0]


@pytest.mark.parametrize("under_read", UNDER_READS)
def test_a_wide_approx_record_is_localized_not_called_rest(rig, under_read):
    """`_pull_home` with an EXACT+approx record wider than a safe span finds the slot instead of
    trusting its low end (which may read rest with the filament a metre out)."""
    c, u, p, tube, store = tube_rig(rig, under_read=under_read)
    tube.pos[0] = 1100.0
    c.loaded.set_parked(A, 1140.0, exact=True, approx=True, low_mm=0.0)
    calls, rested = [], []
    real_localize, real_set = c._localize, c.loaded.set_parked
    c._localize = lambda d, op, low, high, home=False: (calls.append((d, low, high)),
                                                        real_localize(d, op, low, high, home))[1]

    def watch(d, out_mm, exact=False, **kw):
        if d == A and out_mm == 0.0 and not calls:
            rested.append(kw)                # "at rest" written before anything looked for it
        return real_set(d, out_mm, exact, **kw)
    c.loaded.set_parked = watch
    out = c.select_tool(1)
    assert calls and calls[0] == (A, 0.0, 1140.0), calls
    assert not rested, rested
    assert tube.pos[0] < HUB_AT[0]           # never left in the shared hub


def test_some_failed_load_scenarios_do_settle_the_head(rig):
    """The parametrized cases above are not all vacuous: from rest, one attempt settles it."""
    c, u, p, tube, store = tube_rig(rig, head_at=NEVER, under_read=0.95)
    assert not c.select_tool(0).ok
    assert c.loaded.get("h0").state == "empty"
    assert c.select_tool(1).ok and tube.pos[0] < HUB_AT[0]


@pytest.mark.parametrize("which", ["_closed", "_aborting"])
def test_a_closed_or_aborting_operation_keeps_the_head_in_transit(rig, which):
    c, u, p, tube, store = tube_rig(rig, head_at=NEVER)
    real = c._settle_failed_load

    def settle(d, op):
        setattr(c, which, lambda _op: "stop pressed")
        return real(d, op)
    c._settle_failed_load = settle
    c.select_tool(0)
    assert c.loaded.get("h0").evidence is Evidence.IN_TRANSIT


def test_a_fixed_path_slot_keeps_the_head_in_transit(rig):
    """An [openace_path] slot has no position record: a 5 % leftover could sit in the hub."""
    c, u, p, tube, store = tube_rig(rig, head_at=NEVER)
    c.config.path_clear_mm["ace0:0"] = 75
    assert not c._rb25(A)
    assert not c.select_tool(0).ok
    assert c.loaded.get("h0").evidence is Evidence.IN_TRANSIT


def _attempt(c, start, forward, reverse):
    """This attempt's own records: started at `start` (lo, hi), fed `forward`, pulled back `reverse`."""
    c._rb25_attempt = (A, start[0], start[1], "near", None)
    c.adaptive_status = {"attempts": [{"source": str(A), "probe": {"travel_mm": forward}},
                                      {"source": str(A), "overfeed_retract": {"actual_mm": reverse}}]}
    c._feed_mark = None


def test_a_retry_from_a_narrow_range_records_that_range(rig):
    """RB-27 range branch: a retry that started 100-140 mm out, fed 300 and read 270 back."""
    c, u, p, tube, store = tube_rig(rig)
    f = c._fraction()
    _attempt(c, (100.0, 140.0), 300.0, 270.0)
    out_mm, extra = c._failed_load_position(A)
    assert out_mm == pytest.approx(140.0 + 300.0 - 270.0 * f)
    assert extra["approx"] and extra["low_mm"] == pytest.approx(100.0 + 300.0 - 270.0 / f)


def test_a_retry_from_a_wide_range_has_no_position_to_record(rig):
    c, u, p, tube, store = tube_rig(rig)
    _attempt(c, (0.0, 600.0), 1500.0, 1350.0)
    assert c._failed_load_position(A) is None
    c._rb25_attempt = None
    assert c._failed_load_position(A) is None             # where it started is not known


def test_a_range_ending_at_rest_is_a_near_rest_record_with_what_it_took(rig):
    """Review nit 2026-12-02: a bare `out_mm 0` record would let the next load learn from it as from an
    exact rest; it carries `back_mm` and `from_mm`, as a withdrawal home's does."""
    c, u, p, tube, store = tube_rig(rig)
    _attempt(c, (0.0, 10.0), 300.0, 350.0)
    out_mm, extra = c._failed_load_position(A)
    # `from_mm` the lower estimate of where the withdrawal started, `from_hi_mm` the upper (RB-26 F2)
    assert out_mm == 0.0 and extra == {"back_mm": 350.0, "from_mm": 300.0, "from_hi_mm": 310.0,
                                       "pulled_home": True}          # RB-36 rev 4: the failed-load pull-back is tagged
    assert c._save_parked(A, out_mm, exact=True, **extra)
    record = c.loaded.parked(A)
    assert record["from_hi_mm"] >= record["from_mm"], record
    assert c._rest_info(A)[:2] == (350.0, 300.0)


@pytest.mark.parametrize("start", [(0.0, 10.0), (5.0, 5.0), (0.0, 40.0)])
def test_every_near_rest_record_has_from_hi_at_least_from(rig, start):
    c, u, p, tube, store = tube_rig(rig)
    _attempt(c, start, 300.0, 400.0)
    position = c._failed_load_position(A)
    assert position is not None and position[0] == 0.0, position
    extra = position[1]
    assert extra.get("from_hi_mm", extra["from_mm"]) >= extra["from_mm"], extra
