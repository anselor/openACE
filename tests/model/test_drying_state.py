"""DRY-01 §4 saved state: FEATURE_LEVEL 9, optional additive `drying` (T14, T13 load half)."""
import pytest

from openace.model.persistence import FEATURE_LEVEL, SCHEMA_VERSION, from_document, to_document, RuntimeState
from openace.model.drying_plan import plan_record_from


def plan(**kw):
    rec = {"mode": "until_dry", "kind": "full", "temp_c": 45, "level_rh": 20, "room_temp_c": 22.5,
           "min_min": 360, "max_min": 720, "phase": "drying", "reason": "", "peak_seen": False,
           "unit_identity": "uid:0001", "slot_families": ["PLA"], "boot_id": "b1", "elapsed_s": 600,
           "saved_boottime": 1234.5, "heat_episodes": [[0, 600]], "episode_start_s": 0,
           "reference_rh": None, "cap_days": [], "cap_alerted": False, "orphan_run": None}
    rec.update(kw)
    return rec


def base(level):
    return {"schema": SCHEMA_VERSION, "features": level, "layout": "head_major", "wiring": [["ace0", 0, "h0"]]}


def test_level_is_at_least_9():
    assert FEATURE_LEVEL >= 9            # 10: RB-26 load `cause` and parked `from_hi_mm`


def test_a_level_8_document_loads_with_no_plans():
    doc = dict(base(8), dryer_derated={"ace0": {"nominal": 45, "cap": 40}})
    state = from_document(doc)
    assert state.drying == {}
    assert state.dryer_derated == {"ace0": {"nominal": 45, "cap": 40}}


def test_round_trip_keeps_plans_and_profiles():
    st = RuntimeState()
    st.drying = {"profiles": {"PLA": {"temp_c": 40, "level_rh": 15, "min_min": 120, "max_min": 240}},
                 "plans": {"ace0": plan()}}
    doc = to_document(st)
    assert doc["features"] == FEATURE_LEVEL
    again = from_document(doc)
    assert again.drying == st.drying


def test_level_9_read_by_a_level_8_style_reader_names_drying_as_dropped():
    from openace.model.persistence import unrecognized_document_paths, _ROOT_KEYS
    doc = dict(base(9), drying={"plans": {"ace0": plan()}})
    assert "drying" in _ROOT_KEYS
    keys = set(_ROOT_KEYS) - {"drying"}
    assert [k for k in doc if k not in keys] == ["drying"]


@pytest.mark.parametrize("bad", [
    {"mode": "forever"}, {"phase": "boiling"}, {"temp_c": "hot"}, {"temp_c": 90}, {"level_rh": 80},
    {"elapsed_s": -1}, {"heat_episodes": [[5, 1]]}, {"heat_episodes": "x"}, {"slot_families": "PLA"},
    {"min_min": 0}, {"max_min": 10}])
def test_a_malformed_plan_is_dropped_not_corrupt(bad):
    assert plan_record_from(plan(**bad)) is None
    doc = dict(base(9), drying={"plans": {"ace0": plan(**bad), "ace1": plan()}})
    assert set(from_document(doc).drying["plans"]) == {"ace1"}


def test_a_malformed_drying_section_reads_as_empty():
    for junk in ("x", 3, [1], {"plans": "x", "profiles": 4}):
        assert from_document(dict(base(9), drying=junk)).drying in ({}, {"plans": {}, "profiles": {}})


def _store():
    from tests.binding.test_state_store import make_store
    return make_store()


def test_store_loads_plans_and_drops_a_derate_record_beside_one():
    """T13 (load half): a saved plan and a saved dryer_derated record for the same unit: the record goes."""
    s = _store()
    st = RuntimeState(wiring={("ace0", 0): "h0"})
    st.dryer_derated = {"ace0": {"nominal": 45, "cap": 40}}
    st.drying = {"profiles": {}, "plans": {"ace0": plan(), "ace9": plan()}}
    warnings = s.load_document(to_document(st))
    assert s.dryer_derated == {}
    assert set(s.drying["plans"]) == {"ace0"}
    assert any("derate record" in w for w in warnings) and any("ace9" in w for w in warnings)
    import ast
    doc = ast.literal_eval(s.to_literal())
    assert doc["drying"]["plans"]["ace0"]["mode"] == "until_dry"


def test_level_9_document_read_by_level_8_build_warns_it_drops_drying(monkeypatch):
    """T14 (downgrade half): the store's newer-feature warning names `drying`."""
    import openace.binding.state_store as ss
    import openace.model.persistence as pm
    s = _store()
    st = RuntimeState(wiring={("ace0", 0): "h0"})
    st.drying = {"profiles": {}, "plans": {"ace0": plan()}}
    doc = to_document(st)
    monkeypatch.setattr(ss, "FEATURE_LEVEL", 8)
    monkeypatch.setattr(pm, "FEATURE_LEVEL", 8)
    monkeypatch.setattr(pm, "_ROOT_KEYS", pm._ROOT_KEYS - {"drying"})
    warnings = s.load_document(doc)
    assert any("will drop" in w and "drying" in w for w in warnings), warnings


def test_a_saved_run_left_behind_is_checked():
    from openace.model.drying_plan import plan_record_from
    assert plan_record_from(dict(plan(), orphan_run=[45, 7200]))["orphan_run"] == [45, 7200]
    assert plan_record_from({k: v for k, v in plan().items() if k != "orphan_run"})["orphan_run"] is None
    for bad in ([45], [80, 7200], ["45", 7200], [45, -1], "45"):
        assert plan_record_from(dict(plan(), orphan_run=bad)) is None
