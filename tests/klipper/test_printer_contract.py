"""Separation batch A4 (2026-09-21): the printer interface is the ONE contract a target implements, and a
target that lacks a required method is refused before any hook, timer or port is started."""
from tests.klipper.test_full_extra import rig  # noqa: F401
from openace.interfaces.printer import (OPTIONAL_PRINTER_METHODS, REQUIRED_PRINTER_METHODS,
                                        missing_printer_methods)


def test_the_zr_ultra_printer_satisfies_the_required_contract(rig):
    r = rig()
    target = r.obj.printer_actions
    assert missing_printer_methods(target) == []
    assert all(callable(getattr(target, name, None)) for name in OPTIONAL_PRINTER_METHODS)


def test_the_simulator_satisfies_the_required_contract():
    from tests.emulator.printer_sim import PrinterSim
    assert set(REQUIRED_PRINTER_METHODS) <= set(name for name in dir(PrinterSim) if callable(getattr(PrinterSim, name)))
    assert not set(REQUIRED_PRINTER_METHODS) & set(OPTIONAL_PRINTER_METHODS)


def test_a_target_missing_a_required_method_is_refused_before_it_starts(rig):
    """The host checks the contract before `start()`: an incomplete target installs nothing and the
    refusal names what is missing, in status."""
    import types
    r = rig()
    started = []

    class Stub:
        pass
    stub = Stub()
    for name in REQUIRED_PRINTER_METHODS:
        if name not in ("mounted", "verify_motion_stopped"):
            setattr(stub, name, lambda *a, **k: None)
    stub.start = lambda: started.append(True)
    r.obj.adapter.make_printer = lambda host, **kw: stub
    r.obj.printer_actions.stop()
    r.obj.printer_actions = None
    r.obj.drivers_loaded = False
    r.obj._start_units()
    assert started == [] and r.obj.printer_actions is None
    assert "verify_motion_stopped" in r.obj.printer_refusal and "mounted" in r.obj.printer_refusal
    r.run("OPENACE_STATUS")
    assert any("lacks required methods" in line for line in r.printer.lookup_object("gcode").responses)
