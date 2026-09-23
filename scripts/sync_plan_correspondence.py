#!/usr/bin/env python3
"""Mechanically re-sync the phase-3 plan's embedded file blocks and Correspondence table to the tree.

`verify_plan_correspondence.py` proves the plan and the tree agree; it never fixes a disagreement. This
script does the fixing, using the exact same block grammar the verifier reads (`BLOCK`, `is_control_file`,
`base_tree`, `walk`), so a change here can never let the two scripts see the plan differently:

  1. For every path already embedded whose body no longer matches the tree, replace the body in place
     (same fence language, same position in the document).
  2. For every path that differs from the base revision, is not a control file, and has NO embedded
     block at all, insert one -- in the owning task's section, right before that section's next `### Task`
     heading -- using `SECTION_FOR` to find the section and the extension to pick a fence language.
  3. For every embedded path that is no longer in the changed set (reverted to the base byte-for-byte, or
     deleted from the tree), remove its block: an embedded block for a file with nothing to carry is a
     problem the verifier flags on its own (R25 (c) neighbours this: a stale block is not a duplicate,
     but it is just as wrong to leave in).
  4. Regenerate the `## Correspondence` table from the (possibly new) block set, one row per path, each
     citing the section its block now lives in and the sha256 of the file as executed.

This only ever touches the plan file. It never rewrites the tree -- the tree is the ground truth (P3).

Usage: sync_plan_correspondence.py [--work DIR] [--base REV] [--plan PATH] [--check]

`--check` runs the same steps but writes nothing and exits 1 if the plan would have changed -- useful to
confirm the plan is already in sync without touching it.
"""
import argparse
import hashlib
import os
import re
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, HERE)
import verify_plan_correspondence as vpc  # noqa: E402  (reuse BLOCK, is_control_file, base_tree, walk)

PLAN = vpc.PLAN
SECTION_RE = re.compile(r"^### (Task \d+: .+)$", re.M)
# A task's section ends at its own next `### Task` heading OR the top-level `## ` heading that follows
# it (e.g. `## Correspondence`, `## What this phase does not do`) -- whichever comes first. Without the
# second alternative, the LAST task's "section" would run to end-of-file and swallow every top-level
# section after it, including the Correspondence table itself.
NEXT_HEADING_RE = re.compile(r"^(?:### Task \d+: .+|## [^#\n].*)$", re.M)

FENCE_FOR_EXT = {
    ".py": "python",
    ".mk": "makefile",
    ".json": "json",
    ".ini": "ini",
    ".cfg": "ini",
    ".toml": "ini",
}


def fence_for(path):
    if os.path.basename(path) in ("Makefile", "makefile"):
        return "makefile"
    return FENCE_FOR_EXT.get(os.path.splitext(path)[1], "text")


# Paths added by review-fix rounds or later tasks that the plan's original code blocks never carried,
# mapped to the section that owns them (P1: a task's implementer takes a file in its final embedded
# form even when a later round touched it; the section is where that round's work is documented).
SECTION_FOR = {
    'tests/binding/test_adaptive_config.py': 'Task 6: Coordinator, drivers and the Klipper reactor',
    'openace/coordinator/adaptive.py': 'Task 6: Coordinator, drivers and the Klipper reactor',
    'openace/coordinator/adaptive_flow.py': 'Task 6: Coordinator, drivers and the Klipper reactor',
    'tests/coordinator/test_adaptive_probe.py': 'Task 6: Coordinator, drivers and the Klipper reactor',
    'tests/coordinator/test_adaptive_flow.py': 'Task 6: Coordinator, drivers and the Klipper reactor',
    'tests/coordinator/test_adaptive_select.py': 'Task 6: Coordinator, drivers and the Klipper reactor',
    'tests/coordinator/test_adaptive_unload.py': 'Task 6: Coordinator, drivers and the Klipper reactor',
    'tests/coordinator/test_edge_feed_slip.py': 'Task 6: Coordinator, drivers and the Klipper reactor',
    'tests/klipper/test_adaptive_probe_wire.py': 'Task 6: Coordinator, drivers and the Klipper reactor',
    'tests/klipper/test_adaptive_persistence.py': 'Task 6: Coordinator, drivers and the Klipper reactor',
    'tests/binding/test_learned_paths.py': 'Task 6: Coordinator, drivers and the Klipper reactor',
    'tests/klipper/test_commands.py': 'Task 6: Coordinator, drivers and the Klipper reactor',
    'openace/coordinator/measure.py': 'Task 6: Coordinator, drivers and the Klipper reactor',
    'tests/binding/test_measure_tokens.py': 'Task 6: Coordinator, drivers and the Klipper reactor',
    'tests/coordinator/test_measure_path.py': 'Task 6: Coordinator, drivers and the Klipper reactor',
    'tests/coordinator/test_d19.py': 'Task 6: Coordinator, drivers and the Klipper reactor',
    'tests/drivers/test_d19.py': 'Task 5: The ACE 2 driver and its stateful pty emulator',
    'tests/klipper/test_d19.py': 'Task 6: Coordinator, drivers and the Klipper reactor',
    'tests/klipper/test_measure_path.py': 'Task 6: Coordinator, drivers and the Klipper reactor',
    "openace/drivers/telemetry.py": "Task 5: The ACE 2 driver and its stateful pty emulator",
    "tests/drivers/test_motion_telemetry.py": "Task 5: The ACE 2 driver and its stateful pty emulator",
    "tests/protocol/test_feed_info.py": "Task 5: The ACE 2 driver and its stateful pty emulator",
    "tests/klipper/test_motion_telemetry.py": "Task 6: Coordinator, drivers and the Klipper reactor",
    "openace/interfaces/filament_unit.py": "Task 6: Coordinator, drivers and the Klipper reactor",
    'openace/drivers/stop_guard.py': 'Task 5: The ACE 2 driver and its stateful pty emulator',
    'tests/drivers/test_stop_race.py': 'Task 5: The ACE 2 driver and its stateful pty emulator',
    'tests/coordinator/test_rollback_qualification.py': 'Task 6: Coordinator, drivers and the Klipper reactor',
    'tests/coordinator/test_rollback_unload.py': 'Task 6: Coordinator, drivers and the Klipper reactor',
    'tests/klipper/test_rollback_qualification.py': 'Task 6: Coordinator, drivers and the Klipper reactor',
    'tests/klipper/test_rollback_shutdown.py': 'Task 6: Coordinator, drivers and the Klipper reactor',

    "openace/coordinator/edge_feed.py": "Task 6: Coordinator, drivers and the Klipper reactor",
    "openace/coordinator/unload.py": "Task 6: Coordinator, drivers and the Klipper reactor",
    "tests/coordinator/test_assist_off.py": "Task 6: Coordinator, drivers and the Klipper reactor",
    "tests/coordinator/test_edge_feed.py": "Task 6: Coordinator, drivers and the Klipper reactor",
    "tests/coordinator/test_next_resume.py": "Task 6: Coordinator, drivers and the Klipper reactor",
    "tests/coordinator/test_next_resume_review.py": "Task 6: Coordinator, drivers and the Klipper reactor",
    "tests/coordinator/test_next_unload.py": "Task 6: Coordinator, drivers and the Klipper reactor",
    "tests/coordinator/test_next_unload_review.py": "Task 6: Coordinator, drivers and the Klipper reactor",
    "tests/binding/test_next_paths.py": "Task 6: Coordinator, drivers and the Klipper reactor",
    "tests/klipper/test_next_assist_off.py": "Task 6: Coordinator, drivers and the Klipper reactor",
    "tests/klipper/test_next_unload_adapter.py": "Task 6: Coordinator, drivers and the Klipper reactor",
    "tests/klipper/test_next_round.py": "Task 6: Coordinator, drivers and the Klipper reactor",
    "tests/lint/test_next_correspondence.py": "Task 6: Coordinator, drivers and the Klipper reactor",
    "config/openace-u1.cfg": "Task 9: Gate, lint scope and the acceptance matrix",
    "tests/klipper/test_temp_wrapper.py": "Task 6: Coordinator, drivers and the Klipper reactor",
    "openace/coordinator/assist.py": "Task 6: Coordinator, drivers and the Klipper reactor",
    "tests/coordinator/test_buffer_assist.py": "Task 6: Coordinator, drivers and the Klipper reactor",
    "openace/protocol/v1.py": "Task 4: The serial transport",
    "tests/binding/test_config_model.py": "Task 6: Coordinator, drivers and the Klipper reactor",
    "tests/klipper/test_lifecycle.py": "Task 6: Coordinator, drivers and the Klipper reactor",
    "tests/klipper/test_openace_load.py": "Task 6: Coordinator, drivers and the Klipper reactor",
    "tests/model/test_persistence.py": "Task 5: The ACE 2 driver and its stateful pty emulator",
    "pyproject.toml": "Task 9: Gate, lint scope and the acceptance matrix",
    "scripts/sync_plan_correspondence.py": "Task 9: Gate, lint scope and the acceptance matrix",
    # On-device phase 2 acceptance (2026-09-17): the installer learned to insert config blocks above
    # Klipper's SAVE_CONFIG autosave header; the installer is not a phase-3 module, so its blocks live
    # with the gate that runs its tests.
    "install/openace_install_helper.py": "Task 9: Gate, lint scope and the acceptance matrix",
    "tests/install/test_install.py": "Task 9: Gate, lint scope and the acceptance matrix",
    # Final-review fix round: the per-head sensor token is recorded in the shipped ZR-Ultra profile
    # (I2), and the active-head lookup the printer adapter and heater routing had a copy each of now
    # lives once on `Topology` (M2).
    "config/openace-zr_ultra.cfg": "Task 7: ZR-Ultra adapter actions with motion",
    "openace/model/topology.py": "Task 6: Coordinator, drivers and the Klipper reactor",
    # Sign-off review round: the editing guard learned to name WHY a head is held, the coordinator
    # learned to report what it holds, and the partner's reproductions are carried as a test file of
    # their own. All three belong to the task that owns the coordinator and the binding.
    "openace/coordinator/reservations.py": "Task 6: Coordinator, drivers and the Klipper reactor",
    "openace/model/guards.py": "Task 6: Coordinator, drivers and the Klipper reactor",
    "tests/klipper/test_review_signoff.py": "Task 6: Coordinator, drivers and the Klipper reactor",
    # On-device phase 3 acceptance (2026-09-17), the ZR-Ultra x ACE 2 re-plug: OPENACE_RECOVER learned
    # to reopen a unit whose session closed while its port stayed present (D1), and recovery learned to
    # read toolhead presence on demand and to tell an unqualified sensor apart from a missing one (D2).
    # The reconnect is a unit/coordinator concern; the sensor half is the printer adapter's.
    "openace/interfaces/printer.py": "Task 6: Coordinator, drivers and the Klipper reactor",
    "tests/emulator/printer_sim.py": "Task 6: Coordinator, drivers and the Klipper reactor",
    "tests/klipper/test_hw_fixes.py": "Task 7: ZR-Ultra adapter actions with motion",
    # hardware fixes round 2 (D3-D6, docs/superpowers/plans/2026-09-18-openace-phase3-hw-fixes-2.md)
    "tests/conftest.py": "Task 6: Coordinator, drivers and the Klipper reactor",
    "tests/coordinator/test_capture.py": "Task 6: Coordinator, drivers and the Klipper reactor",
    "tests/klipper/test_hw_fixes_2.py": "Task 7: ZR-Ultra adapter actions with motion",
    "tests/klipper/test_zr_ultra_macros.py": "Task 7: ZR-Ultra adapter actions with motion",
    "tests/klipper/macro_harness.py": "Task 7: ZR-Ultra adapter actions with motion",
    "tests/klipper/fixtures/zr_ultra_vendor_macros.cfg": "Task 7: ZR-Ultra adapter actions with motion",
    "tests/klipper/fake_klippy.py": "Task 7: ZR-Ultra adapter actions with motion",
    "tests/emulator/unit_sim.py": "Task 6: Coordinator, drivers and the Klipper reactor",
    # The partner's review of those fixes (2026-09-17): the reopen's termination wait, the fresh
    # presence read, and the abandonment of a reopen that ran out of time. Carried as a test file of
    # its own beside the earlier review rounds, under the task that owns the unit runtime.
    "tests/klipper/test_review_hw.py": "Task 6: Coordinator, drivers and the Klipper reactor",
    # The staged capture qualification, OPENACE_QUALIFY (docs/superpowers/plans/
    # 2026-09-18-openace-capture-qualification.md): the coordinator mixin and its tests belong to the
    # coordinator's task, the adapter's retract/at_park and the booted-extra tests to the ZR-Ultra one.
    "openace/coordinator/qualify.py": "Task 6: Coordinator, drivers and the Klipper reactor",
    "tests/coordinator/test_qualify.py": "Task 6: Coordinator, drivers and the Klipper reactor",
    "tests/klipper/test_qualify.py": "Task 7: ZR-Ultra adapter actions with motion",
    "tests/coordinator/test_review_qualify.py": "Task 6: Coordinator, drivers and the Klipper reactor",
}


def parse_args(argv):
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--work", default=os.environ.get("OPENACE_PLAN_WORK", REPO))
    parser.add_argument("--base", default=None)
    parser.add_argument("--plan", default=PLAN)
    parser.add_argument("--check", action="store_true",
                        help="write nothing; exit 1 if the plan would change")
    return parser.parse_args(argv)


def section_positions(text):
    """[(section_name, start, end)] -- end is the next heading (task or top-level) or len(text)."""
    headings = [m.start() for m in NEXT_HEADING_RE.finditer(text)]
    positions = []
    for m in SECTION_RE.finditer(text):
        start = m.end()
        later = [h for h in headings if h > m.start()]
        end = later[0] if later else len(text)
        positions.append((m.group(1), start, end))
    return positions


def git_blob_hash(path):
    with open(path, "rb") as handle:
        data = handle.read()
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def sha256_16(path):
    with open(path, "rb") as handle:
        data = handle.read()
    return hashlib.sha256(data).hexdigest()[:16]


def block_text(path, body):
    text = body if body.endswith("\n") else body + "\n"
    return "```%s\n# %s\n%s```\n" % (fence_for(path), path, text)


def existing_block_span(plan_text, path):
    """(start, end) of the whole ```...``` block for `path`, or None."""
    for m in vpc.BLOCK.finditer(plan_text):
        if m.group(1).strip() == path:
            return m.start(), m.end() + 1 if plan_text[m.end():m.end() + 1] == "\n" else m.end()
    return None


def main(argv=None):
    args = parse_args(argv)
    plan_text = open(args.plan).read()
    blocks, duplicates = vpc.embedded_blocks(plan_text)
    if duplicates:
        print("refusing to sync: duplicate path block(s): %s" % ", ".join(sorted(set(duplicates))),
              file=sys.stderr)
        return 1
    base = args.base or vpc.base_revision(plan_text, None)
    tree = vpc.base_tree(base)

    changed = []
    for path in sorted(vpc.walk(args.work)):
        if vpc.is_control_file(path):
            continue
        disk = os.path.join(args.work, path)
        if tree.get(path) != git_blob_hash(disk):
            changed.append(path)
    changed_set = set(changed)

    updated = 0
    added = []
    removed = []

    # 1 & 3: replace stale bodies, drop blocks for paths no longer changed.
    for path in sorted(blocks):
        if path not in changed_set:
            removed.append(path)
            continue
        with open(os.path.join(args.work, path)) as handle:
            disk_text = handle.read()
        if blocks[path].rstrip("\n") != disk_text.rstrip("\n"):
            span = existing_block_span(plan_text, path)
            plan_text = plan_text[:span[0]] + block_text(path, disk_text) + plan_text[span[1]:]
            updated += 1

    for path in removed:
        span = existing_block_span(plan_text, path)
        if span:
            plan_text = plan_text[:span[0]] + plan_text[span[1]:]

    # 2: insert a block for every changed-but-unembedded path, in its owning section.
    missing = sorted(p for p in changed_set if p not in blocks)
    for path in missing:
        section = SECTION_FOR.get(path)
        if not section:
            print("no owning section configured for new file %s -- add it to SECTION_FOR" % path,
                  file=sys.stderr)
            return 1
        with open(os.path.join(args.work, path)) as handle:
            disk_text = handle.read()
        positions = section_positions(plan_text)
        target = next((s for s in positions if s[0] == section), None)
        if target is None:
            print("section %r not found in the plan" % section, file=sys.stderr)
            return 1
        _, _, end = target
        insertion = "\n" + block_text(path, disk_text)
        plan_text = plan_text[:end] + insertion + plan_text[end:]
        added.append(path)

    # 4: regenerate the Correspondence table from the final block set.
    blocks, duplicates = vpc.embedded_blocks(plan_text)
    assert not duplicates, duplicates
    positions = section_positions(plan_text)

    def section_of(path):
        span = existing_block_span(plan_text, path)
        for name, start, end in positions:
            if start <= span[0] < end:
                return name
        return "?"

    rows = ["| File | sha256 (first 16) | Section |", "|---|---|---|"]
    for path in sorted(blocks):
        digest = sha256_16(os.path.join(args.work, path))
        rows.append("| `%s` | `%s` | %s |" % (path, digest, section_of(path)))
    table = "\n".join(rows)

    table_re = re.compile(r"(\| File \| sha256 \(first 16\) \| Section \|\n\|---\|---\|---\|\n)"
                          r"(?:\|.*\|\n)*")
    plan_text, n = table_re.subn(lambda m: table + "\n", plan_text, count=1)
    if n != 1:
        print("could not find the Correspondence table to regenerate", file=sys.stderr)
        return 1

    original = open(args.plan).read()
    if plan_text == original:
        print("plan already in sync: 0 blocks updated, 0 added, 0 removed, table unchanged")
        return 0

    print("blocks updated: %d, added: %s, removed: %s" % (updated, added or "none", removed or "none"))
    if args.check:
        print("--check: plan would change; not writing")
        return 1
    with open(args.plan, "w") as handle:
        handle.write(plan_text)
    print("wrote %s" % args.plan)
    return 0


if __name__ == "__main__":
    sys.exit(main())
