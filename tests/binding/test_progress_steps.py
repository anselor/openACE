"""UX-11: a running operation says what it is doing now, and never leaves earlier text behind."""
import json

from openace.binding.progress_status import STEPS, Progress, step_words


def running():
    p = Progress()
    p.begin("select", head="h3", source="ace1:0", tool=6)
    p.plan(["position", "heat", "unload", "feed", "capture", "purge"])
    p.phase("position")
    return p


def test_a_step_sets_its_key_and_sentence_while_running():
    p = running()
    p.step("homing", "Homing")
    op = p.content()["operation"]
    assert op["step"] == "homing" and op["message"] == "Homing"
    json.dumps(p.content())


def test_a_new_phase_clears_the_previous_step_text():
    p = running()
    p.step("homing", "Homing")
    p.phase("heat")
    op = p.content()["operation"]
    assert op["message"] == "" and "step" not in op


def test_finish_drops_the_step_and_keeps_the_result_message():
    p = running()
    p.step("feed", "Feeding B1 to Head 4")
    p.finish("complete")
    op = p.content()["operation"]
    assert "step" not in op and op["message"] == ""
    q = running()
    q.step("feed", "Feeding B1 to Head 4")
    q.finish("paused", "Slot B1 is not feeding.")
    assert q.content()["operation"]["message"] == "Slot B1 is not feeding." and "step" not in q.content()["operation"]


def test_an_unknown_step_or_a_finished_row_is_ignored():
    p = running()
    p.step("dance", "Dancing")
    assert "step" not in p.content()["operation"]
    p.finish("complete")
    p.step("feed", "Feeding")
    assert "step" not in p.content()["operation"]


def test_step_words_use_internal_ids_for_the_binding_to_relabel():
    assert step_words("homing", "h3", "ace1:0") == "Homing"
    assert step_words("pick_up", "h3", "ace1:0") == "Picking up h3"
    assert step_words("heat", "h3", "ace1:0") == "Heating h3"
    assert step_words("tip_shape", "h3", "ace1:0") == "Shaping the tip"
    assert step_words("pull_back", "h3", "ace1:0") == "Pulling ace1:0 back to ace1"
    assert step_words("feed", "h3", "ace1:0") == "Feeding ace1:0 to h3"
    assert step_words("capture", "h3", "ace1:0") == "Loading ace1:0 into h3"
    assert step_words("purge", "h3", "ace1:0") == "Purging"
    assert step_words("unload", "h3", "ace0:1") == "Unloading ace0:1 from h3"


def test_step_words_without_a_slot_or_head_still_read_plainly():
    assert step_words("feed", "h3", "external:h3") == "Feeding h3"
    assert step_words("pull_back", "h3", None) == "Pulling the filament back"
    assert step_words("unload", "h3", None) == "Unloading h3"
    assert step_words("heat", None, None) == "Heating the head"
    assert step_words("nonsense", "h3", None) == ""
    assert all(step_words(k, "h0", "ace0:0") for k in STEPS)


def test_the_screen_is_told_running_messages_are_step_text():
    from openace.binding.ui_status import FEATURES
    assert "step_message" in FEATURES


def test_a_hub_check_names_the_slot_it_probes_or_else_the_head():
    assert step_words("hub_check", "h3", "ace1:1") == "Checking ace1:1"
    assert step_words("hub_check", "h3", None) == "Checking the slots of h3"


def test_push_step_names_the_slot_and_head_and_is_not_purging():
    """PURGE-02 §E: the push to the nozzle has its own step; "Purging" is never shown for it."""
    assert "push" in STEPS
    assert step_words("push", "h1", "ace0:1") == "Pushing ace0:1 to the nozzle of h1"
    assert step_words("push", "h1", None) == "Pushing the filament to the nozzle of h1"
    p = running()
    p.phase("purge")
    p.step("push", "Pushing B1 to the nozzle of Head 4")
    assert p.content()["operation"]["step"] == "push"


def test_the_purge_phase_starts_on_the_push_step():
    from openace.binding.progress_status import PHASE_STEPS
    assert PHASE_STEPS["purge"] == "push"
