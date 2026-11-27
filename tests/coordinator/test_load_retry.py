"""Every feeding error: pull back and retry up to load_attempts, then pause (operator, 2026-09-28)."""
from openace.model.loaded import Evidence


def test_a_failed_purge_is_pulled_back_and_retried_then_loads(rig):
    coord, printer = rig["coord"], rig["printer"]
    coord.config.load_attempts = 3
    printer.fail_next("finish_load", reason="purge failed")
    out = coord.select_tool(0)
    assert out.ok, out
    methods = [m for m, _h, _o in printer.calls]
    assert methods.count("finish_load") == 2                 # the failed one and the retry
    assert "unload_prep" in methods                          # the pull-back between them
    load = coord.loaded.get("h0")
    assert load.state == "loaded" and load.verified
    assert "attempt 2 of 3" in coord.last_note
    assert not getattr(coord, "paused", None)


def test_attempts_exhausted_pauses_and_keeps_the_source(rig):
    coord, printer = rig["coord"], rig["printer"]
    coord.config.load_attempts = 2
    real = printer.finish_load
    def always_fails(*args, **kwargs):
        printer.fail_next("finish_load", reason="purge failed")
        return real(*args, **kwargs)
    printer.finish_load = always_fails
    out = coord.select_tool(0)
    assert not out.ok and out.stage == "finish_load" and "attempt 2 of 2" in out.reason, out
    assert coord.paused and coord.paused["tool"] == 0
    load = coord.loaded.get("h0")
    assert load.evidence is Evidence.IN_TRANSIT and load.destination.slot == 0


def test_one_attempt_does_not_retry(rig):
    coord, printer = rig["coord"], rig["printer"]
    assert coord.config.load_attempts == 1
    printer.fail_next("finish_load", reason="purge failed")
    out = coord.select_tool(0)
    assert not out.ok
    assert [m for m, _h, _o in printer.calls].count("finish_load") == 1
