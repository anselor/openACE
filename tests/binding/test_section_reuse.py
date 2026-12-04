"""REL-04 F2a: unchanged top-level sections are handed back as the objects already served."""
import copy

from openace.binding.section_reuse import reuse_equal_sections
from openace.binding.ui_status import UiPublication


def test_equal_sections_are_the_previous_objects_and_changed_ones_are_new():
    a = {"job": {"hold": None}, "units": {"ace0": [1, 2]}, "busy": False, "n": 1}
    b = {"job": {"hold": {"state": "held"}}, "units": {"ace0": [1, 2]}, "busy": False, "n": 2, "new": []}
    out, reused = reuse_equal_sections(b, a)
    assert out is not a and out is not b
    assert out["units"] is a["units"] and out["busy"] is a["busy"]
    assert out["job"] is b["job"] and out["n"] == 2 and out["new"] is b["new"]
    assert reused == 1                                              # `busy` was the same object already
    assert reuse_equal_sections(b, None) == (b, 0)


def test_a_value_of_another_type_is_never_reused():
    out, reused = reuse_equal_sections({"x": True, "y": 1.0}, {"x": 1, "y": 1})
    assert out["x"] is True and isinstance(out["y"], float) and reused == 0


def test_the_ui_publication_reuses_sections_after_the_source_returned_and_never_changes_a_served_one():
    contents = [{"job": {"hold": None}, "units": {"ace0": {"slots": [1]}}, "features": ["a"]}]
    ui = UiPublication(lambda: copy.deepcopy(contents[-1]), lambda: 0.0)
    ui.reuse_sections = True
    ui.MIN_INTERVAL_S = 0.0
    first = ui.get_status()
    served_job = copy.deepcopy(first["job"])
    contents.append({"job": {"hold": {"state": "held"}}, "units": {"ace0": {"slots": [1]}}, "features": ["a"]})
    second = ui.get_status()
    assert second is not first and second["revision"] == first["revision"] + 1
    assert second["units"] is first["units"] and second["features"] is first["features"]
    assert second["job"] is not first["job"] and second["job"]["hold"] == {"state": "held"}
    assert first["job"] == served_job                               # A's served job was not changed
    assert ui.get_status() is second                                # unchanged content: same object


def test_equality_is_pythons_as_in_klippers_per_field_webhooks_diff():
    """Nested 1, 1.0 and True compare equal, exactly as Klipper's diff compares a field: such a
    section keeps the object already served (and its representation)."""
    previous = {"devices": {"travel_mm": 1, "ok": 1}}
    out, reused = reuse_equal_sections({"devices": {"travel_mm": 1.0, "ok": True}}, previous)
    assert out["devices"] is previous["devices"] and reused == 1
    assert (1 != 1.0) is False and (1 != True) is False               # what Klipper's diff tests
