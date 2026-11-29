"""The printer's own tangle pause gets an openACE attention (live 2026-11-27: ZRU-M006 paused a print
and the screen had nothing from openACE to show)."""
from tests.klipper.test_full_extra import rig  # noqa: F401


def test_a_printer_tangle_pause_is_shown_and_kept_until_the_print_resumes(rig):
    r = rig()
    r.setup_map()
    r.run('OPENACE_SELECT TOOL=0')
    host, stats = r.obj, r.printer.lookup_object('print_stats')
    tension = {'h0': 'under tension'}
    host.coordinator.printer.feed_path_problem = lambda head: tension.get(head, '')
    assert host._ui_content()['attention'] is None            # not paused: nothing to say
    stats.note_start()
    assert host._ui_content()['attention'] is None            # printing: the vendor has not paused
    stats.note_pause()
    attention = host._ui_content()['attention']
    assert attention['code'] == 'tangle' and attention['head'] == 'h0' and attention['resume'] is True
    assert attention['source'] == 'ace0:0' and attention['tool'] == 0
    assert 'Head 1' in attention['message'] and 'h0' not in attention['message']
    assert 'press Resume' in attention['message']
    tension.clear()                                            # the owner frees the filament
    assert host._ui_content()['attention']['code'] == 'tangle'
    stats.note_start()                                         # RESUME
    assert host._ui_content()['attention'] is None


def test_a_pause_with_a_free_feed_path_says_nothing(rig):
    r = rig()
    r.setup_map()
    r.run('OPENACE_SELECT TOOL=0')
    stats = r.printer.lookup_object('print_stats')
    r.obj.coordinator.printer.feed_path_problem = lambda head: ''
    stats.note_start()
    stats.note_pause()
    assert r.obj._ui_content()['attention'] is None


def test_resolved_console_errors_are_published_for_the_screen_to_drop(rig):
    """Owner, 2026-11-28: the screen's top bar still read "selecting T2 failed at unload" ten minutes
    after that swap had succeeded. openACE says which of its own errors are history."""
    r = rig()
    r.setup_map()
    host = r.obj
    text = "openace: selecting T2 failed at unload: ACE reverse failed"
    host._note_output("!! " + text)
    host._note_output("// openace: an info line")
    host._note_output("!! Move out of range")                 # not ours: never touched
    assert host._ui_content()["retired_warnings"] == []
    host.retire_warnings()
    assert host._ui_content()["retired_warnings"] == [text]
    host._note_output("!! " + text)                           # raised again: live again
    assert host._ui_content()["retired_warnings"] == []
    for n in range(12):
        host._note_output("!! openace: problem %d" % n)
    host.retire_warnings()
    kept = host._ui_content()["retired_warnings"]
    assert len(kept) == 8 and kept[-1] == "openace: problem 11"
    r.run('OPENACE_SELECT TOOL=0')                            # an idle load that works settles earlier errors
    assert host._warnings_open == []
