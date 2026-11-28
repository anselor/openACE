"""Messages a person reads use the numbers they use (owner, 2026-11-27)."""
from openace.binding.ui_status import user_text

U, H = ["ace0"], ["h0", "h1", "h2", "h3"]


def t(text):
    return user_text(text, U, H)


def test_internal_ids_are_reworded_one_based():
    assert t("slot ace0:1 is empty (the unit reports no filament)") == "ace0 slot 2 is empty (the unit reports no filament)"
    assert t("unit ace0 has an unresolved stop on slots [1]; run OPENACE_RECOVER") == \
        "unit ace0 has an unresolved stop on slot 2; run OPENACE_RECOVER"
    assert t("stop on slots [0, 3]") == "stop on slots 1, 4"
    assert t("load of h1<-ace0:1 failed") == "load of Head 2 from ace0 slot 2 failed"
    assert t("head h1 did not reach 220") == "Head 2 did not reach 220"
    assert t("h3: sensor clear") == "Head 4: sensor clear"


def test_command_arguments_and_plain_words_are_left_alone():
    assert t("run OPENACE_RECOVER HEAD=h1 UNIT=ace0 SLOT=1 CONFIRM=1") == "run OPENACE_RECOVER HEAD=h1 UNIT=ace0 SLOT=1 CONFIRM=1"
    assert t("Slot 2 (ELEGOO PLA Teal) ran out.") == "Slot 2 (ELEGOO PLA Teal) ran out."
    assert t("") == "" and t(None) == ""
