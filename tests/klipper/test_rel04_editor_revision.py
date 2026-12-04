"""REL-04 F2b: openace_editor follows everything it shows, is rebuilt only when an input moves, and its
revision moves exactly once per real content change -- never for a rebuild that changed nothing (two
WM+ screens refuse a write when it moves)."""
import json
import time

from openace.transport.session import ConnectionEvent
from tests.klipper.test_full_extra import rig  # noqa: F401  (fixture)
from tests.klipper.test_zero_unit_runtime import manual_printer  # noqa: F401  (fixture)


class Editor:
    def __init__(self, obj):
        self.obj = obj
        self.served = obj.editor_status.get_status()
        self.bumps = 0

    def step(self):
        """Read openace_editor; check it against a fresh build; return whether the revision moved."""
        served = self.obj.editor_status.get_status()
        fresh = self.obj._editor_content()
        assert json.dumps(served, sort_keys=True) == json.dumps(fresh, sort_keys=True)
        moved = served["revision"] != self.served["revision"]
        body = lambda d: {k: v for k, v in d.items() if k != "revision"}   # noqa: E731
        assert moved == (body(served) != body(self.served))                 # exactly when content changed
        if moved:
            assert served["revision"] == self.served["revision"] + 1
            self.bumps += 1
        else:
            assert served is self.served
        assert self.obj._ui_content()["editor_revision"] == served["revision"]
        self.served = served
        return moved


def builds(obj):
    return obj.cost_report.counters.read("status_builds.openace_editor")


def test_connection_lost_and_restored_with_identical_data_moves_the_revision_twice(rig):
    r = rig()
    r.setup_map()
    e = Editor(r.obj)
    driver = r.obj.units["ace0"].driver
    driver.on_connection(ConnectionEvent("ace0", driver.session.session, False, "unplugged"))
    assert e.step() and e.served["units"]["ace0"]["connected"] is False
    driver.on_connection(ConnectionEvent("ace0", driver.session.session, True, "connected"))
    assert e.step() and e.served["units"]["ace0"]["connected"] is True
    seq = driver._seq
    r.wait(lambda: driver._seq > seq + 1, timeout=8.0)                      # fresh samples, same data
    assert not e.step()
    r.obj.candidates_revision += 1                                         # a key change, same content
    assert not e.step()
    assert e.bumps == 2


def test_a_replacement_detected_and_accepted_moves_the_revision(rig):
    r = rig()
    e = Editor(r.obj)
    runtime = r.obj.units["ace0"]
    runtime.replaced_reason = "unit ace0: firmware UID changed"
    assert e.step() and e.served["units"]["ace0"]["replacement"] is True
    runtime.accept_replacement()
    assert e.step() and e.served["units"]["ace0"]["replacement"] is False
    assert not e.step()


def test_an_observed_device_changed_in_place_is_seen(rig):
    r = rig()
    e = Editor(r.obj)
    before = builds(r.obj)
    r.obj.store.remember_unit_identity("ace0", {"device": "ace2:9:9:9"})   # changes the store's dict in place
    assert e.step() and e.served["units"]["ace0"]["device"] == "ace2:9:9:9"
    assert builds(r.obj) > before


def test_a_registration_edit_and_a_no_op_edit(manual_printer):
    r = manual_printer()
    r.run('OPENACE_UNIT_ADD UNIT=ace0 GENERATION=ace2 USB_SERIAL=ABSENT_A')
    e = Editor(r.obj)
    r.run('OPENACE_UNIT_SET UNIT=ace0 USB_SERIAL=ABSENT_B')
    assert e.step() and e.served["units"]["ace0"]["usb_serial"] == "ABSENT_B"
    r.run('OPENACE_UNIT_SET UNIT=ace0 FEED_SPEED=45')                     # not shown by the editor
    e.step()
    r.run('OPENACE_RENAME_UNIT UNIT=ace0 NAME=left')
    assert e.step()
    config_revision = r.obj.store.config_revision
    r.run('OPENACE_RENAME_UNIT UNIT=ace0 NAME=left')                       # a no-op edit
    moved = e.step()                                                       # content checked by step()
    assert moved == (r.obj.store.config_revision != config_revision)      # only its config_revision could


def test_candidates_appearing_disappearing_and_a_rescan_with_the_same_rows(manual_printer, monkeypatch):
    from openace.transport.discovery import PortCandidate
    r = manual_printer()
    found = []
    monkeypatch.setattr(r.obj.runtime, "discover", lambda *args: list(found))
    e = Editor(r.obj)
    found.append(PortCandidate("/dev/ttyACM7", "1a86", "55d3", "ace2", serial_number="NEW"))
    r.run("OPENACE_UNIT_SCAN")
    assert e.step() and e.served["candidates"][0]["usb_serial"] == "NEW"
    r.run("OPENACE_UNIT_SCAN")                                             # a re-scan, same rows
    assert not e.step()
    del found[:]
    r.run("OPENACE_UNIT_SCAN")
    assert e.step() and e.served["candidates"] == []
    assert e.bumps == 2


def test_two_hundred_idle_reads_with_the_unit_sampling_build_the_content_at_most_once(rig):
    r = rig()
    r.setup_map()
    obj = r.obj
    obj.editor_status.get_status()
    driver = obj.units["ace0"].driver
    seq, signatures, before = driver._seq, obj.cost_report.counters.read("editor_signatures"), builds(obj)
    revision = obj.editor_status.get_status()["revision"]
    for _ in range(200):
        obj.editor_status.get_status()
        r.printer.get_reactor().advance(0.05)                             # status samples keep arriving
        time.sleep(0.005)
    assert driver._seq > seq                                               # new snapshots arrived
    assert obj.cost_report.counters.read("editor_signatures") - signatures >= 200
    assert builds(obj) - before <= 1
    assert obj.editor_status.get_status()["revision"] == revision


def test_a_bad_identity_leaves_openace_ui_updating_and_logs_once(rig, caplog):
    import logging
    from openace.model.loaded import FilamentIdentity
    r = rig()
    r.setup_map()
    obj = r.obj
    revision = obj.ui_status.get_status()["editor_revision"]
    caplog.set_level(logging.ERROR)
    obj.store.identities = dict(obj.store.identities, **{
        "ace0:2": FilamentIdentity("PLA", "#FFFFFF", "not a number", 60)})  # the editor cannot int() it
    for n in range(3):
        obj._hold_status = lambda n=n: {"state": "held", "tool": n}           # something the screen shows
        obj.ui_status.invalidate()
        ui = obj.ui_status.get_status()
        assert ui["job"]["hold"] == {"state": "held", "tool": n}             # still updating
        assert ui["editor_revision"] == revision                             # the previous revision
    logged = [rec for rec in caplog.records if "editor content could not be built" in rec.getMessage()]
    assert len(logged) == 1


def test_a_failing_ui_build_is_logged_at_most_once_a_minute():
    import logging
    from openace.binding.ui_status import UiPublication
    now = [0.0]
    ui = UiPublication(lambda: 1 / 0, lambda: now[0])
    ui.MIN_INTERVAL_S = 0.0
    records = []
    handler = logging.Handler()
    handler.emit = records.append
    logging.getLogger().addHandler(handler)
    try:
        for t in (0.0, 1.0, 30.0, 61.0, 62.0):
            now[0] = t
            assert ui.get_status() == {"schema": 1, "revision": 0}
    finally:
        logging.getLogger().removeHandler(handler)
    assert len([r for r in records if "could not be rebuilt" in r.getMessage()]) == 2


def test_an_idle_editor_read_takes_one_snapshot_per_unit_and_derives_registrations_once(rig):
    """The idle read path: the key reads each unit's snapshot once (identities, presence and
    `connected` all come from that one pass) and does not re-derive the registrations."""
    r = rig()
    r.setup_map()
    obj = r.obj
    obj.editor_status.get_status()
    view = obj.units["ace0"].view
    calls, derived = [], []
    real_snapshot = type(view).snapshot
    view.snapshot = lambda: (calls.append(1), real_snapshot(view))[1]
    real_regs = obj.store.effective_registrations
    obj.store.effective_registrations = lambda: (derived.append(1), real_regs())[1]
    try:
        for _ in range(10):
            obj.editor_status.get_status()
    finally:
        del view.snapshot
        del obj.store.effective_registrations
    assert len(calls) == 10 and derived == []
