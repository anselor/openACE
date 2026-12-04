"""REL-04 F1: the host's identity and presence views are derived once per set of unit snapshots."""
import copy
from types import SimpleNamespace

from openace.binding.unit_views import UnitViews
from openace.interfaces.types import SlotSnapshot, SpoolTag, UnitSnapshot
from openace.model.loaded import FilamentIdentity


class View:
    def __init__(self, unit_id, present=(True, False), connected=True, tag=None):
        self.unit_id, self.present, self.connected, self.tag = unit_id, list(present), connected, tag
        self.snap, self.calls, self.raises = None, 0, False

    def snapshot(self):
        self.calls += 1
        if self.raises:
            raise RuntimeError("unit gone")
        if self.snap is None:
            ident = FilamentIdentity("PLA", "#112233", 0, 0, source="rfid") if self.tag else None
            self.snap = UnitSnapshot(self.unit_id, 1, 1, self.connected, tuple(
                SlotSnapshot(i, p, ident is not None, "idle", ident) for i, p in enumerate(self.present)), None)
        return self.snap

    def change(self, **kw):
        for k, v in kw.items():
            setattr(self, k, v)
        self.snap = None


def reference(units, identities):
    """The pre-REL-04 builders."""
    ids = dict(identities)
    presence = {}
    for uid, rt in units.items():
        try:
            snap = rt.view.snapshot()
        except Exception:
            continue
        for slot in snap.slots:
            presence["%s:%d" % (uid, slot.index)] = slot.present if snap.connected else None
            if slot.identity is not None:
                ids.setdefault("%s:%d" % (uid, slot.index), slot.identity)
    return ids, presence


def test_views_are_reused_until_a_snapshot_or_an_identity_changes_and_always_equal_a_fresh_build():
    a, b = View("ace0", tag=True), View("ace1", present=(None, True))
    units = {"ace0": SimpleNamespace(view=a), "ace1": SimpleNamespace(view=b), "none": SimpleNamespace()}
    identities = {"h1": FilamentIdentity("ABS", "#000000", 250, 100)}
    views = UnitViews()

    def check():
        got = (views.identity_view(units, identities), views.presence(units))
        assert got == reference(units, identities)
        return got
    ident, pres = check()
    assert views.identity_view(units, identities) is ident and views.presence(units) is pres
    b.change(connected=False)                                           # a new snapshot of one unit
    ident2, pres2 = check()
    assert pres2 is not pres and pres2["ace1:1"] is None
    identities = dict(identities, **{"ace0:1": FilamentIdentity("PETG", "#00FF00", 230, 70)})
    ident3, pres3 = check()
    assert ident3 is not ident2 and pres3 is pres2                      # presence does not read identities
    identities["ace0:0"] = FilamentIdentity("TPU", "#FFFFFF", 220, 50)  # an in-place write is seen too
    ident4, _ = check()
    assert ident4 is not ident3 and ident4["ace0:0"].material == "TPU"
    a.raises = True                                                     # a unit whose snapshot raises
    check()
    del units["ace1"]                                                   # a unit removed
    check()


def test_no_caller_changes_a_shared_view():
    """The host's callers only read: after a full round the cached dicts equal deep copies taken before."""
    a = View("ace0", tag=True)
    units = {"ace0": SimpleNamespace(view=a)}
    views = UnitViews()
    ident, pres = views.identity_view(units, {}), views.presence(units)
    before = copy.deepcopy((ident, pres))
    assert views.identity_view(units, {}) is ident
    assert (ident, pres) == before
