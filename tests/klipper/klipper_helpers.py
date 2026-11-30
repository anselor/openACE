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
        lambda gcmd: (gcode.run("G90"), gcode.run("G0 X-13 Y80 F6000"))
    return r


def refused(r, line, fragment):
    with pytest.raises(FakeCommandError) as excinfo:
        r.run(line)
    assert fragment in str(excinfo.value), str(excinfo.value)
    return str(excinfo.value)
