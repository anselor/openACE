"""REL-04 F2a: printer.openace and openace_ui hand back unchanged sections as the objects already
served, and every change still shows up in the next build -- including the inputs the review found
change with no publish and no invalidation."""
import copy
import json
from types import SimpleNamespace

from tests.klipper.test_full_extra import rig  # noqa: F401  (fixture)
from tests.klipper.test_zero_unit_runtime import manual_printer  # noqa: F401  (fixture)


class Served:
    """Builds printer.openace and openace_ui the way a reader triggers them, and checks each build
    against the previous one and against a build with no reuse at all."""

    def __init__(self, obj):
        self.obj = obj
        self.status = obj._get_status_now()
        self.ui = self._ui()
        self.copies = (copy.deepcopy(self.status), copy.deepcopy(self.ui))

    def _ui(self):
        self.obj.ui_status.invalidate()
        return self.obj.ui_status.get_status()

    def _fresh(self, build):
        """`build()` with section reuse switched off everywhere."""
        import openace.binding.ui_status as ui_status
        host_globals = type(self.obj)._get_status_now.__globals__        # the extra's module namespace
        plain = lambda new, previous: (dict(new), 0)                     # noqa: E731
        saved = (ui_status.reuse_equal_sections, host_globals["reuse_equal_sections"])
        ui_status.reuse_equal_sections = host_globals["reuse_equal_sections"] = plain
        served = self.obj.__dict__.get("_status_served")
        try:
            return build()
        finally:
            ui_status.reuse_equal_sections, host_globals["reuse_equal_sections"] = saved
            self.obj._status_served = served                             # the reference is not "served"

    def next(self):
        """The next build of both objects; returns the names of the changed printer.openace sections
        and openace_ui sections."""
        status, ui = self.obj._get_status_now(), self._ui()
        # The objects served before were never changed afterwards.
        assert (self.status, self.ui) == self.copies
        changed = []
        assert status is not self.status                                 # every build: a new dict
        for before, after in ((self.status, status), (self.ui, ui)):
            names = set()
            if after is before:                                          # openace_ui with equal content
                changed.append(names)
                continue
            for key, value in after.items():
                if key not in before or key == "revision":
                    continue
                if before[key] == value and type(before[key]) is type(value):
                    if isinstance(value, (dict, list)):
                        assert value is before[key], key                 # equal: the served object
                else:
                    if isinstance(value, (dict, list)):
                        assert value is not before[key], key             # changed: a new object
                    names.add(key)
            changed.append(names)
        fresh_status = self._fresh(self.obj._get_status_now)
        assert json.dumps(status, sort_keys=True) == json.dumps(fresh_status, sort_keys=True)
        self.status, self.ui = status, ui
        self.copies = (copy.deepcopy(status), copy.deepcopy(ui))
        return changed


def test_an_idle_rebuild_reuses_every_section(rig):
    r = rig()
    served = Served(r.obj)
    r.obj.units["ace0"].poller.stop()                                    # nothing moves ids_remaining
    r.wait(lambda: False, timeout=0.2)
    served.next()
    status, ui = served.next()
    assert status == set() and ui == set()
    assert r.obj.cost_report.counters.read("sections_reused") > 0


def test_every_quiet_input_shows_up_in_the_next_build(rig):
    r = rig()
    obj = r.obj
    served = Served(obj)

    def changed(step):
        step()
        return served.next()

    # an M23 select with no M24: staged, then blocked
    status, _ = changed(lambda: setattr(obj, "_staged", SimpleNamespace(blocked_reason=None)))
    assert "job" in status and obj.get_status(0.0) is not None
    status, _ = changed(lambda: setattr(obj._staged, "blocked_reason", "T3 is not mapped"))
    assert "job" in status and served.status["job"]["staged"] == "blocked"
    # a deferred temperature
    status, _ = changed(lambda: setattr(obj, "_pending_temp", {"h1": 215.0}))
    assert status
    # identity persistence unsaved, then failed
    for state in ("unsaved", "failed"):
        status, _ = changed(lambda state=state: setattr(obj, "identity_persistence", state))
        assert "devices" in status and served.status["devices"]["identity_persistence"] == state
    # a sensor note
    status, _ = changed(lambda: obj.printer_actions._sensor_notes.__setitem__("h0", "runout sensor left off"))
    assert status
    # a config notice
    status, ui = changed(lambda: setattr(obj, "_config_notices",
                                         [{"kind": "ignored_option", "label": "[openace] old_key"}]))
    assert "config_notice" in ui
    # a retired warning
    obj._note_output("!! openace: selecting T2 failed at unload")
    status, ui = changed(obj.retire_warnings)
    assert "retired_warnings" in ui
    # TIP_SELECT
    status, _ = changed(lambda: r.run("OPENACE_TIP_SELECT MATERIAL=PLA PROFILE=recipe:abs"))
    assert "tip_shaping" in status
    # connection lost and restored
    driver = obj.units["ace0"].driver
    obj.units["ace0"].poller.stop()
    from openace.transport.session import ConnectionEvent
    status, ui = changed(lambda: driver.on_connection(ConnectionEvent("ace0", driver.session.session, False, "unplugged")))
    assert "devices" in status and served.status["devices"]["units"]["ace0"]["connected"] is False
    status, ui = changed(lambda: setattr(driver, "_connected", True))
    assert "devices" in status


def test_a_quarantine_expiry_with_no_new_id_shows_up_in_the_next_build(rig):
    r = rig()
    runtime = r.obj.units["ace0"]
    runtime.poller.stop()
    r.wait(lambda: False, timeout=0.3)
    served = Served(r.obj)
    before = served.status["devices"]["units"]["ace0"]["ids_remaining"]
    issued = runtime.ids.status()["issued"]
    r.printer.get_reactor().advance(61)                                  # every quarantine runs out
    status, _ = served.next()
    assert runtime.ids.status()["issued"] == issued                       # no new ID was allocated
    assert "devices" in status
    assert served.status["devices"]["units"]["ace0"]["ids_remaining"] > before


def test_a_unit_removed_while_idle_shows_up_in_the_next_build(manual_printer):
    r = manual_printer()
    r.run('OPENACE_UNIT_ADD UNIT=ace0 GENERATION=ace2 USB_SERIAL=ABSENT_A')
    served = Served(r.obj)
    status, ui = (lambda: (r.run('OPENACE_UNIT_REMOVE UNIT=ace0'), served.next())[1])()
    assert "unit_settings" in status and "devices" in status and "units" in ui
    assert served.status["unit_settings"] == {}


def test_only_job_hold_changing_gives_a_new_job_and_leaves_the_served_one_alone(rig):
    r = rig()
    obj = r.obj
    served = Served(obj)
    served_job = served.ui["job"]
    before = copy.deepcopy(served_job)
    obj._hold_status = lambda: {"state": "held", "tool": 3}
    _, ui = served.next()
    assert ui == {"job"}
    assert served.ui["job"] is not served_job and served.ui["job"]["hold"] == {"state": "held", "tool": 3}
    assert served_job == before                                          # A's job was not changed
