"""REL-03 (compute audit, 2026-12-02): printer.openace status is cheaper to build and lane_data is only
republished when a row can have changed -- without changing a byte of either."""
import json

from openace.interfaces.types import Event, EventKind
from openace.model.unit_settings import DEFAULT_FEEDER_HOLD_MM
from tests.binding.test_publisher import MemTransport
from tests.klipper.test_openace_load import CFG, boot
from tests.klipper.test_zero_unit_runtime import manual_printer  # noqa: F401  (fixture)
from tests.klipper.tool_helpers import define_tools, heads_of


# ----------------------------------------------------------------------------- status sections

def reference_unit_settings(obj):
    """The status builder as it was before REL-03 (one origins lookup per setting per unit)."""
    return {cfg.id: {"effective": {key: value for key, value in vars(cfg).items() if key != "id"},
                     "origins": {key: obj.store.setting_origins("registration", cfg.id).get(key, "default")
                                 for key in vars(cfg) if key != "id"}}
            for cfg in obj._unit_cfgs}


def reference_source_settings(obj):
    result = {}
    for uid, unit in obj.store.topology.units.items():
        for slot in range(unit.slots):
            key = "%s:%d" % (uid, slot)
            effective = obj.store.effective_source_settings(key)
            effective.setdefault("feeder_hold_mm", DEFAULT_FEEDER_HOLD_MM)
            origins = obj.store.setting_origins("source", key)
            origins.setdefault("feeder_hold_mm", "default")
            result[key] = {"effective": effective, "origins": origins,
                           "geometry": "declared" if "feeder_to_inlet_mm" in effective else "unestablished"}
    return result


def uncached_status(obj):
    """printer.openace exactly as a build with no settings cache and the pre-REL-03 builders makes it."""
    saved = obj.__dict__.pop("_settings_status_cache", None)
    original = obj._settings_status_sections
    obj._settings_status_sections = lambda: (reference_unit_settings(obj), reference_source_settings(obj))
    try:
        return obj._get_status_now()
    finally:
        obj._settings_status_sections = original
        if saved is not None:
            obj._settings_status_cache = saved


def assert_identical(obj):
    """The cached build (warm, then read again) is byte-identical to an uncached build of the same state."""
    obj._get_status_now()                                   # warm (or refresh) the cache first
    cached = json.dumps(obj._get_status_now())
    assert cached == json.dumps(uncached_status(obj))
    return json.loads(cached)


def test_status_is_byte_identical_to_an_uncached_build_across_every_settings_change(manual_printer):
    r = manual_printer()
    obj = r.obj
    assert_identical(obj)                                                   # zero units
    r.run('OPENACE_UNIT_ADD UNIT=ace0 GENERATION=ace2 USB_SERIAL=ABSENT_A FEED_SPEED=45')
    st = assert_identical(obj)                                              # unit add
    assert st["unit_settings"]["ace0"]["origins"]["feed_speed"] == "persisted"
    assert sorted(st["source_settings"]) == ["ace0:%d" % i for i in range(4)]
    r.run('OPENACE_UNIT_SET UNIT=ace0 RETRACT_SPEED=35 ASSIST_MODE=disabled')
    st = assert_identical(obj)                                              # unit config change
    assert st["unit_settings"]["ace0"]["effective"]["retract_speed"] == 35
    r.run('OPENACE_SOURCE_SET UNIT=ace0 SLOT=2 PATH_CLEAR_MM=800 FEEDER_HOLD_MM=40 FEEDER_TO_INLET_MM=1050')
    st = assert_identical(obj)                                              # slot setting edit
    assert st["source_settings"]["ace0:2"]["effective"]["feeder_to_inlet_mm"] == 1050
    assert st["source_settings"]["ace0:2"]["geometry"] == "declared"
    r.run('OPENACE_SOURCE_RESET UNIT=ace0 SLOT=2 FIELDS=PATH_CLEAR_MM')
    st = assert_identical(obj)                                              # slot setting reset
    assert "path_clear_mm" not in st["source_settings"]["ace0:2"]["effective"]
    r.run('OPENACE_UNIT_ADD UNIT=ace1 GENERATION=ace2 USB_SERIAL=ABSENT_B SLOTS=2')
    st = assert_identical(obj)                                              # a second unit, other slot count
    assert sorted(st["source_settings"]) == ["ace0:%d" % i for i in range(4)] + ["ace1:0", "ace1:1"]
    r.run('OPENACE_UNIT_SET UNIT=ace1 SLOTS=4')
    st = assert_identical(obj)                                              # slot count change
    assert "ace1:3" in st["source_settings"]
    r.run('OPENACE_UNIT_REMOVE UNIT=ace0')
    st = assert_identical(obj)                                              # unit remove
    assert sorted(st["unit_settings"]) == ["ace1"] and "ace0:0" not in st["source_settings"]
    r.run('OPENACE_RESET_STATE FORCE=1')
    st = assert_identical(obj)                                              # store replaced
    assert st["unit_settings"] == {} and st["source_settings"] == {}


def test_config_declared_units_report_config_origins_identically(manual_printer):
    """Settings that come from printer.cfg, not the store, keep their origin through the cache."""
    r = manual_printer(unit_section="generation: ace2\nusb_serial: CFG_SERIAL\nfeed_speed: 61\n")
    st = assert_identical(r.obj)
    assert st["unit_settings"]["ace0"]["origins"]["feed_speed"] == "config"
    assert st["unit_settings"]["ace0"]["origins"]["usb_serial"] == "config"
    r.run('OPENACE_SOURCE_SET UNIT=ace0 SLOT=0 FEEDER_TO_INLET_MM=1200')
    st = assert_identical(r.obj)
    assert st["source_settings"]["ace0:0"]["origins"]["feeder_to_inlet_mm"] == "persisted"


def test_settings_sections_are_reused_until_an_input_changes(manual_printer):
    r = manual_printer()
    r.run('OPENACE_UNIT_ADD UNIT=ace0 USB_SERIAL=ABSENT_A')
    first = r.obj._settings_status_sections()
    assert r.obj._settings_status_sections() is first                     # nothing changed: reused
    r.run('OPENACE_SOURCE_SET UNIT=ace0 SLOT=1 PATH_CLEAR_MM=700')
    second = r.obj._settings_status_sections()
    assert second is not first and second[1]["ace0:1"]["effective"]["path_clear_mm"] == 700
    r.obj._refresh_effective_settings()                                    # a reparse alone rebuilds too
    assert r.obj._settings_status_sections() is not second


def test_status_boundary_drop_and_log_paths_are_unchanged(tmp_path, caplog):
    """The lazy path text is exactly the eager one: list indexes, nested keys, a bad key, a top level."""
    printer, obj = boot(tmp_path)

    class Opaque:
        pass

    value = {"a": [1, {"b": Opaque()}, (2, Opaque())], 3: {None: Opaque(), (1, 2): "k"}, "ok": "x"}
    caplog.set_level("ERROR")
    out = obj._json_safe(value)
    assert out == {"a": [1, {}, [2]], 3: {}, "ok": "x"}
    assert sorted(obj._dropped_status_paths) == sorted([
        "openace.a[1].b (Opaque)", "openace.a[2][1] (Opaque)", "openace.3.None (Opaque)",
        "openace.3.<tuple key>"])
    logged = [rec.getMessage() for rec in caplog.records if "dropped a non-JSON value" in rec.getMessage()]
    assert len(logged) == 4
    obj._json_safe(value)                                                   # logged once per path
    assert len([rec for rec in caplog.records if "dropped a non-JSON value" in rec.getMessage()]) == 4
    assert obj._json_safe(Opaque(), "root") is not None                     # a dropped top level is the marker
    assert "root (Opaque)" in obj._dropped_status_paths


def test_status_boundary_still_drops_scalar_subclasses_it_cannot_copy_and_keeps_those_it_can(tmp_path):
    import enum
    printer, obj = boot(tmp_path)

    class Word(str, enum.Enum):
        A = "a"

    class Flag(int):
        pass

    out = obj._json_safe({"w": Word.A, "f": Flag(3), "l": [Word.A, Flag(4)], "set": {1}})
    assert out["w"] is Word.A and out["f"] == 3 and out["l"][0] is Word.A
    assert "set" not in out and "openace.set (set)" in obj._dropped_status_paths
    json.dumps(out)


# ----------------------------------------------------------------------------- lane_data triggers

class CountingTransport(MemTransport):
    def __init__(self):
        super().__init__()
        self.gets = 0

    def get_namespace(self, ns):
        self.gets += 1
        return super().get_namespace(ns)


class FakeDriver:
    unit_id = "ace0"

    def subscribe(self, callback):
        self.callback = callback

    def fire(self, kind, **data):
        self.callback(Event(kind, "ace0", 1, 1, None, data))


def watched(tmp_path):
    t = CountingTransport()
    printer, obj = boot(tmp_path, CFG, transport=t)
    define_tools(printer.lookup_object("gcode"), heads_of(obj), {"h0": [("ace0", 0), ("ace0", 1)]})
    printer.get_reactor().advance(0.1)
    assert obj.get_status(0.0)["inventory_publication"] == "current"
    driver = FakeDriver()
    obj.units["ace0"].driver = driver
    obj._watch_unit_for_publication(driver)
    return printer, obj, t, driver


def test_motion_and_other_non_row_events_never_reach_moonraker(tmp_path):
    printer, obj, t, driver = watched(tmp_path)
    before = t.gets
    for kind in (EventKind.MOTION_DONE, EventKind.MOTION_STOPPED, EventKind.ASSIST_READY,
                 EventKind.ACTION_DONE, EventKind.SENSOR_CHANGED, EventKind.HEAD_SELECTED,
                 EventKind.HEATER_READY):
        driver.fire(kind, slot=0)
        printer.get_reactor().advance(0.1)
    assert t.gets == before


def test_presence_and_connection_events_publish_and_reach_moonraker_when_rows_changed(tmp_path):
    from openace.model.loaded import FilamentIdentity
    printer, obj, t, driver = watched(tmp_path)
    calls = []
    original = obj._publish
    obj._publish = lambda **kw: (calls.append(1), original(**kw))[1]
    kinds = (EventKind.SLOT_INSERTED, EventKind.SLOT_REMOVED, EventKind.SLOT_PRESENCE_CHANGED,
             EventKind.CONNECTION_LOST, EventKind.CONNECTION_RESTORED)
    for n, kind in enumerate(kinds):
        # What a driver can report with these: a slot's identity (an RFID tag) appearing or changing.
        obj.store.identities["ace0:1"] = FilamentIdentity("PETG", "#00FF%02X" % n, 230, 70, "Green", None,
                                                          None, "user")
        gets = t.gets
        driver.fire(kind, slot=1)
        printer.get_reactor().advance(0.1)
        assert len(calls) == n + 1, kind
        assert t.gets == gets + 1, kind
        assert t.ns["lane_data"]["openace_tool_1"]["color"] == "#00FF%02X" % n
        assert obj.inventory_publication == "current"
    gets = t.gets
    driver.fire(EventKind.SLOT_PRESENCE_CHANGED, slot=1)                    # rows unchanged this time
    printer.get_reactor().advance(0.1)
    assert len(calls) == len(kinds) + 1 and t.gets == gets


def test_unchanged_rows_are_not_requested_again_while_current(tmp_path):
    printer, obj, t, driver = watched(tmp_path)
    gets, requested = t.gets, obj._requested_revision
    obj._publish(verify=False)
    printer.get_reactor().advance(0.1)
    assert t.gets == gets and obj._requested_revision == requested


def test_a_failed_publish_is_always_retried_even_with_unchanged_rows(tmp_path):
    printer, obj, t, driver = watched(tmp_path)
    from openace.model.loaded import FilamentIdentity
    obj.store.identities["ace0:0"] = FilamentIdentity("PETG", "#00FF00", 230, 70, "Green", None, None, "user")
    t.fail_times = 100                                                      # Moonraker is down
    obj._publish()
    printer.get_reactor().advance(60)                                       # every retry fails
    assert obj.inventory_publication == "stale"
    t.fail_times = 0                                                        # Moonraker is back
    gets = t.gets
    driver.fire(EventKind.SLOT_PRESENCE_CHANGED, slot=0)                    # rows equal the last request
    printer.get_reactor().advance(0.1)
    assert t.gets == gets + 1
    assert obj.inventory_publication == "current"
    assert t.ns["lane_data"]["openace_tool_0"]["material"] == "PETG"


def test_a_request_still_in_flight_is_not_mistaken_for_confirmed_rows(tmp_path):
    """Rows A confirmed, rows B requested and not answered, rows A again: A must be requested, or
    Moonraker would be left holding B."""
    from openace.binding.publisher import PublishResult
    printer, obj, t, driver = watched(tmp_path)
    pub = obj.publication
    obj._publish_seq += 1                                                   # B is in flight
    obj._requested_revision = seq = obj._publish_seq
    pub._requested_rows = (seq, {"openace_tool_0": {"lane": "B"}})
    obj._publish(verify=False)                                              # A again
    assert obj._requested_revision == seq + 1
    printer.get_reactor().advance(0.1)
    assert obj.inventory_publication == "current"
    obj._apply_publish_result(PublishResult(seq, True, generation=obj.publisher.generation))
    assert pub._confirmed_rows[1] == seq + 1                                # the late B result changes nothing


def test_a_new_publisher_republishes_unchanged_rows(tmp_path):
    """A (re)started publisher has a new generation: the rows it inherited are not proof for it."""
    printer, obj, t, driver = watched(tmp_path)
    gets = t.gets
    obj._stop_publication("test")
    obj._start_publication()
    obj._publish()
    printer.get_reactor().advance(0.1)
    assert t.gets == gets + 1 and obj.inventory_publication == "current"


def test_a_reconnect_or_a_command_checks_moonraker_even_with_unchanged_rows(tmp_path):
    """Rows changed in Moonraker behind openACE's back (a stale row after a boot, another client) are
    invisible to the confirmed-rows record, so a reconnect and any command still send and repair them."""
    printer, obj, t, driver = watched(tmp_path)
    # Replace the row, never edit it: the in-memory transport holds the very dicts openACE sent.
    t.ns["lane_data"]["openace_tool_0"] = dict(t.ns["lane_data"]["openace_tool_0"], material="stale")
    driver.fire(EventKind.SLOT_PRESENCE_CHANGED, slot=0)                    # automatic: not re-sent
    printer.get_reactor().advance(0.1)
    assert t.ns["lane_data"]["openace_tool_0"]["material"] == "stale"
    driver.fire(EventKind.CONNECTION_RESTORED)
    printer.get_reactor().advance(0.1)
    assert t.ns["lane_data"]["openace_tool_0"]["material"] != "stale"
    t.ns["lane_data"]["openace_tool_1"] = dict(t.ns["lane_data"]["openace_tool_1"], material="stale")
    obj._publish()                                                          # what every command does
    printer.get_reactor().advance(0.1)
    assert t.ns["lane_data"]["openace_tool_1"]["material"] != "stale"


def test_stale_lane_data_heals_by_itself_when_idle_and_the_retry_stops_once_current(tmp_path):
    """REL-03 review: with nothing else happening (idle; with no unit connected there are no unit events
    at all), a change made while Moonraker was down must still reach lane_data once it is back."""
    from openace.model.loaded import FilamentIdentity
    printer, obj, t, driver = watched(tmp_path)
    reactor = printer.get_reactor()
    obj.store.identities["ace0:0"] = FilamentIdentity("PETG", "#00FF00", 230, 70, "Green", None, None, "user")
    t.fail_times = 10 ** 6                                                  # Moonraker is down
    obj._publish()
    reactor.advance(15)                                                     # the quick retries are spent
    assert obj.inventory_publication == "stale"
    gets = t.gets
    reactor.advance(1000)                                                   # still down: slow, bounded retries
    tries = t.gets - gets
    assert 3 <= tries <= 8, tries                                           # 30, 60, 120, 240, 300 ... not a spin
    t.fail_times = 0                                                        # Moonraker is back; no event, no edit
    reactor.advance(301)
    assert obj.inventory_publication == "current"
    assert t.ns["lane_data"]["openace_tool_0"]["material"] == "PETG"
    gets = t.gets
    reactor.advance(3000)                                                   # current: the retry has stopped
    assert t.gets == gets


def test_stopping_publication_cancels_the_stale_retry(tmp_path):
    printer, obj, t, driver = watched(tmp_path)
    reactor = printer.get_reactor()
    t.fail_times = 10 ** 6
    obj._publish(verify=True)
    reactor.advance(15)
    assert obj.inventory_publication == "stale"
    obj._stop_publication("test")
    gets = t.gets
    reactor.advance(1000)
    assert t.gets == gets


def test_a_status_build_with_no_units_never_validates_source_overrides(manual_printer):
    """Before REL-03 a status with no slots merged no source settings, so an override the store cannot
    validate (here: inlet distance below the default feeder hold) could not raise there. It still cannot."""
    r = manual_printer()
    r.obj.store.source_overrides = {"ace9:0": {"feeder_to_inlet_mm": 50}}
    st = r.obj.get_status(0.0)
    assert st["source_settings"] == {} and st["unit_settings"] == {}
    json.dumps(st)
