"""Small helpers shared by the Klipper-level tests (formerly in test_qualify.py)."""
import pytest

from tests.klipper.fake_klippy import FakeCommandError


def booted(rig, **kw):
    """h0 <- ace0:0 (PLA 210) verified empty, and a park macro that actually moves to its declared
    target so the position check can pass."""
    r = rig(**kw)
    r.setup_map()
    gcode = r.printer.lookup_object("gcode")
    r.printer.lookup_object("gcode_macro _OPENACE_ZRU_PARK").on_call = \
        lambda gcmd: (gcode.run("G90"), gcode.run("G0 X-13 Y285 F6000"))
    return r


def refused(r, line, fragment):
    with pytest.raises(FakeCommandError) as excinfo:
        r.run(line)
    assert fragment in str(excinfo.value), str(excinfo.value)
    return str(excinfo.value)


def remembered(obj, head, unit=None, slot=None):
    """RB-28: the state a head's own record would be in after a restart -- naming its source as
    history -- so a plain OPENACE_RECOVER settles it by the head sensor (P0). This replaces the removed
    `CONFIRM=1`: a test that needs a known source puts it on the record, it never asks."""
    from openace.model.loaded import Evidence, FilamentIdentity, HeadLoad
    from openace.model.topology import Destination
    d = Destination(head, unit, slot)
    key = head if unit is None else "%s:%d" % (unit, slot)
    identity = obj.store.identities.get(key) or FilamentIdentity()
    obj.store.loaded.set(head, HeadLoad.loaded(d, identity, Evidence.PERSISTED))
