def test_unit_subscription_records_observation_before_waking_waiters(rig):
    unit = rig["unit"]
    names = [getattr(cb, "__name__", "") for cb in unit._subs[:3]]
    assert names == ["_record_observation", "deliver", "on_unit_event"]
