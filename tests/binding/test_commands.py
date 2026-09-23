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


def test_wire_map_default_and_revision():
    s, e, saver = editor()
    assert e.wire("h0", "ace0", [0, 1]).ok
    assert e.map_default("head_major").ok
    assert s.default_map.get(0) == Destination("h0", "ace0", 0) and s.default_map.get(2) == Destination("h1")
    assert s.config_revision == 2 and [r for _, r in saver.saved] == [1, 2]


def test_rejected_edit_leaves_store_untouched():
    s, e, saver = editor()
    e.wire("h0", "ace0", [0])
    before = (dict(s.topology.wiring), s.config_revision, len(saver.saved))
    r = e.wire("h0", "ace0", [7])
    assert not r.ok and "out of range" in r.message
    assert (dict(s.topology.wiring), s.config_revision, len(saver.saved)) == before


def test_persist_failure_applies_nothing_and_says_so():
    s, e, saver = editor()
    assert e.wire("h0", "ace0", [0]).ok
    before = (dict(s.topology.wiring), s.config_revision)
    saver.fail = "No space left on device"
    r = e.map_default()
    assert not r.ok and "persist failed" in r.message and "No space left" in r.message
    # The message must not promise the file survived: save_variables rewrites it in place.
    assert "the state file's contents are unknown" in r.message
    assert "will not retry on its own" in r.message
    assert (dict(s.topology.wiring), s.config_revision) == before
    assert s.default_map.assigned() == {}
    saver.fail = None
    assert e.map_default().ok and s.config_revision == 2          # the retry succeeds at the same revision


def test_persisted_literal_is_the_candidate_not_the_live_state():
    s, e, saver = editor()
    e.wire("h0", "ace0", [0])
    doc = ast.literal_eval(saver.saved[-1][0])
    assert doc["wiring"] == [["ace0", 0, "h0"]]


def test_read_only_mode_refuses_every_edit():
    s, e, saver = editor(read_only=NO_PERSISTENCE)
    for result in (e.wire("h0", "ace0", [0]), e.map_default(), e.rename_unit("ace0", "x"),
                   e.unmap_tool(0), e.unwire("h0")):
        assert not result.ok and "save_variables" in result.message
    assert s.config_revision == 0 and saver.saved == []


def test_a_corrupt_document_also_makes_the_store_read_only():
    s, e, saver = editor(read_only=CORRUPT_STATE)
    r = e.wire("h0", "ace0", [0])
    assert not r.ok
    assert "left the stored value alone" in r.message and "OPENACE_RESET_STATE FORCE=1" in r.message
    assert s.config_revision == 0 and saver.saved == []


def test_unwire_blocked_while_loaded_or_busy_or_job():
    s, e, _ = editor(busy=["h0"])
    e.wire("h0", "ace0", [0]); e.map_default()
    r = e.unwire("h0")
    assert not r.ok and "h0" in r.message
    s2, e2, _ = editor()
    e2.wire("h0", "ace0", [0]); e2.map_default()
    s2.loaded.set("h0", HeadLoad.loaded(Destination("h0", "ace0", 0), FilamentIdentity("PLA"), Evidence.BOTH))
    assert not e2.unwire("h0").ok
    s3, e3, _ = editor(job=True)
    e3.wire("h0", "ace0", [0])
    assert not e3.unwire("h0").ok


def test_map_tool_requires_wired_destination_and_allows_sharing():
    s, e, _ = editor()
    e.wire("h0", "ace0", [1])
    assert not e.map_tool(0, "h0", "ace0", 0).ok
    assert e.map_tool(0, "h0", "ace0", 1).ok and e.map_tool(5, "h0", "ace0", 1).ok
    assert s.default_map.tools_using(Destination("h0", "ace0", 1)) == [0, 5]
    assert e.unmap_tool(5).ok and s.default_map.get(5) is None


def test_set_filament_normalizes_color_and_respects_rfid():
    s, e, _ = editor()
    e.wire("h0", "ace0", [0])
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
    e.wire("h0", "ace0", [0])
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
    e.wire("h0", "ace0", [0])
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
