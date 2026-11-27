#!/usr/bin/env python3
"""Check that the phase-3 plan IS the executed tree, and that reconstructing it reproduces the suite.

The plan pins a BASE revision and embeds every file that differs from it. This script (R25):

  a. checks every embedded block against the executed tree, byte for byte;
  b. computes the set of files differing from the base in the executed tree and FAILS if any is not
     embedded -- the check that catches a change the plan forgot to carry;
  c. fails on a duplicate path block, since two copies of a file cannot both be authoritative;
  d. reconstructs base + embedded into a fresh temporary directory and runs the suite there, which is
     what a reader actually gets when they follow the plan.

Usage:
    scripts/verify_plan_correspondence.py [--work DIR] [--base REV] [--reconstruct] [--python PY]

`--work` (or $OPENACE_PLAN_WORK) is the executed tree. `--reconstruct` also builds and tests the
reconstruction; without it only (a), (b) and (c) run.
"""
import argparse
import hashlib
import os
import re
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
PLAN = os.path.join(REPO, "docs", "superpowers", "plans", "2026-09-16-openace-phase3-drivers.md")
BLOCK = re.compile(r"^```(?:python|makefile|json|ini|text)\n# ([^\n]+?)\n(.*?)^```$", re.M | re.S)
# Build artefacts and local environments are not part of the tree the plan describes.
IGNORED_DIRS = ("__pycache__", ".git", ".pytest_cache", ".ruff_cache")
IGNORED_PREFIXES = (".venv",)
IGNORED_SUFFIXES = (".pyc", ".egg-info")

# CONTROL FILES (R44): the documents that describe the work rather than being it. The plan cannot embed
# itself, and the diagrams and planning workspace are not part of the implementation the plan
# reconstructs. Everything outside this list is covered, so the exclusion is a short, explicit list and
# not a rule anyone has to infer.
CONTROL_PREFIXES = (
    "docs/superpowers/",          # plans and specs, including this plan itself
    "docs/diagrams/",             # generated diagram artefacts
    "docs/research/",             # research memos: inputs to the plan, not files it creates
    "docs/testing/",              # acceptance checklists, written as prose by the tasks
    ".superpowers/",               # the SDD workspace: task briefs, reports, reviews and review diffs
    "third_party/",                # vendored upstream code, fetched per its own task's shell steps and
                                    # pinned by commit (THIRD_PARTY.md), not authored content to embed
    "THIRD_PARTY.md",              # provenance for the above: what was vendored, from where, at what pin
)


def is_control_file(path):
    return any(path.startswith(prefix) for prefix in CONTROL_PREFIXES)


def parse_args(argv):
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--work", default=os.environ.get("OPENACE_PLAN_WORK",
                                                         os.path.join(HERE, "work")))
    parser.add_argument("--base", default=None, help="base revision; default: read from the plan")
    parser.add_argument("--plan", default=PLAN)
    parser.add_argument("--reconstruct", action="store_true",
                        help="build base + embedded into a temp dir and run the suite there")
    parser.add_argument("--check-tree", action="store_true",
                        help="check an implementation-shaped checkout against the manifest")
    parser.add_argument("--python", default=sys.executable)
    parser.add_argument("--keep", action="store_true", help="keep the reconstruction directory")
    return parser.parse_args(argv)


def embedded_blocks(plan_text):
    """{path: body}, plus the list of paths that appeared more than once."""
    blocks, duplicates = {}, []
    for path, body in BLOCK.findall(plan_text):
        path = path.strip()
        if path in blocks:
            duplicates.append(path)
        blocks[path] = body
    return blocks, duplicates


def base_revision(plan_text, override):
    if override:
        return override
    match = re.search(r"[Bb]ase revision[^`]*`([0-9a-f]{7,40})`", plan_text)
    if not match:
        raise SystemExit("the plan does not pin a base revision (expected: base revision `<sha>`)")
    return match.group(1)


def git_blob_hash(path):
    with open(path, "rb") as handle:
        data = handle.read()
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def base_tree(base):
    out = subprocess.check_output(["git", "-C", REPO, "ls-tree", "-r", base], text=True)
    tree = {}
    for line in out.splitlines():
        meta, path = line.split("\t", 1)
        tree[path] = meta.split()[2]
    return tree


def walk(work):
    """Yield the files the plan can describe: git-tracked and non-ignored untracked files of `work` in a git checkout
    (so nested worktrees under .worktrees/, ignored artefacts such as uv.lock and virtualenvs never
    count), else a filesystem walk (a reconstruction directory is not a repository)."""
    try:
        out = subprocess.check_output(["git", "-C", work, "ls-files", "--cached", "--others", "--exclude-standard", "-z"], text=True,
                                      stderr=subprocess.DEVNULL)
    except (subprocess.CalledProcessError, OSError):
        out = None
    if out is not None:
        for relpath in out.split("\0"):
            if not relpath or relpath.endswith(IGNORED_SUFFIXES):
                continue
            head = relpath.split("/", 1)[0]
            if head in IGNORED_DIRS or head.startswith(IGNORED_PREFIXES) or head.endswith(IGNORED_SUFFIXES):
                continue
            if os.path.isfile(os.path.join(work, relpath)):
                yield relpath
        return
    for root, dirs, files in os.walk(work):
        dirs[:] = [d for d in dirs
                   if d not in IGNORED_DIRS and not d.startswith(IGNORED_PREFIXES)
                   and not d.endswith(IGNORED_SUFFIXES)]
        for name in files:
            if name.endswith(IGNORED_SUFFIXES):
                continue
            relpath = os.path.relpath(os.path.join(root, name), work).replace(os.sep, "/")
            if relpath == ".git":
                # In a worktree `.git` is a plain FILE (a pointer to the real gitdir), not the directory
                # IGNORED_DIRS already skips; either way it is repository plumbing, never part of the
                # tree the plan describes.
                continue
            yield relpath


def reconstruct(base, blocks, work, python, keep):
    """base + embedded files -> a fresh tree, then run its suite there."""
    target = tempfile.mkdtemp(prefix="openace-plan-reconstruction-")
    archive = subprocess.check_output(["git", "-C", REPO, "archive", base])
    subprocess.run(["tar", "-x", "-C", target], input=archive, check=True)
    for path, body in sorted(blocks.items()):
        destination = os.path.join(target, path)
        os.makedirs(os.path.dirname(destination), exist_ok=True)
        with open(destination, "w") as handle:
            handle.write(body if body.endswith("\n") else body + "\n")
    print("reconstructed %s + %d embedded files into %s" % (base, len(blocks), target))
    result = subprocess.run([python, "-m", "pytest", "-q"], cwd=target)
    if not keep:
        shutil.rmtree(target, ignore_errors=True)
    return result.returncode


def main(argv=None):
    args = parse_args(argv)
    plan_text = open(args.plan).read()
    blocks, duplicates = embedded_blocks(plan_text)
    base = base_revision(plan_text, args.base)
    tree = base_tree(base)

    problems = []
    for path in duplicates:
        problems.append("%s: embedded more than once" % path)

    changed = []
    for path in sorted(walk(args.work)):
        if is_control_file(path):
            continue                      # a control file describes the work; it is not the work (R44)
        disk = os.path.join(args.work, path)
        if tree.get(path) != git_blob_hash(disk):
            changed.append(path)

    identical = 0
    for path in changed:
        if path not in blocks:
            problems.append("%s: differs from %s but is NOT embedded in the plan" % (path, base))
            continue
        with open(os.path.join(args.work, path)) as handle:
            disk_text = handle.read()
        if blocks[path].rstrip("\n") != disk_text.rstrip("\n"):
            problems.append("%s: the embedded copy differs from the executed tree" % path)
            continue
        identical += 1
    for path in sorted(set(blocks) - set(changed)):
        problems.append("%s: embedded but identical to %s (nothing to carry) or missing from the tree"
                        % (path, base))

    print("base %s: %d changed files, %d embedded, %d byte-identical"
          % (base, len(changed), len(blocks), identical))
    for problem in problems:
        print("FAIL %s" % problem)
    if problems:
        print("%d problems" % len(problems))
        return 1
    print("manifest complete: every changed file is embedded and matches")
    if args.check_tree:
        # --check-tree is the gate's mode: the checkout in front of us must BE the manifest. The checks
        # above already proved that; reaching here means it does.
        print("check-tree: %s matches the manifest" % os.path.abspath(args.work))
    if args.reconstruct:
        return reconstruct(base, blocks, args.work, args.python, args.keep)
    return 0


if __name__ == "__main__":
    sys.exit(main())
