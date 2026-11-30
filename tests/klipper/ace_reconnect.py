"""A known harness race, made explicit: after a test closes the emulated ACE's link, the unit reopens
on a reactor timer, and an OPENACE_RECOVER sent straight away can run before it has. RECOVER then
refuses ("disconnected; stop unconfirmed"), and the refusal says to reconnect and run it again, which
is what a person does. This waits for the reopen (as RESUME's own preparation does) and runs it once
more. Any other refusal is raised unchanged."""
from tests.klipper.fake_klippy import FakeCommandError

RECOVER_H0 = 'OPENACE_RECOVER HEAD=h0 CONFIRM=1 UNIT=ace0 SLOT=0'


def recover_after_reconnect(r, command=RECOVER_H0, unit='ace0'):
    try:
        r.run(command)
    except FakeCommandError as exc:
        if 'disconnected' not in str(exc):
            raise
        runtime = r.obj.units[unit]
        assert r.wait(lambda: runtime.driver is not None and runtime.driver.snapshot().connected
                      and not getattr(runtime, '_auto_reopen_pending', False), timeout=20.0), str(exc)
        r.run(command)
