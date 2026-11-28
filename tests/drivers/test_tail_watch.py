"""The unit lets go of a spent spool's tail with the last of it in its gears; it is advanced once."""
class _Sent:
    ok, error, handle = True, "", 1


def test_the_slot_is_advanced_once_when_the_assist_disengages():
    from openace.drivers import runtime
    cls = next(v for v in vars(runtime).values() if isinstance(v, type) and hasattr(v, "_observe_tail"))
    drv = object.__new__(cls)
    sent = []
    drv.unit_id, drv._seq, drv._present = "ace0", 0, [True, False]
    drv._now = lambda: 100.0
    drv._usable = lambda slot: True
    drv.config = type("C", (), {"feed_speed": 50, "request_timeout_s": 2.0})()
    drv.session = type("S", (), {"send": lambda self, method, params, timeout, cb, op_id=None: (sent.append((method, params)), _Sent())[1]})()
    drv.watch_spent_slot(1)
    slots = lambda word: [{"slot_status": "ready"}, {"slot_status": word}]
    drv._observe_tail({"slots": slots("assisting"), "feed_assist_count": 1, "cont_assist_time": 3.0})
    assert not sent                                            # still engaged
    drv._observe_tail({"slots": slots("ready"), "feed_assist_count": 1, "cont_assist_time": 3.0})
    assert not sent                                            # idle between bursts is not disengaged
    drv._observe_tail({"slots": slots("ready"), "feed_assist_count": 0, "cont_assist_time": 0.0})
    assert sent == [("feed_filament", {"index": 1, "length": 100, "speed": 50})]
    drv._observe_tail({"slots": slots("ready"), "feed_assist_count": 0, "cont_assist_time": 0.0})
    assert len(sent) == 1                                      # once
    drv._present[1] = True                                     # a new spool arrives: the watch ends
    drv._observe_tail({"slots": slots("ready"), "feed_assist_count": 0})
    assert drv._tail_watch is None
