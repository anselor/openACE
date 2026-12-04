"""REL-04 F1: one snapshot per driver state. printer.openace, openace_ui and openace_editor are
byte-identical with and without the snapshot and view caches after every step of a load and a swap, and
in every status contract fixture; the shared views are never changed by a reader."""
import contextlib
import copy
import json
from dataclasses import replace

import pytest

from openace.binding.unit_identity import IdentityOverlayUnit, identity_from_tag
from tests.architecture.test_status_contract import CASES
from tests.klipper.klipper_helpers import booted
from tests.klipper.test_full_extra import Rig, rig  # noqa: F401  (fixture)
from tests.klipper.test_tip_independence import swap


def _uncached_overlay(self):
    """`IdentityOverlayUnit.snapshot` as it was before REL-04."""
    snap = self.driver._build_snapshot() if hasattr(self.driver, "_build_snapshot") else self.driver.snapshot()
    identities = self.identities() if callable(self.identities) else self.identities
    slots = []
    for slot in snap.slots:
        configured = identities.get("%s:%d" % (self.unit_id, slot.index))
        identity = configured if configured is not None else identity_from_tag(slot.tag)
        slots.append(replace(slot, identity=identity, has_identity=identity is not None))
    return replace(snap, slots=tuple(slots))


def _reference_identity_view(obj):
    identities = dict(obj.store.identities)
    for unit_id, runtime in obj.units.items():
        unit = getattr(runtime, "view", None)
        if unit is None:
            continue
        try:
            for slot in unit.snapshot().slots:
                if slot.identity is not None:
                    identities.setdefault("%s:%d" % (unit_id, slot.index), slot.identity)
        except Exception:
            continue
    return identities


def _reference_presence(obj):
    presence = {}
    for unit_id, rt in obj.units.items():
        unit = getattr(rt, "view", None)
        if unit is None:
            continue
        try:
            snap = unit.snapshot()
        except Exception:
            continue
        for slot in snap.slots:
            presence["%s:%d" % (unit_id, slot.index)] = slot.present if snap.connected else None
    return presence


@contextlib.contextmanager
def no_caches(obj):
    """Every REL-04 F1 cache bypassed: the driver builds afresh, the overlay replaces afresh, and the
    host's views are rebuilt on every call."""
    saved = []
    for runtime in obj.units.values():
        driver = getattr(runtime, "driver", None)
        if driver is not None and hasattr(driver, "_build_snapshot"):
            saved.append((driver, "snapshot", driver.__dict__.get("snapshot")))
            driver.snapshot = driver._build_snapshot
    original_overlay = IdentityOverlayUnit.snapshot
    IdentityOverlayUnit.snapshot = _uncached_overlay
    obj.identity_view = lambda: _reference_identity_view(obj)
    obj._publication_presence = lambda: _reference_presence(obj)
    try:
        yield
    finally:
        IdentityOverlayUnit.snapshot = original_overlay
        del obj.identity_view, obj._publication_presence
        for driver, name, value in saved:
            if value is None:
                driver.__dict__.pop(name, None)
            else:
                setattr(driver, name, value)


def published(obj):
    status = obj._get_status_now()
    ui = obj._ui_content()
    editor = obj._editor_content()
    return json.dumps(status, sort_keys=True, default=str), json.dumps(ui, sort_keys=True, default=str), \
        json.dumps(editor, sort_keys=True, default=str)


def assert_equivalent(obj):
    cached = published(obj)
    cached_again = published(obj)
    with no_caches(obj):
        fresh = published(obj)
    assert cached == cached_again
    for name, a, b in zip(("printer.openace", "openace_ui", "openace_editor"), cached, fresh):
        assert a == b, name


def test_load_and_swap_publish_the_same_bytes_with_and_without_the_caches(rig):
    r = booted(rig, extra='[openace_path ace0:0]\npath_clear_mm: 75\n')
    assert_equivalent(r.obj)
    steps = []
    progress = r.obj.progress
    for name in ("phase", "step", "detail", "attempt", "phase_done"):
        def hooked(*args, _original=getattr(progress, name), _name=name):
            _original(*args)
            steps.append(_name)
            assert_equivalent(r.obj)
        setattr(progress, name, hooked)
    swap(r, before_second=lambda: assert_equivalent(r.obj))              # a load, then a swap
    assert r.obj.coordinator.loaded.get("h0").destination.slot == 1
    assert_equivalent(r.obj)
    assert len(steps) > 4                                                # it really ran step by step


@pytest.mark.parametrize("name", sorted(CASES))
def test_status_contract_fixtures_publish_the_same_bytes_with_and_without_the_caches(name, tmp_path):
    r = Rig(tmp_path)
    try:
        CASES[name](r)
        assert_equivalent(r.obj)
    finally:
        r.close()


def test_the_shared_views_are_never_changed_by_a_reader(rig):
    r = rig()
    r.device.insert(1, material="PETG")
    r.setup_map()
    views = (r.obj.identity_view(), r.obj._publication_presence())
    before = copy.deepcopy(views)
    r.obj._status_cache = None
    r.obj.get_status(0.0)
    r.obj.ui_status.invalidate()
    r.obj.ui_status.get_status()
    r.obj.editor_status.get_status()
    r.obj._dryer_content()
    assert r.obj.identity_view() is views[0] and r.obj._publication_presence() is views[1]
    assert views == before
    r.run("OPENACE_SELECT TOOL=0")                                       # a selection
    assert views == before                                               # the old views were not changed
