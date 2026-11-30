"""Codex (2026-09-20): LOAD_FILAMENT must reconcile the print lifecycle before it resolves the tool,
so a finished job's map cannot pass the head check and then select a different head."""
from tests.klipper.test_full_extra import rig  # noqa: F401
from tests.klipper.klipper_helpers import booted
from openace.model.maps import JobMap
from openace.model.topology import Destination
from openace.coordinator.select import Outcome


def test_finished_job_load_still_respects_physical_head(rig):
    r = booted(rig)
    # 2026-09-24: a tool IS the route, so moving T2 from h1-by-hand to ace0:2 is ONE command that
    # replaces its source. The earlier unmap-then-wire-then-map dance existed only because wiring did.
    r.run('OPENACE_MAP_TOOL TOOL=2 HEAD=h1 UNIT=ace0 SLOT=2')
    g = r.printer.lookup_object('gcode')
    g.register_command('LOAD_FILAMENT', lambda c: None)
    r.obj._take_over_filament_macros()
    r.obj._job_map = JobMap({2: Destination('h0', 'ace0', 0)}, r.obj.store.default_map.assigned())
    r.obj.job_active = True
    r.obj._job_established = True
    r.printer.lookup_object('print_stats').note_complete()
    seen = []
    r.obj.routing.select = lambda tool, d: (seen.append(d) or Outcome(True, 'done', '', 'test'))
    try:
        r.run('LOAD_FILAMENT T=0 TOOL=2')
    except Exception:
        pass
    assert not seen or all(d.head == 'h0' for d in seen), seen
