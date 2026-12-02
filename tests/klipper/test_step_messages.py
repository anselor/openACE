"""UX-11 (owner, 2026-11-29): the screen said "Preparing filament" while the printer homed during a
Load, and while "Retract filament" ran during an Unload. Every step says what it is doing, in labels."""
import re

from tests.klipper.klipper_helpers import booted
from tests.klipper.test_full_extra import rig  # noqa: F401
from tests.klipper.test_tip_independence import stock_homing, swap

IDS = re.compile(r"\b(ace\d|h\d)\b|T\d+\b")


def record(r):
    """Every (step, message) the running row carries, in order, without repeats."""
    seen = []
    progress = r.obj.progress
    original = progress.content

    def content():
        doc = original()
        op = doc.get("operation") or {}
        if op.get("result") is None and op:
            pair = (op.get("step"), op.get("message"), [p["key"] for p in op["phases"] if p["state"] == "active"])
            if not seen or seen[-1] != pair:
                seen.append(pair)
        return doc
    progress.content = content
    for name in ("phase", "detail", "step", "attempt"):
        method = getattr(progress, name)

        def wrapped(*args, _method=method, **kwargs):
            out = _method(*args, **kwargs)
            content()
            return out
        setattr(progress, name, wrapped)
    return seen


def test_a_swap_says_each_step_in_labels_and_homes_out_loud(rig):
    r = booted(rig, extra='[openace_path ace0:0]\npath_clear_mm: 75\n')
    homes = stock_homing(r)
    seen = record(r)
    swap(r)
    assert homes
    messages = [m for _s, m, _a in seen]
    steps = [s for s, _m, _a in seen]
    for text in ("Homing", "Moving Head 1 to the purge position", "Heating Head 1", "Shaping the tip",
                 "Pulling A1 back to ACE A", "Feeding A2 to Head 1", "Loading A2 into Head 1", "Purging"):
        assert text in messages, (text, seen)
    assert steps.index("homing") < steps.index("park")
    swap_steps = steps[steps.index("heat"):]
    assert "Unloading A1 from Head 1" in messages and "Unloading A2 from Head 1" not in messages, seen
    assert swap_steps.index("tip_shape") < swap_steps.index("pull_back") < swap_steps.index("feed")
    for step, message, _active in seen:
        assert not IDS.search(message or ""), message
        assert (step is None) == (message == ""), (step, message)


def test_an_unload_says_it_is_pulling_the_slot_back(rig):
    r = booted(rig, extra='[openace_path ace0:0]\npath_clear_mm: 75\n')
    r.run("OPENACE_SELECT TOOL=0")
    sensor = r.printer.lookup_object('filament_switch_sensor filament0')
    original = r.device._start_move

    def motion(fields):
        out = original(fields)
        if r.device.slots[0].state == 'rollback':
            sensor.set(False)
        return out
    r.device._start_move = motion
    seen = record(r)
    r.run("OPENACE_UNLOAD HEAD=h0")
    messages = [m for _s, m, _a in seen]
    for text in ("Heating Head 1", "Shaping the tip", "Pulling A1 back to ACE A"):
        assert text in messages, (text, seen)
    for step, message, _active in seen:
        assert not IDS.search(message or ""), message
        assert (step is None) == (message == ""), (step, message)
