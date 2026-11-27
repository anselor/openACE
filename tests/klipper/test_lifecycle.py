"""Print-lifecycle regression cases from the roadmap phase-2 exit checks:
start failure, EOF, cancel, restart, immediate reprint, pause/resume, nested wrappers, files too short
for timer-only start detection, and "a failed new start cannot erase an unrelated active job".
"""
import os
import pytest
from tests.klipper.fake_klippy import FakeCommandError
from tests.klipper.test_openace_load import CFG, boot
from tests.klipper.tool_helpers import define_tools, heads_of

# CFG has no [virtual_sdcard] section, so `_normalize_print_file`'s root-prefix-stripping branch (the only
# branch where normalization does real work, as opposed to comparing two identical raw strings) is never
# exercised without one. SDCARD_CFG adds a configured root so tests can select a file through it.
SDCARD_CFG = CFG.replace("[gcode_macro T0]",
                         "[virtual_sdcard]\npath: /home/t13dp/printer_data/gcodes\n\n[gcode_macro T0]", 1)


def boot_print(tmp_path, cfg=CFG, extended_parser="v0.12"):
    printer, obj = boot(tmp_path, cfg, extended_parser=extended_parser)
    # These tests isolate filename forwarding, staging and lifecycle transitions.
    # Their ACE is deliberately absent and no target action macros are installed.
    # Before zero-unit composition this readiness boundary was accidentally skipped
    # because coordinator was None. Make that unit-test isolation explicit; real
    # readiness/correction flows live in test_start_boundary, test_full_extra and
    # test_zero_unit_runtime and do not replace this method.
    obj.lifecycle._preflight_job = lambda gcmd, staged, filename: None
    gcode = printer.lookup_object("gcode")
    ps = printer.lookup_object("print_stats")
    vsd = printer.lookup_object("virtual_sdcard")
    started = []

    def sdcard_print_file(g):
        started.append(dict(g.get_command_parameters()))
        vsd.select(g.get("FILENAME"))
        ps.set_current_file(g.get("FILENAME"))
        ps.note_start()

    def m23(g):
        name = g.get_raw_command_parameters().strip()
        started.append(("M23", name))
        vsd.select(name)
        ps.set_current_file(name)

    def m24(g):
        started.append(("M24", vsd.file_path))
        ps.note_start()

    def cancel(g):
        started.append("cancel")
        ps.note_cancel()

    for name, fn in (("SDCARD_PRINT_FILE", sdcard_print_file), ("M23", m23), ("M24", m24),
                     ("CANCEL_PRINT", cancel)):
        gcode.register_command(name, None)
        gcode.register_command(name, fn)
    obj._install_lifecycle_hooks()
    # 2026-09-24: a tool IS the route; same tools the removed WIRE + MAP_DEFAULT pair made.
    define_tools(gcode, heads_of(obj), {"h0": [("ace0", 0), ("ace0", 1)]})
    return printer, obj, gcode, started, ps


def test_start_with_map_binds_override_and_strips_openace_params(tmp_path):
    printer, obj, gcode, started, ps = boot_print(tmp_path)
    gcode.run('SDCARD_PRINT_FILE FILENAME="my model.gcode" OPENACE_MAP="[[0,1],[1,1]]"')
    assert started[-1] == {"FILENAME": "my model.gcode"}
    job = obj.get_status(0.0)["job"]
    assert job["source"] == "override" and job["file"] == "my model.gcode" and job["pairs"] == [[0, 1], [1, 1]]
    assert obj.job_active is True


@pytest.mark.parametrize("parser", ["v0.12", "v0.13"])
@pytest.mark.parametrize("filename", ["my model.gcode", 'a"b.gcode', "it's here.gcode", "back\\slash.gcode"])
def test_awkward_filenames_survive_the_rebuild(tmp_path, parser, filename):
    printer, obj, gcode, started, ps = boot_print(tmp_path, extended_parser=parser)
    from openace.binding.gcode_params import serialize_extended_params
    line = serialize_extended_params("SDCARD_PRINT_FILE", {"FILENAME": filename, "OPENACE_MAP": "[[0,1]]"})
    gcode.run(line)
    assert started[-1] == {"FILENAME": filename}


def test_a_filename_the_parser_cannot_carry_is_refused_not_mangled(tmp_path):
    """Klipper >= v0.13 accepts a quoted '#' that Klipper <= v0.12 would truncate at. openACE refuses to
    rebuild such a line rather than hand the vendor handler a silently shortened filename."""
    printer, obj, gcode, started, ps = boot_print(tmp_path, extended_parser="v0.13")
    with pytest.raises(FakeCommandError, match="cannot forward"):
        gcode.run("SDCARD_PRINT_FILE FILENAME='a#b.gcode' OPENACE_MAP='[[0,1]]'")
    assert started == [] and obj.job_active is False


def test_m23_forwards_its_raw_filename_and_m24_starts_it(tmp_path):
    printer, obj, gcode, started, ps = boot_print(tmp_path)
    gcode.run('M23 dir/a"b model.gcode OPENACE_MAP="[[0,1]]"')
    assert started[-1] == ("M23", 'dir/a"b model.gcode')
    assert obj.job_active is False                       # selecting a file is not starting one
    gcode.run("M24")
    assert started[-1] == ("M24", 'dir/a"b model.gcode')
    assert obj.job_active is True and obj.get_status(0.0)["job"]["source"] == "override"


def test_m24_on_an_active_job_is_a_resume_not_a_restart(tmp_path):
    printer, obj, gcode, started, ps = boot_print(tmp_path)
    gcode.run('SDCARD_PRINT_FILE FILENAME="m.gcode" OPENACE_MAP="[[0,1]]"')
    before = obj.get_status(0.0)["job"]
    ps.note_pause()
    gcode.run("M24")
    assert obj.get_status(0.0)["job"] == before and obj.job_active is True


def test_bad_map_rejects_before_start(tmp_path):
    printer, obj, gcode, started, ps = boot_print(tmp_path)
    with pytest.raises(FakeCommandError, match="OPENACE_MAP rejected"):
        gcode.run('SDCARD_PRINT_FILE FILENAME="m.gcode" OPENACE_MAP="[[0,9]]"')
    assert started == [] and obj.job_active is False
    assert obj.get_status(0.0)["job"]["source"] == "default"


def test_a_failed_new_start_cannot_erase_an_unrelated_active_job(tmp_path):
    printer, obj, gcode, started, ps = boot_print(tmp_path)
    gcode.run('SDCARD_PRINT_FILE FILENAME="first.gcode" OPENACE_MAP="[[0,1]]"')
    for bad in ('SDCARD_PRINT_FILE FILENAME="second.gcode" OPENACE_MAP="[[0,9]]"',
                'SDCARD_PRINT_FILE FILENAME="second.gcode" OPENACE_MAP="[[1,0]]"'):
        with pytest.raises(FakeCommandError):
            gcode.run(bad)
        job = obj.get_status(0.0)["job"]
        assert job["file"] == "first.gcode" and job["pairs"] == [[0, 1]] and obj.job_active is True
    assert started[-1] == {"FILENAME": "first.gcode"}


def test_a_busy_start_is_refused_without_touching_the_active_job(tmp_path):
    printer, obj, gcode, started, ps = boot_print(tmp_path)
    gcode.run('SDCARD_PRINT_FILE FILENAME="first.gcode" OPENACE_MAP="[[0,1]]"')
    with pytest.raises(FakeCommandError, match="a job is already active"):
        gcode.run('SDCARD_PRINT_FILE FILENAME="second.gcode" OPENACE_MAP="[[1,0]]"')
    assert obj.get_status(0.0)["job"]["file"] == "first.gcode"


def test_an_ordinary_start_freezes_the_default_map_and_refuses_edits(tmp_path):
    printer, obj, gcode, started, ps = boot_print(tmp_path)
    gcode.run('SDCARD_PRINT_FILE FILENAME="plain.gcode"')
    job = obj.get_status(0.0)["job"]
    assert job["source"] == "default_frozen" and job["pairs"] == [[0, 0], [1, 1], [2, 2]]
    assert obj.job_active is True
    with pytest.raises(FakeCommandError, match="job map is active"):
        gcode.run("OPENACE_UNMAP_TOOL TOOL=0")
    assert obj._job_map.resolve(0) == obj.store.default_map.get(0)


def test_a_nested_wrapper_initializes_the_job_only_once(tmp_path):
    printer, obj, gcode, started, ps = boot_print(tmp_path)
    inner = gcode.register_command("SDCARD_PRINT_FILE", None)
    seen = []

    def vendor_start(g):
        seen.append(g.get("FILENAME"))
        return inner(gcode.create_gcode_command("SDCARD_PRINT_FILE",
                                                'SDCARD_PRINT_FILE FILENAME="%s"' % g.get("FILENAME"),
                                                {"FILENAME": g.get("FILENAME")}))

    gcode.register_command("SDCARD_PRINT_FILE", vendor_start)
    obj.adapter.VENDOR_START_COMMANDS = ["SDCARD_PRINT_FILE"]
    obj._install_lifecycle_hooks()
    gcode.run('SDCARD_PRINT_FILE FILENAME="u1.gcode" OPENACE_MAP="[[0,1]]"')
    job = obj.get_status(0.0)["job"]
    assert job["source"] == "override" and job["pairs"] == [[0, 1]]    # the inner pass did not overwrite it
    assert seen == ["u1.gcode"] and started[-1] == {"FILENAME": "u1.gcode"}


def test_a_failed_start_clears_the_job_it_staged(tmp_path):
    printer, obj, gcode, started, ps = boot_print(tmp_path)
    inner = gcode.register_command("SDCARD_PRINT_FILE", None)

    def failing(g):
        raise g.error("SD busy")

    gcode.register_command("SDCARD_PRINT_FILE", failing)
    obj._install_lifecycle_hooks()
    with pytest.raises(FakeCommandError, match="SD busy"):
        gcode.run('SDCARD_PRINT_FILE FILENAME="m.gcode" OPENACE_MAP="[[0,1]]"')
    assert obj.job_active is False and obj.get_status(0.0)["job"]["source"] == "default"


def test_terminal_states_clear_the_job_by_polling(tmp_path):
    printer, obj, gcode, started, ps = boot_print(tmp_path)
    r = printer.get_reactor()
    gcode.run('SDCARD_PRINT_FILE FILENAME="m.gcode" OPENACE_MAP="[[0,1]]"')
    r.advance(3.0)
    assert obj.job_active is True                       # still printing
    ps.note_complete()
    r.advance(3.0)
    assert obj.job_active is False and obj.get_status(0.0)["job"]["source"] == "default"


def test_a_job_shorter_than_one_poll_interval_is_still_reconciled(tmp_path):
    """The roadmap's 'files too short for timer-only start detection' case: the next wrapper entry
    reconciles, so an immediate reprint does not inherit the previous job."""
    printer, obj, gcode, started, ps = boot_print(tmp_path)
    gcode.run('SDCARD_PRINT_FILE FILENAME="tiny.gcode" OPENACE_MAP="[[0,1]]"')
    ps.note_complete()                                  # finished well within job_poll_interval
    gcode.run('SDCARD_PRINT_FILE FILENAME="again.gcode"')
    job = obj.get_status(0.0)["job"]
    assert job["source"] == "default_frozen" and job["file"] == "again.gcode"


def test_cancel_clears(tmp_path):
    printer, obj, gcode, started, ps = boot_print(tmp_path)
    gcode.run('SDCARD_PRINT_FILE FILENAME="m.gcode" OPENACE_MAP="[[0,1]]"')
    gcode.run("CANCEL_PRINT")
    assert started[-1] == "cancel" and obj.job_active is False
    assert obj.get_status(0.0)["job"]["source"] == "default"


def test_restart_keeps_configuration_and_drops_the_job(tmp_path):
    printer, obj, gcode, started, ps = boot_print(tmp_path)
    gcode.run('SDCARD_PRINT_FILE FILENAME="m.gcode" OPENACE_MAP="[[0,1]]"')
    assert obj.job_active is True
    printer2, obj2 = boot(tmp_path)                      # a new klippy session on the same variables file
    st = obj2.get_status(0.0)
    assert obj2.job_active is False and st["job"]["source"] == "default"
    assert st["default_tool_map"]["0"] == {"head": "h0", "unit": "ace0", "slot": 0}


def test_job_clear_is_refused_while_a_job_is_active(tmp_path):
    printer, obj, gcode, started, ps = boot_print(tmp_path)
    gcode.run('SDCARD_PRINT_FILE FILENAME="m.gcode" OPENACE_MAP="[[0,1]]"')
    with pytest.raises(FakeCommandError, match="a job map is active"):
        gcode.run("OPENACE_JOB_CLEAR")
    with pytest.raises(FakeCommandError, match="FORCE=1"):
        gcode.run("OPENACE_JOB_CLEAR FORCE=1")           # still printing: FORCE is not enough
    assert obj.job_active is True
    ps.state = "paused"
    with pytest.raises(FakeCommandError):
        gcode.run("OPENACE_JOB_CLEAR FORCE=1")
    ps.state = "standby"
    gcode.run("OPENACE_JOB_CLEAR FORCE=1")
    assert obj.job_active is False


def test_a_poll_tick_during_a_start_transaction_does_not_clear_the_new_job(tmp_path):
    """The same hazard through the timer: the UNDERLYING start yields to the reactor, so the poll fires
    while print_stats still holds the previous job's terminal state and the new job is already active."""
    printer, obj, gcode, started, ps = boot_print(tmp_path)
    r = printer.get_reactor()
    vsd = printer.lookup_object("virtual_sdcard")
    gcode.run('SDCARD_PRINT_FILE FILENAME="first.gcode" OPENACE_MAP="[[0,1]]"')
    ps.note_complete()
    gcode.register_command("SDCARD_PRINT_FILE", None)    # drop openACE's wrapper and the old underlying one

    def slow_underlying_start(g):
        r.advance(10.0)                                  # the reactor yield, INSIDE the transaction
        started.append(dict(g.get_command_parameters()))
        vsd.select(g.get("FILENAME"))
        ps.set_current_file(g.get("FILENAME"))
        ps.note_start()

    gcode.register_command("SDCARD_PRINT_FILE", slow_underlying_start)
    obj._install_lifecycle_hooks()                       # openACE wraps the slow handler
    gcode.run('SDCARD_PRINT_FILE FILENAME="second.gcode" OPENACE_MAP="[[1,0]]"')
    assert obj.job_active is True and obj.get_status(0.0)["job"]["file"] == "second.gcode"
    ps.note_complete()                                   # and reconciliation works again afterwards
    r.advance(3.0)
    assert obj.job_active is False


def test_m24_uses_the_current_configuration_not_the_one_staged_by_m23(tmp_path):
    """Codex's sequence: select with an override, edit the destination, then start. The old destination
    must never be used."""
    printer, obj, gcode, started, ps = boot_print(tmp_path)
    gcode.run('M23 model.gcode OPENACE_MAP="[[0,1]]"')
    assert obj._staged is not None and obj.job_active is False
    gcode.run("OPENACE_MAP_TOOL TOOL=1 HEAD=h1")         # virtual tool 1 now means the direct head
    gcode.run("M24")
    assert obj.job_active is True
    from openace.model.topology import Destination
    assert obj._job_map.resolve(0) == Destination("h1")  # the NEW destination
    assert obj.get_status(0.0)["job"]["config_revision"] == obj.store.config_revision


def test_m24_refuses_to_start_when_the_staged_map_no_longer_resolves(tmp_path):
    printer, obj, gcode, started, ps = boot_print(tmp_path)
    gcode.run('M23 model.gcode OPENACE_MAP="[[0,2]]"')
    gcode.run("OPENACE_UNMAP_TOOL TOOL=2")               # the destination the map needs is gone
    with pytest.raises(FakeCommandError, match="staged by M23 rejected"):
        gcode.run("M24")
    assert obj.job_active is False
    assert ("M24", "model.gcode") not in started         # the print never started with a stale map


def test_a_stage_for_a_different_file_is_discarded_not_reused(tmp_path):
    printer, obj, gcode, started, ps = boot_print(tmp_path)
    gcode.run('M23 first.gcode OPENACE_MAP="[[0,1]]"')
    gcode.run("M23 second.gcode")                        # a different selection, no map
    gcode.run("M24")
    job = obj.get_status(0.0)["job"]
    assert job["source"] == "default_frozen" and job["file"] == "second.gcode"


def test_m23_does_not_forward_a_rejected_map(tmp_path):
    """A bad map must leave the previous selection alone, so it is validated before the forward."""
    printer, obj, gcode, started, ps = boot_print(tmp_path)
    gcode.run("M23 good.gcode")
    with pytest.raises(FakeCommandError, match="OPENACE_MAP rejected"):
        gcode.run('M23 bad.gcode OPENACE_MAP="[[0,9]]"')
    assert printer.lookup_object("virtual_sdcard").file_path == "good.gcode"
    assert started[-1] == ("M23", "good.gcode")


def test_stopping_publication_does_not_stop_lifecycle_reconciliation(tmp_path):
    """Publication and the print lifecycle own different timers; disarming one must not silence the other."""
    printer, obj, gcode, started, ps = boot_print(tmp_path)
    gcode.run('SDCARD_PRINT_FILE FILENAME="m.gcode" OPENACE_MAP="[[0,1]]"')
    obj._stop_publication("declined")
    assert obj.publisher is None and obj.job_active is True
    ps.note_complete()
    printer.get_reactor().advance(3.0)
    assert obj.job_active is False and obj.get_status(0.0)["job"]["source"] == "default"


def test_shutdown_and_disconnect_disarm_both_timers(tmp_path):
    for event in ("klippy:shutdown", "klippy:disconnect"):
        printer, obj, gcode, started, ps = boot_print(tmp_path)
        gcode.run('SDCARD_PRINT_FILE FILENAME="m.gcode" OPENACE_MAP="[[0,1]]"')
        obj._arm_retry(1.0)
        printer.send_event(event)
        assert obj.publisher is None
        assert obj._poll_timer["wake"] == printer.get_reactor().NEVER
        assert obj._retry_timer["wake"] == printer.get_reactor().NEVER
        # Status is the operator surface for degradation: it must not keep reporting "current"/"pending"
        # after the event stopped publication (I5).
        assert obj.inventory_publication == "stopped"
        ps.note_complete()
        printer.get_reactor().advance(30.0)
        assert obj.job_active is True                    # polling really is disarmed after the event


def test_a_different_unwrapped_print_invalidates_the_established_map(tmp_path):
    """A different print started through a path openACE did not wrap (print_stats.note_start with a NEW
    filename, no poll tick in between) must not inherit the previous job's map: old.gcode's [[0,2]] routed
    T0 to h1, and a routed operation on the unrelated print that followed must fail closed, not heat h1 on
    a map nobody validated for it."""
    printer, obj, gcode, started, ps = boot_print(tmp_path)
    gcode.run('SDCARD_PRINT_FILE FILENAME="old.gcode" OPENACE_MAP="[[0,2]]"')
    assert obj.get_status(0.0)["job"]["file"] == "old.gcode"
    ps.note_complete()
    ps.set_current_file("different.gcode")
    ps.note_start()                                       # unwrapped: no wrapper, no poll tick since
    with pytest.raises(FakeCommandError, match="job mapping not established"):
        gcode.run("M104 T0 S210")
    assert obj.get_status(0.0)["job"]["state"] == "unestablished"


def test_a_different_subdirectory_is_not_collapsed_to_a_matching_basename(tmp_path):
    """Normalisation strips a virtual_sdcard directory prefix and leading slashes, but it must NOT reduce
    a filename to its basename: `a/part.gcode` and `b/part.gcode` share a basename but are different
    files, and a print of one must not be treated as a continuation of a job established for the other."""
    printer, obj, gcode, started, ps = boot_print(tmp_path)
    gcode.run('SDCARD_PRINT_FILE FILENAME="a/part.gcode" OPENACE_MAP="[[0,2]]"')
    assert obj.get_status(0.0)["job"]["file"] == "a/part.gcode"
    ps.note_complete()
    ps.set_current_file("b/part.gcode")                   # same basename, different subdirectory
    ps.note_start()                                       # unwrapped: no wrapper, no poll tick since
    with pytest.raises(FakeCommandError, match="job mapping not established"):
        gcode.run("M104 T0 S210")
    assert obj.get_status(0.0)["job"]["state"] == "unestablished"
    # sanity: the normalizer itself agrees these are different, and does not collapse to basenames
    assert obj._normalize_print_file("a/part.gcode") != obj._normalize_print_file("b/part.gcode")
    assert not obj._same_print_file("a/part.gcode", "b/part.gcode")
    assert obj._same_print_file("a/part.gcode", "a/part.gcode")


def test_a_wrapped_subdirectory_start_stays_established_across_a_poll_tick(tmp_path):
    """With a configured virtual_sdcard root, a wrapped start of a file in a subdirectory must not be
    mistaken for a different print by a later poll tick: the ordinary (matching) path has to keep working
    once a root is configured, not just the mismatch cases below."""
    printer, obj, gcode, started, ps = boot_print(tmp_path, cfg=SDCARD_CFG)
    gcode.run('SDCARD_PRINT_FILE FILENAME="sub/part.gcode" OPENACE_MAP="[[0,2]]"')
    assert obj.get_status(0.0)["job"]["file"] == "sub/part.gcode"
    printer.get_reactor().advance(3.0)                      # a poll tick fires
    st = obj.get_status(0.0)
    assert st["job"]["state"] == "established" and obj.job_active is True
    gcode.run("M104 T0 S210")                                # still routable: never fell to unestablished


def test_an_unwrapped_different_subdirectory_file_is_unestablished_with_a_configured_sdcard_root(tmp_path):
    """Same shape as the no-root test above, but with a real virtual_sdcard root configured: a/part.gcode
    and b/part.gcode must still compare distinct once the root prefix is in play, not just when both sides
    are already bare relative strings."""
    printer, obj, gcode, started, ps = boot_print(tmp_path, cfg=SDCARD_CFG)
    gcode.run('SDCARD_PRINT_FILE FILENAME="a/part.gcode" OPENACE_MAP="[[0,2]]"')
    ps.note_complete()
    ps.set_current_file("b/part.gcode")
    ps.note_start()                                          # unwrapped: no wrapper, no poll tick since
    with pytest.raises(FakeCommandError, match="job mapping not established"):
        gcode.run("M104 T0 S210")
    assert obj.get_status(0.0)["job"]["state"] == "unestablished"


def test_the_absolute_path_virtual_sdcard_reports_normalises_to_the_wrappers_relative_identity(tmp_path):
    """M23/M24 stage a job from virtual_sdcard's ABSOLUTE file_path (under the configured root); print_stats
    keeps reporting the RELATIVE name the print was started with (exactly as upstream: `set_current_file`
    is given the raw M23 remainder, never the joined path). Reconciliation must treat these as the SAME
    file -- the root-prefix-stripping branch of `_normalize_print_file`, previously untested because no
    fixture configured a virtual_sdcard root at all."""
    printer, obj, gcode, started, ps = boot_print(tmp_path, cfg=SDCARD_CFG)
    vsd = printer.lookup_object("virtual_sdcard")
    gcode.run('M23 sub/part.gcode OPENACE_MAP="[[0,2]]"')
    gcode.run("M24")
    st = obj.get_status(0.0)
    assert st["job"]["file"] == vsd.file_path and os.path.isabs(vsd.file_path)   # absolute, under the root
    assert ps.get_status(0.0)["filename"] == "sub/part.gcode"                   # print_stats stays relative
    printer.get_reactor().advance(3.0)                       # the poll compares the two representations
    st = obj.get_status(0.0)
    assert st["job"]["state"] == "established" and obj.job_active is True       # normalised equal
    gcode.run("M104 T0 S210")                                                   # still routable


def test_the_same_file_restarted_unwrapped_after_completion_is_also_unestablished(tmp_path):
    """Control: a print openACE did not start is unestablished on its own terms (regardless of the file
    comparison above) once its completion has actually been observed - the map belongs to a start openACE
    ran, not to a filename that happens to repeat."""
    printer, obj, gcode, started, ps = boot_print(tmp_path)
    gcode.run('SDCARD_PRINT_FILE FILENAME="old.gcode" OPENACE_MAP="[[0,2]]"')
    ps.note_complete()
    printer.get_reactor().advance(3.0)                    # the poll observes the completion, clears the job
    assert obj.job_active is False
    ps.set_current_file("old.gcode")
    ps.note_start()                                       # unwrapped restart of the very same file
    with pytest.raises(FakeCommandError, match="job mapping not established"):
        gcode.run("M104 T0 S210")
    assert obj.get_status(0.0)["job"]["state"] == "unestablished"


def test_job_map_default_establishes_the_map_and_unblocks_routing(tmp_path):
    printer, obj, gcode, started, ps = boot_print(tmp_path)
    ps.note_start()
    printer.get_reactor().advance(3.0)
    gcode.run("OPENACE_JOB_MAP DEFAULT=1")
    st = obj.get_status(0.0)
    assert st["job"]["state"] == "established" and st["job"]["restored_from"] == "OPENACE_JOB_MAP"
    assert st["job"]["source"] == "default_frozen"
    with pytest.raises(FakeCommandError, match="unit ace0 is unbound"):
        gcode.run("OPENACE_SELECT TOOL=0")               # routing is established; the mapped ACE source is genuinely absent
    ps.note_complete()
    printer.get_reactor().advance(3.0)
    assert obj.job_active is False


def test_job_map_with_an_explicit_map_establishes_it(tmp_path):
    printer, obj, gcode, started, ps = boot_print(tmp_path)
    ps.note_start()
    printer.get_reactor().advance(3.0)
    gcode.run('OPENACE_JOB_MAP MAP="[[0,2]]"')
    from openace.model.topology import Destination
    assert obj._job_map.resolve(0) == Destination("h1")
    assert obj.get_status(0.0)["job"]["pairs"] == [[0, 2]]


def test_an_invalid_map_leaves_the_job_unestablished(tmp_path):
    printer, obj, gcode, started, ps = boot_print(tmp_path)
    ps.note_start()
    printer.get_reactor().advance(3.0)
    with pytest.raises(FakeCommandError, match="MAP rejected"):
        gcode.run('OPENACE_JOB_MAP MAP="[[0,9]]"')
    assert obj.get_status(0.0)["job"]["state"] == "unestablished"
    with pytest.raises(FakeCommandError, match="job mapping not established"):
        gcode.run("OPENACE_SELECT TOOL=0")


def test_job_map_requires_exactly_one_of_map_or_default(tmp_path):
    printer, obj, gcode, started, ps = boot_print(tmp_path)
    ps.note_start()
    printer.get_reactor().advance(3.0)
    for bad in ("OPENACE_JOB_MAP", 'OPENACE_JOB_MAP MAP="[[0,1]]" DEFAULT=1'):
        with pytest.raises(FakeCommandError, match="exactly one of"):
            gcode.run(bad)
    assert obj.get_status(0.0)["job"]["state"] == "unestablished"


def test_job_map_never_replaces_an_established_prints_frozen_map(tmp_path):
    printer, obj, gcode, started, ps = boot_print(tmp_path)
    gcode.run('SDCARD_PRINT_FILE FILENAME="m.gcode" OPENACE_MAP="[[0,1]]"')
    for cmd in ("OPENACE_JOB_MAP DEFAULT=1", 'OPENACE_JOB_MAP MAP="[[0,2]]"'):
        with pytest.raises(FakeCommandError, match="already established"):
            gcode.run(cmd)
    assert obj.get_status(0.0)["job"]["pairs"] == [[0, 1]]


def test_job_map_is_refused_when_nothing_is_printing(tmp_path):
    """Its whole scope is an unestablished job. It is not a way to set a map before a print starts."""
    printer, obj, gcode, started, ps = boot_print(tmp_path)
    for cmd in ("OPENACE_JOB_MAP DEFAULT=1", 'OPENACE_JOB_MAP MAP="[[0,1]]"'):
        with pytest.raises(FakeCommandError, match="no active print to establish a map for"):
            gcode.run(cmd)
    assert obj.job_active is False and obj.get_status(0.0)["job"]["state"] == "none"


def test_job_map_default_takes_only_the_literal_one(tmp_path):
    printer, obj, gcode, started, ps = boot_print(tmp_path)
    ps.note_start()
    printer.get_reactor().advance(3.0)
    for bad in ("OPENACE_JOB_MAP DEFAULT=2", "OPENACE_JOB_MAP DEFAULT=0", "OPENACE_JOB_MAP DEFAULT=yes"):
        with pytest.raises(FakeCommandError, match="only the literal value 1"):
            gcode.run(bad)
    assert obj.get_status(0.0)["job"]["state"] == "unestablished"
    gcode.run("OPENACE_JOB_MAP DEFAULT=1")
    assert obj.get_status(0.0)["job"]["state"] == "established"


def test_a_fresh_start_through_the_wrappers_is_unaffected(tmp_path):
    printer, obj, gcode, started, ps = boot_print(tmp_path)
    gcode.run('SDCARD_PRINT_FILE FILENAME="m.gcode"')
    st = obj.get_status(0.0)
    assert st["job"]["state"] == "established" and st["job"]["source"] == "default_frozen"
    with pytest.raises(FakeCommandError, match="unit ace0 is unbound"):
        gcode.run("OPENACE_SELECT TOOL=0")


def test_an_unestablished_job_clears_when_the_print_ends(tmp_path):
    printer, obj, gcode, started, ps = boot_print(tmp_path)
    ps.note_start()
    printer.get_reactor().advance(3.0)
    assert obj.get_status(0.0)["job"]["state"] == "unestablished"
    ps.note_cancel()
    printer.get_reactor().advance(3.0)
    assert obj.job_active is False and obj.get_status(0.0)["job"]["state"] == "none"


# ------------------------------------------- round-4: a refused start stays refused

def test_a_refused_m24_does_not_become_an_ordinary_start_on_the_next_try(tmp_path):
    """Codex's sequence: stage a map, break it, and try twice. Dropping the stage on the first refusal
    would let the second M24 print with the DEFAULT map - silently, and with the wrong destinations."""
    printer, obj, gcode, started, ps = boot_print(tmp_path)
    gcode.run('M23 model.gcode OPENACE_MAP="[[0,1]]"')
    assert obj.get_status(0.0)["job"]["staged"] == "pending"
    gcode.run("OPENACE_UNMAP_TOOL TOOL=1")                  # the destination the stage needs is gone
    for _ in range(2):
        with pytest.raises(FakeCommandError, match="staged by M23 rejected"):
            gcode.run("M24")
        assert obj.job_active is False
        st = obj.get_status(0.0)
        assert st["job"]["staged"] == "blocked" and "virtual tool 1" in st["job"]["staged_reason"]
    assert [c for c in started if c[0] == "M24"] == []       # the print never started
    gcode.run("OPENACE_MAP_TOOL TOOL=1 HEAD=h0 UNIT=ace0 SLOT=1")   # correct it
    gcode.run("M24")
    from openace.model.topology import Destination
    assert obj.job_active is True and obj._job_map.resolve(0) == Destination("h0", "ace0", 1)
    assert obj.get_status(0.0)["job"]["source"] == "override"
    assert obj.get_status(0.0)["job"]["staged"] == "none"    # consumed by the successful start


def test_a_blocked_stage_is_cleared_by_a_new_selection(tmp_path):
    printer, obj, gcode, started, ps = boot_print(tmp_path)
    gcode.run('M23 model.gcode OPENACE_MAP="[[0,1]]"')
    gcode.run("OPENACE_UNMAP_TOOL TOOL=1")
    with pytest.raises(FakeCommandError):
        gcode.run("M24")
    gcode.run("M23 other.gcode")                             # a new selection replaces the stage
    assert obj.get_status(0.0)["job"]["staged"] == "pending"
    gcode.run("M24")
    assert obj.job_active is True and obj.get_status(0.0)["job"]["source"] == "default_frozen"


def test_a_blocked_stage_is_cleared_by_job_clear_and_by_cancel(tmp_path):
    for clear in ("OPENACE_JOB_CLEAR", "CANCEL_PRINT"):
        printer, obj, gcode, started, ps = boot_print(tmp_path)
        gcode.run('M23 model.gcode OPENACE_MAP="[[0,1]]"')
        gcode.run("OPENACE_UNMAP_TOOL TOOL=1")
        with pytest.raises(FakeCommandError):
            gcode.run("M24")
        assert obj.get_status(0.0)["job"]["staged"] == "blocked"
        gcode.run(clear)
        assert obj.get_status(0.0)["job"]["staged"] == "none"
        gcode.run("M24")                                     # now an ordinary start, deliberately
        assert obj.get_status(0.0)["job"]["source"] == "default_frozen"


def test_a_start_command_clears_a_blocked_stage(tmp_path):
    printer, obj, gcode, started, ps = boot_print(tmp_path)
    gcode.run('M23 model.gcode OPENACE_MAP="[[0,1]]"')
    gcode.run("OPENACE_UNMAP_TOOL TOOL=1")
    with pytest.raises(FakeCommandError):
        gcode.run("M24")
    gcode.run('SDCARD_PRINT_FILE FILENAME="fresh.gcode"')
    st = obj.get_status(0.0)
    assert st["job"]["staged"] == "none" and st["job"]["file"] == "fresh.gcode"


# ------------------------------------------- round-5: the poll is detection, not the safety boundary

def test_a_resume_is_caught_without_waiting_for_a_poll_tick(tmp_path):
    """The window between a resume and the next poll is exactly when a routed command must not slip
    through. Every guard reconciles synchronously, so no clock advance is needed."""
    printer, obj, gcode, started, ps = boot_print(tmp_path)
    ps.note_start()                                      # resumed this instant; no poll has run
    assert obj.job_active is False                       # nothing has observed it yet
    with pytest.raises(FakeCommandError, match="job mapping not established"):
        gcode.run("OPENACE_SELECT TOOL=0")
    assert obj.get_status(0.0)["job"]["state"] == "unestablished"


def test_an_edit_is_refused_in_the_same_window(tmp_path):
    printer, obj, gcode, started, ps = boot_print(tmp_path)
    ps.note_start()
    with pytest.raises(FakeCommandError, match="job map is active"):
        gcode.run("OPENACE_UNMAP_TOOL TOOL=0")
    assert obj.get_status(0.0)["default_tool_map"]["0"] == {"head": "h0", "unit": "ace0", "slot": 0}


def test_a_finished_print_releases_the_guards_without_waiting_either(tmp_path):
    printer, obj, gcode, started, ps = boot_print(tmp_path)
    gcode.run('SDCARD_PRINT_FILE FILENAME="m.gcode" OPENACE_MAP="[[0,1]]"')
    ps.note_complete()                                   # finished this instant
    gcode.run("OPENACE_UNMAP_TOOL TOOL=0")               # the edit guard notices immediately
    assert obj.job_active is False and obj.get_status(0.0)["default_tool_map"].get("0") is None


# ------------------------------------------- fix round 1: I1/I2 regressions

def test_job_map_preserves_slicer_expectations_and_pending_temps(tmp_path):
    """OPENACE_JOB_MAP establishes a map for a print that is ALREADY running; it must not reset the
    running print's slicer expectations or pending temperatures the way a new start does."""
    printer, obj, gcode, started, ps = boot_print(tmp_path)
    ps.note_start()                                       # a vendor resume openACE did not start
    printer.get_reactor().advance(3.0)
    assert obj.get_status(0.0)["job"]["state"] == "unestablished"
    from openace.model.expectations import ToolExpectation
    obj.expectations.exps.reset(declared=True)
    obj.expectations.exps.set(ToolExpectation(0, "PLA", "#FF0000", 210, "PLA Red", True, 0.4, None, None))
    obj._pending_temp["h0"] = 210.0
    assert obj.expectations.exps.declared is True
    gcode.run("OPENACE_JOB_MAP DEFAULT=1")
    st = obj.get_status(0.0)
    assert st["job"]["state"] == "established" and st["job"]["restored_from"] == "OPENACE_JOB_MAP"
    assert obj.expectations.exps.declared is True and obj.expectations.exps.get(0).temp == 210
    assert obj._pending_temp == {"h0": 210.0}


def test_a_slow_cancel_is_not_marked_unestablished_by_a_poll_tick(tmp_path):
    """The cancel wrapper holds the same transaction suppression a start does across the vendor handler:
    a real CANCEL_PRINT macro yields to the reactor while print_stats still reports printing/paused, and
    a poll tick landing in that window must not fabricate an unestablished job mid-cancel."""
    printer, obj, gcode, started, ps = boot_print(tmp_path)
    r = printer.get_reactor()
    gcode.run('SDCARD_PRINT_FILE FILENAME="m.gcode" OPENACE_MAP="[[0,1]]"')
    calls = []
    orig_mark = obj._mark_unestablished
    obj._mark_unestablished = lambda state, _orig=orig_mark: (calls.append(state), _orig(state))[-1]
    gcode.register_command("CANCEL_PRINT", None)

    def slow_cancel(g):
        r.advance(10.0)                                   # the reactor yield, mid-cancel, while a poll fires
        started.append("cancel")
        ps.note_cancel()

    gcode.register_command("CANCEL_PRINT", slow_cancel)
    obj._install_lifecycle_hooks()
    gcode.run("CANCEL_PRINT")
    assert calls == []                                    # never fabricated as unestablished mid-cancel
    assert started[-1] == "cancel"
    assert obj.job_active is False and obj.get_status(0.0)["job"]["source"] == "default"


# ------------------------------------------- fix round 2: N1/N2 regressions

def test_a_start_wrapper_issued_from_inside_cancel_keeps_suppression_until_cancel_exits(tmp_path):
    """The CANCEL_PRINT wrapper brackets `_job_depth` around the vendor handler too: a wrapped start
    command issued from inside the vendor cancel macro must see depth > 0 and pass straight through,
    never releasing `_start_in_progress` before the outer CANCEL_PRINT wrapper itself finishes."""
    printer, obj, gcode, started, ps = boot_print(tmp_path)
    r = printer.get_reactor()
    gcode.run('SDCARD_PRINT_FILE FILENAME="m.gcode" OPENACE_MAP="[[0,1]]"')
    calls = []
    orig_mark = obj._mark_unestablished
    obj._mark_unestablished = lambda state, _orig=orig_mark: (calls.append(state), _orig(state))[-1]
    gcode.register_command("CANCEL_PRINT", None)

    def vendor_cancel(g):
        gcode.run('SDCARD_PRINT_FILE FILENAME="cleanup.gcode"')   # the vendor macro issues its own start
        assert obj._start_in_progress is True                     # still suppressed mid-cancel
        r.advance(10.0)                                           # a poll tick lands here
        started.append("cancel")
        ps.note_cancel()

    gcode.register_command("CANCEL_PRINT", vendor_cancel)
    obj._install_lifecycle_hooks()
    gcode.run("CANCEL_PRINT")
    assert calls == []                                    # never fabricated as unestablished mid-cancel
    assert obj._start_in_progress is False and obj._job_depth == 0    # released only once cancel exits
    assert started[-1] == "cancel"
    assert obj.job_active is False and obj.get_status(0.0)["job"]["source"] == "default"


def test_a_cancel_issued_from_inside_a_start_keeps_the_outer_transaction_and_job_intact(tmp_path):
    """Reversed nesting from the case above: a CANCEL_PRINT reached from inside a start transaction's
    vendor handler must not release the outer start's suppression or clear the job the outer wrapper just
    activated. The cancel wrapper is bracketed symmetrically with the start wrapper: only the OUTERMOST
    wrapper owns `_start_in_progress` and clears the job, and here the start wrapper is outermost."""
    printer, obj, gcode, started, ps = boot_print(tmp_path)
    vsd = printer.lookup_object("virtual_sdcard")
    gcode.register_command("SDCARD_PRINT_FILE", None)

    def vendor_start(g):
        assert obj.job_active is True                      # _activate() already ran before this handler
        gcode.run("CANCEL_PRINT")                           # the vendor macro issues a nested cancel
        assert obj._start_in_progress is True                # still suppressed: the inner cancel did not release it
        assert obj._job_depth == 1                           # back to the outer start's own depth
        assert obj.job_active is True                        # and did not clear the job the outer start owns
        started.append(dict(g.get_command_parameters()))
        vsd.select(g.get("FILENAME"))
        ps.set_current_file(g.get("FILENAME"))
        ps.note_start()

    gcode.register_command("SDCARD_PRINT_FILE", vendor_start)
    obj._install_lifecycle_hooks()
    gcode.run('SDCARD_PRINT_FILE FILENAME="m.gcode" OPENACE_MAP="[[0,1]]"')
    assert started[-2] == "cancel"                          # the nested CANCEL_PRINT did run
    assert started[-1] == {"FILENAME": "m.gcode"}
    assert obj._start_in_progress is False and obj._job_depth == 0     # released only once the start exits
    assert obj.job_active is True                            # the outer start's job survived the inner cancel


def test_job_map_clears_a_leftover_m23_stage(tmp_path):
    """A stale M23 selection stage sitting next to an unestablished job is never valid; establishing
    the map must drop it rather than leaving it for a later M24 to discover."""
    printer, obj, gcode, started, ps = boot_print(tmp_path)
    ps.note_start()                                       # a vendor resume openACE did not start
    printer.get_reactor().advance(3.0)
    assert obj.get_status(0.0)["job"]["state"] == "unestablished"

    class _LeftoverStage:
        blocked_reason = None

    obj._staged = _LeftoverStage()
    assert obj.get_status(0.0)["job"]["staged"] == "pending"
    gcode.run("OPENACE_JOB_MAP DEFAULT=1")
    assert obj.get_status(0.0)["job"]["staged"] == "none"


# ------------------------------------------------- I1/I2 fix-round regression: every clear path syncs
# routing (R27), not just the host `_clear_job` wrapper. Built without Task 7's `make_printer`: a
# coordinator/routing pair is wired directly onto the booted extra, with no bound units -- exactly enough
# to observe the routing seam through the real command path.


def _attach_bare_coordinator(printer, obj):
    """A coordinator with no units, wired the way `_start_units` wires the real one, so
    OPENACE_JOB_CLEAR / CANCEL_PRINT exercise the SAME `RoutingAdapter.sync_job()` seam production
    code uses -- without needing a driver, a port or Task 7's `make_printer`."""
    from openace.coordinator.select import Coordinator, CoordinatorConfig

    class _StubPrinter:
        """Only what `Coordinator.__init__` touches (`printer.subscribe(...)`): no selection is made,
        so nothing here needs to move anything or report a snapshot."""
        def subscribe(self, fn):
            pass

    runtime = obj.runtime
    clock = runtime.ReactorClock(printer.get_reactor())
    coordinator = Coordinator(obj.store.topology, obj.store.default_map, obj.store.loaded,
                              obj.store.identities, {}, _StubPrinter(), clock, CoordinatorConfig())
    obj.coordinator = coordinator
    obj.routing = runtime.RoutingAdapter(obj, coordinator)
    return coordinator


def test_job_clear_through_the_real_command_drops_purge_provenance(tmp_path):
    """I1/I2: OPENACE_JOB_CLEAR calls `Lifecycle._clear_job` directly (never the host wrapper), and that
    is exactly the path the fix targets -- this test would have caught the regression the host-wrapper
    test could not."""
    printer, obj = boot(tmp_path)
    gcode = printer.lookup_object("gcode")
    coordinator = _attach_bare_coordinator(printer, obj)
    coordinator._head_tool["h0"] = 0
    before = obj.routing.revision
    gcode.run("OPENACE_JOB_CLEAR")
    assert obj.routing.revision > before                            # the seam was told
    assert coordinator._head_tool == {}                             # and provenance is gone


def test_cancel_print_through_the_real_command_drops_purge_provenance(tmp_path):
    """I1/I2: CANCEL_PRINT's wrapper also calls `Lifecycle._clear_job` directly, at depth 0, after the
    vendor macro returns -- the second of the four production paths the review named."""
    printer, obj, gcode, started, ps = boot_print(tmp_path)
    coordinator = _attach_bare_coordinator(printer, obj)
    coordinator._head_tool["h0"] = 0
    ps.note_start()
    before = obj.routing.revision
    gcode.run("CANCEL_PRINT")
    assert obj.routing.revision > before
    assert coordinator._head_tool == {}


@pytest.mark.parametrize('poll', [False, True])
def test_vendor_standby_end_clears_frozen_job_without_complete(tmp_path, poll):
    printer, obj, gcode, started, ps = boot_print(tmp_path)
    gcode.run('SDCARD_PRINT_FILE FILENAME=two.gcode OPENACE_MAP="[[0,1]]"')
    ps.state = 'standby'  # vendor reset/end, never reports complete
    if poll:
        printer.get_reactor().advance(3)
    else:
        obj._reconcile_print_state()
    assert not obj.job_active and obj._job_map is None
    assert obj.get_status(0)['job']['source'] == 'default'


def test_vendor_reset_inside_start_does_not_clear_new_frozen_map(tmp_path):
    printer, obj, gcode, started, ps = boot_print(tmp_path)
    gcode.run('SDCARD_PRINT_FILE FILENAME=first.gcode OPENACE_MAP="[[0,1]]"')
    ps.state = 'standby'
    gcode.register_command('SDCARD_PRINT_FILE', None)
    def start(g):
        ps.set_current_file(g.get('FILENAME'))  # upstream reset also reports standby
        obj._reconcile_print_state()
        printer.get_reactor().advance(3)
        assert obj.job_active and obj.job['pairs'] == [[1, 0]]
        printer.lookup_object('virtual_sdcard').select(g.get('FILENAME'))
        ps.note_start()
    gcode.register_command('SDCARD_PRINT_FILE', start)
    obj._install_lifecycle_hooks()
    gcode.run('SDCARD_PRINT_FILE FILENAME=second.gcode OPENACE_MAP="[[1,0]]"')
    obj._reconcile_print_state()
    assert obj.job_active and obj.job['file'] == 'second.gcode'


def test_standby_right_after_a_new_start_does_not_clear_the_job(tmp_path):
    """Live 2026-09-20: the vendor's start left print_stats in standby for a moment after the wrapper
    returned; a reconcile took that for a finished print and the running print's first T0 was refused."""
    printer, obj, gcode, started, ps = boot_print(tmp_path)
    r = printer.get_reactor()
    vsd = printer.lookup_object("virtual_sdcard")
    gcode.register_command("SDCARD_PRINT_FILE", None)

    def vendor_start_that_flips_state_later(g):
        started.append(dict(g.get_command_parameters()))
        vsd.select(g.get("FILENAME"))
        ps.set_current_file(g.get("FILENAME"))      # print_stats: standby, not yet printing

    gcode.register_command("SDCARD_PRINT_FILE", vendor_start_that_flips_state_later)
    obj._install_lifecycle_hooks()
    gcode.run('SDCARD_PRINT_FILE FILENAME="cube.gcode" OPENACE_MAP="[[0,1]]"')
    assert obj.job_active is True
    obj._reconcile_print_state()                       # the reconcile that used to clear it
    r.advance(3.0)                                     # and a poll tick
    assert obj.job_active is True and obj.get_status(0.0)["job"]["file"] == "cube.gcode"
    ps.note_start()                                    # the vendor flips to printing
    r.advance(3.0)
    assert obj.job_active is True and obj._job_established
    ps.note_complete()
    r.advance(3.0)
    assert obj.job_active is False


def test_a_new_start_that_never_runs_is_cleared_after_the_grace(tmp_path):
    printer, obj, gcode, started, ps = boot_print(tmp_path)
    r = printer.get_reactor()
    vsd = printer.lookup_object("virtual_sdcard")
    gcode.register_command("SDCARD_PRINT_FILE", None)
    gcode.register_command("SDCARD_PRINT_FILE", lambda g: (vsd.select(g.get("FILENAME")), ps.set_current_file(g.get("FILENAME"))))
    obj._install_lifecycle_hooks()
    gcode.run('SDCARD_PRINT_FILE FILENAME="cube.gcode" OPENACE_MAP="[[0,1]]"')
    assert obj.job_active is True
    r.advance(60.0)
    assert obj.job_active is True
    r.advance(200.0)
    assert obj.job_active is False


def test_a_fault_from_a_finished_print_is_not_still_reported_at_the_next_one(tmp_path):
    """Live 2026-09-23: a print recovered from a mid-print pause, ran to completion, and openACE still
    reported "the ACE stopped responding" afterwards. A stale message on a healthy machine is how an
    operator learns to stop reading them. A clean end clears it; a FAILED start keeps its reason."""
    printer, obj, gcode, started, ps = boot_print(tmp_path)
    obj.last_error = "the ACE stopped responding during the print"
    obj.lifecycle._clear_job("print complete")
    assert obj.last_error is None, "a completed print still reports the fault it recovered from"

    obj.last_error = "the ACE stopped responding during the print"
    obj.lifecycle._clear_job("start failed")
    assert obj.last_error is not None, "a failed start must keep the reason it failed for"
