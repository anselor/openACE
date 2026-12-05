"""Unit letters and slot labels (owner, 2026-11-28: "ace A, ace B. Then slots can be A1, A2, B1, B2")."""
from openace.model.labels import (apply_label_params, assign_unit_letters, letter_for_index,
                                  next_free_letter, parse_slot_label, relabel_units, resolve_unit,
                                  slot_label, source_label, unit_title)

L = {"ace0": "A", "ace1": "B"}


def test_letters_run_a_to_z_and_never_run_out():
    assert [letter_for_index(i) for i in (0, 1, 25, 26, 27)] == ["A", "B", "Z", "AA", "AB"]
    assert next_free_letter([]) == "A" and next_free_letter(["A", "C"]) == "B"


def test_a_unit_keeps_its_letter_and_a_new_one_takes_the_lowest_free():
    letters = assign_unit_letters({}, ["ace0"])
    assert letters == {"ace0": "A"}
    letters = assign_unit_letters(letters, ["ace0", "ace1"])
    assert letters == {"ace0": "A", "ace1": "B"}
    letters = assign_unit_letters(letters, ["ace1"])                 # A removed: B stays B
    assert letters == {"ace1": "B"}
    letters = assign_unit_letters(letters, ["ace1", "ace7"])         # the next unit takes A
    assert letters == {"ace1": "B", "ace7": "A"}


def test_units_without_letters_get_them_in_sorted_id_order():
    assert assign_unit_letters(None, ["ace1", "ace0"]) == {"ace0": "A", "ace1": "B"}
    # A malformed or duplicated stored letter is treated as absent, never shown.
    assert assign_unit_letters({"ace0": "a", "ace1": 3}, ["ace0", "ace1"]) == {"ace0": "A", "ace1": "B"}
    assert assign_unit_letters({"ace0": "B", "ace1": "B"}, ["ace0", "ace1"]) == {"ace0": "B", "ace1": "A"}


def test_titles_and_slot_labels():
    assert unit_title(L, "ace0") == "ACE A"
    assert unit_title(L, "ace0", "Garage") == "ACE A - Garage"
    assert unit_title(L, "ace0", "ace0") == "ACE A" and unit_title(L, "ace0", "  ") == "ACE A"   # not a description
    assert slot_label(L, "ace0", 1) == "A2" and slot_label(L, "ace1", 0) == "B1"
    assert slot_label({}, "ace9", 1) == "ace9 slot 2"                 # an unregistered unit has no letter
    assert source_label(L, "ace0:1") == "A2"
    assert source_label(L, "external:h0") is None and source_label(L, None) is None
    assert source_label(L, "ace9:0") is None


def test_messages_are_reworded_with_the_labels():
    r = lambda text: relabel_units(text, L)
    assert r("slot ace0:1 is empty") == "A2 is empty"
    assert r("ace1:0 met resistance") == "B1 met resistance"
    assert r("load of h1<-ace0:1 failed") == "load of h1<-A2 failed"
    assert r("no free tool is left for ace0 slot 2") == "no free tool is left for A2"
    assert r("unit ace0 is not connected") == "ACE A is not connected"
    assert r("ACE unit ace1 is not connected") == "ACE B is not connected"
    assert r("ace0 dryer stopped") == "ACE A dryer stopped"
    assert r("unit ace0's identity changed") == "ACE A's identity changed"
    assert r(None) == "" and r("nothing to see") == "nothing to see"
    assert relabel_units("unit ace0 is down", {}) == "unit ace0 is down"


def test_command_arguments_config_sections_and_reference_ids_are_left_alone():
    r = lambda text: relabel_units(text, L)
    same = ("run OPENACE_RECOVER HEAD=h1 UNIT=ace0 SLOT=1 CONFIRM=1", "update [openace_unit ace0]",
            "ACE B registered (ace1)", "port /dev/serial/by-id/ace0 is gone")
    for text in same:
        assert r(text) == text
    assert r(r("slot ace0:1 of unit ace1")) == r("slot ace0:1 of unit ace1") == "A2 of ACE B"   # idempotent


def test_a_unit_can_be_typed_as_its_letter():
    assert resolve_unit("A", L) == "ace0" and resolve_unit("b", L) == "ace1"
    assert resolve_unit("ace1", L) == "ace1"                          # the existing form, unchanged
    assert resolve_unit("C", L) == "C" and resolve_unit(None, L) is None   # the command says it is unknown
    assert parse_slot_label("A2", L) == ("ace0", 1) and parse_slot_label("b1", L) == ("ace1", 0)
    assert parse_slot_label("1", L) is None and parse_slot_label("A0", L) is None
    assert parse_slot_label("C1", L) is None


def test_label_forms_become_the_internal_parameters():
    params = {"UNIT": "b", "SLOT": "2", "HEAD": "h0"}
    assert apply_label_params(params, L) is None
    assert params == {"UNIT": "ace1", "SLOT": "2", "HEAD": "h0"}
    params = {"SLOT": "A2", "HEAD": "h0"}
    assert apply_label_params(params, L) is None
    assert params == {"UNIT": "ace0", "SLOT": "1", "HEAD": "h0"}
    params = {"UNIT": "A", "SLOT": "a2"}
    assert apply_label_params(params, L) is None and params == {"UNIT": "ace0", "SLOT": "1"}
    untouched = {"UNIT": "ace0", "SLOT": "1", "MM": "20"}
    assert apply_label_params(untouched, L) is None and untouched == {"UNIT": "ace0", "SLOT": "1", "MM": "20"}
    problem = apply_label_params({"UNIT": "ace1", "SLOT": "A2"}, L)
    assert "SLOT=A2" in problem and "ACE A" in problem and "UNIT=ace1" in problem
    probe = {"PROBE_SLOT": "B1"}
    assert apply_label_params(probe, L) is None and probe == {"PROBE_UNIT": "ace1", "PROBE_SLOT": "0"}


def test_slot_words_name_a_slot_as_log_lines_and_alerts_do():
    """TIP-02 §6 step 1: "ACE A slot 2"; an unlettered unit keeps its id, still 1-based."""
    from openace.model.labels import slot_words
    assert slot_words({"ace0": "A"}, "ace0", 1) == "ACE A slot 2"
    assert slot_words({}, "ace1", 0) == "ace1 slot 1"
