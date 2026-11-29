import ast
import pytest
from openace.binding.commands import CORRUPT_STATE, NO_PERSISTENCE, Editor, EditError
from openace.model.loaded import Evidence, FilamentIdentity, HeadLoad
from openace.model.topology import Destination
from tests.binding.test_state_store import make_store


class Saver:
    """Stands in for the SAVE_VARIABLE call: records literals, can be made to fail."""
    def __init__(self):
        self.saved = []
        self.fail = None

    def __call__(self, literal, revision):
        if self.fail:
            raise RuntimeError(self.fail)
        self.saved.append((literal, revision))


def editor(busy=(), job=False, read_only=None):
    s = make_store()
    saver = Saver()
    return s, Editor(s, busy_heads=lambda: list(busy), job_active=lambda: job, persist=saver,
                     read_only_reason=read_only), saver


def test_map_tool_declares_the_route_and_bumps_the_revision():
    """2026-09-24: a tool IS the route. There is no wiring step before it: mapping a tool is what
    declares which head a slot reaches, and the routes are derived from the tools."""
    s, e, saver = editor()
    assert e.map_tool(0, "h0", "ace0", 0).ok
    assert e.map_tool(1, "h0", "ace0", 1).ok
    assert e.map_tool(2, "h1", None, None).ok                          # h1, loaded by hand
    assert s.default_map.get(0) == Destination("h0", "ace0", 0) and s.default_map.get(2) == Destination("h1")
    assert dict(s.topology.wiring) == {("ace0", 0): "h0", ("ace0", 1): "h0"}
    assert s.config_revision == 3 and [r for _, r in saver.saved] == [1, 2, 3]


def test_rejected_edit_leaves_store_untouched():
    s, e, saver = editor()
    e.map_tool(0, "h0", "ace0", 0)
    before = (dict(s.topology.wiring), s.config_revision, len(saver.saved))
    r = e.map_tool(1, "h0", "ace0", 7)
    assert not r.ok and "out of range" in r.message
    assert (dict(s.topology.wiring), s.config_revision, len(saver.saved)) == before


def test_persist_failure_applies_nothing_and_says_so():
    s, e, saver = editor()
    assert e.map_tool(0, "h0", "ace0", 0).ok
    before = (dict(s.topology.wiring), s.config_revision, s.default_map.assigned())
    saver.fail = "No space left on device"
    r = e.map_tool(1, "h0", "ace0", 1)
    assert not r.ok and "persist failed" in r.message and "No space left" in r.message
    # The message must not promise the file survived: save_variables rewrites it in place.
    assert "the state file's contents are unknown" in r.message
    assert "will not retry on its own" in r.message
    assert (dict(s.topology.wiring), s.config_revision, s.default_map.assigned()) == before
    saver.fail = None
    assert e.map_tool(1, "h0", "ace0", 1).ok and s.config_revision == 2   # the retry succeeds


def test_persisted_literal_is_the_candidate_not_the_live_state():
    """The derived routing is still WRITTEN, so an older build that reads this document sees a
    consistent wiring next to its tool map (rollback policy D1). It is never read back as authority."""
    s, e, saver = editor()
    e.map_tool(0, "h0", "ace0", 0)
    doc = ast.literal_eval(saver.saved[-1][0])
    assert doc["wiring"] == [["ace0", 0, "h0"]]


def test_read_only_mode_refuses_every_edit():
    s, e, saver = editor(read_only=NO_PERSISTENCE)
    for result in (e.map_tool(0, "h0", "ace0", 0), e.rename_unit("ace0", "x"), e.unmap_tool(0)):
        assert not result.ok and "save_variables" in result.message
    assert s.config_revision == 0 and saver.saved == []


def test_a_corrupt_document_also_makes_the_store_read_only():
    s, e, saver = editor(read_only=CORRUPT_STATE)
    r = e.map_tool(0, "h0", "ace0", 0)
    assert not r.ok
    assert "left the stored value alone" in r.message and "OPENACE_RESET_STATE FORCE=1" in r.message
    assert s.config_revision == 0 and saver.saved == []


def test_removing_a_route_is_blocked_while_loaded_or_busy_or_in_a_job():
    """With no UNWIRE, removing a route means unmapping the last tool that uses it. The guard that
    protected wiring now protects routes: a head that is busy, a head loaded from the route, or a
    running job all refuse the edit rather than stranding filament."""
    busy = []
    s, e, _ = editor(busy=busy)
    assert e.map_tool(0, "h0", "ace0", 0).ok
    busy.append("h0")
    r = e.unmap_tool(0)
    assert not r.ok and "h0" in r.message

    s2, e2, _ = editor()
    assert e2.map_tool(0, "h0", "ace0", 0).ok
    s2.loaded.set("h0", HeadLoad.loaded(Destination("h0", "ace0", 0), FilamentIdentity("PLA"), Evidence.BOTH))
    assert not e2.unmap_tool(0).ok, "the route a head is loaded from was removed"

    job = [False]
    s3 = make_store()
    e3 = Editor(s3, busy_heads=lambda: [], job_active=lambda: job[0], persist=Saver())
    assert e3.map_tool(0, "h0", "ace0", 0).ok
    job[0] = True
    assert not e3.unmap_tool(0).ok, "a route changed during a job"


def test_map_tool_declares_the_route_and_allows_sharing_but_not_forking():
    """Several tools may share one source (a slicer that emits more tools than the printer has
    filaments); several slots may merge into one head (the hub). One slot may NOT reach two heads."""
    s, e, _ = editor()
    assert e.map_tool(0, "h0", "ace0", 1).ok                 # no prior wiring needed
    assert e.map_tool(5, "h0", "ace0", 1).ok                 # an alias of the same source
    assert s.default_map.tools_using(Destination("h0", "ace0", 1)) == [0, 5]
    r = e.map_tool(6, "h1", "ace0", 1)
    assert not r.ok and "cannot feed both" in r.message     # the slot would fork
    assert e.unmap_tool(5).ok and s.default_map.get(5) is None
    assert s.topology.head_for_slot("ace0", 1) == "h0", "removing an alias removed a route still in use"


def test_set_filament_normalizes_color_and_respects_rfid():
    s, e, _ = editor()
    assert e.set_filament("h0", "ace0", 0, "PLA", "ff6600", 210, 60, "", None, override=False, rfid_present=False).ok
    assert s.identities["ace0:0"].color == "#FF6600" and s.identities["ace0:0"].source == "user"
    r = e.set_filament("h0", "ace0", 0, "PETG", "#00FF00AA", 240, 80, "", 3, override=False, rfid_present=True)
    assert not r.ok and "RFID" in r.message
    assert e.set_filament("h0", "ace0", 0, "PETG", "#00FF00AA", 240, 80, "", 3, override=True, rfid_present=True).ok
    assert s.identities["ace0:0"].color == "#00FF00" and s.identities["ace0:0"].spool_id == 3
    assert not e.set_filament("h1", None, None, "ABS", "purple", 250, 100, "", None, False, False).ok
    assert e.set_filament("h1", None, None, "ABS", "#101010", 250, 100, "", None, False, False).ok
    assert s.identities["h1"].material == "ABS"


def test_map_tool_rejects_an_inconsistent_unit_slot_combination():
    """UNIT+SLOT must be given together, and SLOT must be a non-negative int: a destination is exactly one
    of (HEAD alone = direct) or (HEAD + UNIT + SLOT). Before this validation, omitting SLOT with UNIT
    present reached `Destination.__str__`'s `%d` and raised a bare TypeError instead of an EditError."""
    s, e, saver = editor()
    before = (s.default_map.assigned(), list(saver.saved))
    with pytest.raises(EditError, match="UNIT=ace0 given without SLOT"):
        e.map_tool(0, "h0", "ace0", None)                       # UNIT without SLOT
    with pytest.raises(EditError, match="SLOT=0 given without UNIT"):
        e.map_tool(0, "h0", None, 0)                            # SLOT without UNIT
    with pytest.raises(EditError, match="non-negative integer"):
        e.map_tool(0, "h0", "ace0", "abc")                      # non-integer SLOT
    with pytest.raises(EditError, match="non-negative integer"):
        e.map_tool(0, "h0", "ace0", -1)                         # negative SLOT
    # nothing committed by any rejected call
    assert (s.default_map.assigned(), list(saver.saved)) == before


def test_set_filament_rejects_an_inconsistent_unit_slot_combination():
    s, e, saver = editor()
    before = (dict(s.identities), list(saver.saved))
    with pytest.raises(EditError, match="UNIT=ace0 given without SLOT"):
        e.set_filament("h0", "ace0", None, "PLA", "ff6600", 210, 60, "", None, False, False)
    with pytest.raises(EditError, match="SLOT=0 given without UNIT"):
        e.set_filament("h0", None, 0, "PLA", "ff6600", 210, 60, "", None, False, False)
    with pytest.raises(EditError, match="non-negative integer"):
        e.set_filament("h0", "ace0", "abc", "PLA", "ff6600", 210, 60, "", None, False, False)
    assert (dict(s.identities), list(saver.saved)) == before


def test_rename_unit_is_persisted():
    s, e, saver = editor()
    assert e.rename_unit("ace0", "Left ACE").ok and s.unit_names["ace0"] == "Left ACE"
    assert ast.literal_eval(saver.saved[-1][0])["units"] == [{"id": "ace0", "name": "Left ACE"}]
    assert not e.rename_unit("ace9", "x").ok


def test_a_named_head_beside_an_unrouted_slot_must_exist():
    """Naming a head alongside a slot no tool uses creates no route, but a typo must not quietly pass."""
    s, e, _ = editor()
    assert e.set_filament(None, "ace0", 2, "PLA", "ff0000", 210, 60, "", None, False, False).ok
    r = e.set_filament("typo", "ace0", 2, "PLA", "ff0000", 210, 60, "", None, False, False)
    assert not r.ok and "typo" in r.message


def test_assign_slots_picks_the_tool_numbers_itself():
    """Owner, 2026-11-27: "It would be better for openACE to manage Tn assignments"; the screen shows
    slots and heads only and never a tool number."""
    s, e, saver = editor()
    assert e.map_tool(0, "h1", None, None).ok                          # a hand-fed head holds T0
    rev = s.config_revision
    out = e.assign_slots(rev, [{"unit": "ace0", "slot": 0, "head": "h0"},
                               {"unit": "ace0", "slot": 1, "head": "h0"}])
    assert out.ok, out.message
    assert s.default_map.get(1) == Destination("h0", "ace0", 0)        # lowest free numbers, in order
    assert s.default_map.get(2) == Destination("h0", "ace0", 1)
    assert "T" not in out.message and "A1 -> h0" in out.message         # no tool number in what is said
    assert s.config_revision == rev + 1                                # one edit


def test_assign_slots_moves_a_slot_keeping_its_tool_and_unassigns_with_no_head():
    s, e, saver = editor()
    assert e.map_tool(5, "h0", "ace0", 0).ok and e.map_tool(6, "h0", "ace0", 1).ok
    assert e.assign_slots(s.config_revision, [{"unit": "ace0", "slot": 0, "head": "h1"}]).ok
    assert s.default_map.get(5) == Destination("h1", "ace0", 0)        # same tool, new head
    assert s.default_map.get(6) == Destination("h0", "ace0", 1)
    assert e.assign_slots(s.config_revision, [{"unit": "ace0", "slot": 1, "head": None}]).ok
    assert s.default_map.get(6) is None and ("ace0", 1) not in dict(s.topology.wiring)


def test_assign_slots_is_all_or_nothing_and_fenced():
    s, e, saver = editor()
    rev = s.config_revision
    bad = e.assign_slots(rev, [{"unit": "ace0", "slot": 0, "head": "h0"},
                               {"unit": "ace0", "slot": 1, "head": "no-such-head"}])
    assert not bad.ok and s.default_map.assigned() == {} and s.config_revision == rev
    assert not e.assign_slots(rev + 7, [{"unit": "ace0", "slot": 0, "head": "h0"}]).ok
    assert not e.assign_slots(rev, [{"unit": "ace0", "slot": 0, "head": "h0"},
                                    {"unit": "ace0", "slot": 0, "head": "h1"}]).ok


def test_a_stale_revision_refusal_is_coded_and_changes_nothing():
    """WM+ (2026-11-28): a Save refused only because the revision moved must be recognisable without
    reading the sentence, and must have written nothing, so the same edit can be sent again."""
    s, e, saver = editor()
    rev = s.config_revision
    before = s.default_map.as_dict() if hasattr(s.default_map, "as_dict") else repr(s.default_map)
    stale = e.assign_slots(rev - 1, [{"unit": "ace0", "slot": 0, "head": "h0"}])
    assert not stale.ok and stale.code == "stale_revision"
    assert s.config_revision == rev
    assert (s.default_map.as_dict() if hasattr(s.default_map, "as_dict") else repr(s.default_map)) == before
    assert e.map_tools(rev - 1, [{"tool": 3, "head": "h0", "unit": "ace0", "slot": 0}]).code == "stale_revision"
    other = e.assign_slots(rev, [])
    assert not other.ok and other.code == ""          # every other refusal is uncoded here
    assert e.assign_slots(rev, [{"unit": "ace0", "slot": 0, "head": "h0"}]).ok
