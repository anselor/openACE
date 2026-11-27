"""The core's record of what units observed of its moves (openace/coordinator/observations.py)."""
from openace.interfaces.types import Event, EventKind, Observation, OBS_MEASURED


def _event(kind, source, session, observation):
    return Event(kind, source, session, 1, observation.op_id, {"slot": 0, "observation": observation})


def test_a_unit_files_evidence_only_under_its_own_name_session_and_completion(rig):
    """Codex review of ea354d6: a faulty unit must not be able to file evidence for another unit,
    another session, or from an event that is not a motion completion."""
    c = rig['coord']
    own = Observation("ace0", 1, 0, "op-own", OBS_MEASURED, travel_mm=5.0)
    c._record_observation(_event(EventKind.MOTION_DONE, "ace0", 1, own))
    assert c._measured_travel("ace0", 1, "op-own")[0] == 5.0
    forged = Observation("ace9", 1, 0, "op-forged", OBS_MEASURED, travel_mm=5.0)
    c._record_observation(_event(EventKind.MOTION_DONE, "ace0", 1, forged))
    stale = Observation("ace0", 7, 0, "op-stale", OBS_MEASURED, travel_mm=5.0)
    c._record_observation(_event(EventKind.MOTION_DONE, "ace0", 1, stale))
    wrong_kind = Observation("ace0", 1, 0, "op-kind", OBS_MEASURED, travel_mm=5.0)
    c._record_observation(_event(EventKind.SLOT_INSERTED, "ace0", 1, wrong_kind))
    assert c._observation("ace9", 1, "op-forged") is None
    assert c._observation("ace0", 7, "op-stale") is None
    assert c._observation("ace0", 1, "op-kind") is None


def test_a_measured_travel_that_is_not_a_finite_number_is_not_travel(rig):
    c = rig['coord']
    bad = Observation("ace0", 1, 0, "op-nan", OBS_MEASURED, travel_mm=float("nan"))
    c._record_observation(_event(EventKind.MOTION_DONE, "ace0", 1, bad))
    travel, why, _ = c._measured_travel("ace0", 1, "op-nan")
    assert travel is None and "finite" in why
