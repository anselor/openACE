from openace.coordinator.measure import MeasureMixin, MeasureTrial
from openace.coordinator.qualify import QualifyMixin, Trial
from openace.coordinator.recovery import RecoveryMixin
from openace.coordinator.select import Coordinator


def test_safety_relevant_method_resolution_is_pinned():
    # Step 6 deletes these assertions when workflows cease to be mixins.
    assert Coordinator._halt is MeasureMixin._halt
    assert Coordinator._assess_guard is MeasureMixin._assess_guard
    assert Coordinator.qualify_stop is MeasureMixin.qualify_stop
    assert Coordinator.qualify_abort is MeasureMixin.qualify_abort
    assert Coordinator.recover is QualifyMixin.recover
    # Lifecycle ownership moved to OperationManager in step 3.
    for name in ("_begin_op", "_end_op", "_track_slot", "_restore_quieted",
                 "_raise_motion_hold"):
        assert not hasattr(Coordinator, name)
    assert Coordinator.abort is RecoveryMixin.abort


def test_measure_overrides_delegate_ordinary_trials_to_qualification(rig, monkeypatch):
    calls = []
    monkeypatch.setattr(QualifyMixin, "_halt",
                        lambda self, trial, op, stage, reason, stop:
                        calls.append((trial, op, stage, reason, stop)) or "qualified")
    ordinary = object()
    assert rig["coord"]._halt(ordinary, "op", "stage", "why", True) == "qualified"
    assert calls == [(ordinary, "op", "stage", "why", True)]


def test_measure_halt_clears_measurement_credit_before_delegating(rig, monkeypatch):
    seen = []
    monkeypatch.setattr(QualifyMixin, "_halt",
                        lambda self, trial, *args: seen.append(
                            (trial.candidate, trial.probe_credit_remaining)) or "qualified")
    trial = object.__new__(MeasureTrial)
    trial.candidate, trial.probe_credit_remaining = 123, 45
    assert rig["coord"]._halt(trial, "op", "stage", "why", False) == "qualified"
    assert seen == [(None, 0)]


def test_unit_subscription_records_observation_before_waking_waiters(rig):
    unit = rig["unit"]
    names = [getattr(cb, "__name__", "") for cb in unit._subs[:3]]
    assert names == ["_record_observation", "deliver", "on_unit_event"]
