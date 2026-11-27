from types import SimpleNamespace

from openace.coordinator.adaptive_flow import AdaptiveFlowMixin
from openace.model.maps import DefaultToolMap
from openace.model.topology import Destination, Head, Topology, Unit


class FingerprintSubject(AdaptiveFlowMixin):
    def __init__(self):
        self.topology = Topology(
            {"h0": Head("h0", "extruder"), "h1": Head("h1", "extruder1")},
            {"ace0": Unit("ace0", "ace2", "usb_serial:A"),
             "ace1": Unit("ace1", "ace2", "usb_serial:B")})
        self.default = DefaultToolMap()
        self.units = {"ace0": object(), "ace1": object()}
        self.identities = {"ace0": "device-A", "ace1": "device-B"}
        caps = {"h0": SimpleNamespace(toolhead_sensor=True, capture_mm=35, capture_step_mm=5),
                "h1": SimpleNamespace(toolhead_sensor=True, capture_mm=35, capture_step_mm=5)}
        self.printer = SimpleNamespace(capabilities=lambda: SimpleNamespace(heads=caps))
        self.config = SimpleNamespace(path_clear_mm={}, unload_modes={}, source_settings={},
                                      adaptive_config_fingerprint="geometry-v1")

    def _unit_identity(self, driver):
        unit = next(k for k, value in self.units.items() if value is driver)
        return self.identities[unit]


def assign(subject, tool, destination):
    subject.default.assign(tool, destination, subject.topology)


def test_other_head_route_and_settings_do_not_invalidate_h0():
    s = FingerprintSubject()
    d = Destination("h0", "ace0", 0)
    assign(s, 0, d)
    before = s._adaptive_fingerprint(d)
    assign(s, 1, Destination("h1", "ace1", 1))
    s.config.path_clear_mm["ace1:1"] = 999
    s.config.unload_modes["ace1:1"] = "rollback_assist"
    assert s._adaptive_fingerprint(d) == before


def test_tool_alias_does_not_invalidate_route():
    s = FingerprintSubject()
    d = Destination("h0", "ace0", 0)
    assign(s, 0, d)
    before = s._adaptive_fingerprint(d)
    assign(s, 7, d)
    assert s._adaptive_fingerprint(d) == before


def test_adding_or_moving_a_source_on_h0_invalidates_h0():
    s = FingerprintSubject()
    d = Destination("h0", "ace0", 0)
    assign(s, 0, d)
    before = s._adaptive_fingerprint(d)
    assign(s, 1, Destination("h0", "ace1", 2))
    assert s._adaptive_fingerprint(d) != before
    added = s._adaptive_fingerprint(d)
    s.default.assign(1, Destination("h0", "ace1", 3), s.topology)
    assert s._adaptive_fingerprint(d) != added


def test_h0_capture_and_source_settings_invalidate_h0():
    s = FingerprintSubject()
    d = Destination("h0", "ace0", 0)
    assign(s, 0, d)
    before = s._adaptive_fingerprint(d)
    s.config.path_clear_mm["ace0:0"] = 100
    assert s._adaptive_fingerprint(d) != before
    path = s._adaptive_fingerprint(d)
    s.printer.capabilities().heads["h0"].capture_mm = 40
    assert s._adaptive_fingerprint(d) != path


def test_replacement_of_a_unit_on_h0_invalidates_h0():
    s = FingerprintSubject()
    d = Destination("h0", "ace0", 0)
    assign(s, 0, d)
    before = s._adaptive_fingerprint(d)
    s.identities["ace0"] = "replacement-device"
    assert s._adaptive_fingerprint(d) != before


def test_declared_source_geometry_only_invalidates_its_own_head():
    s = FingerprintSubject()
    d = Destination('h0', 'ace0', 0)
    assign(s, 0, d)
    assign(s, 1, Destination('h1', 'ace1', 0))
    original = s._adaptive_fingerprint(d)
    s.config.source_settings['ace1:0'] = {'feeder_hold_mm': 100, 'feeder_to_inlet_mm': 1100}
    assert s._adaptive_fingerprint(d) == original
    s.config.source_settings['ace0:0'] = {'feeder_hold_mm': 100, 'feeder_to_inlet_mm': 1050}
    changed = s._adaptive_fingerprint(d)
    assert changed != original
    assign(s, 7, d)
    assert s._adaptive_fingerprint(d) == changed
    s.config.source_settings.clear()
    assert s._adaptive_fingerprint(d) == original
