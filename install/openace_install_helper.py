#!/usr/bin/env python3
"""Text and fingerprint helper for install.sh / uninstall.sh.

Every operation takes paths as ARGUMENTS, so the shell never interpolates a path into a command string
and a directory containing a quote or a space cannot become shell syntax. Klipper hosts ship python3
(Debian 11 on the ZR-Ultra), so this needs nothing beyond the standard library.

Blocks openACE appends are delimited by markers, so uninstall can find exactly what was added and leave
everything a user wrote afterwards in place:

    # >>> openACE <tag> >>>
    ...
    # <<< openACE <tag> <<<
"""
import configparser
import hashlib
import os
import re
import sys

START = "# >>> openACE %s >>>"
END = "# <<< openACE %s <<<"


def sha256_text(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def sha256_file(path):
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


def block_re(tag):
    return re.compile(r"\n?" + re.escape(START % tag) + r"\n.*?" + re.escape(END % tag) + r"\n?", re.S)


def find_block(text, tag):
    m = block_re(tag).search(text)
    return m.group(0) if m else None


def included_files(path, seen=None):
    """`path` plus every file it pulls in through [include ...], recursively (globs resolved)."""
    import glob
    seen = seen if seen is not None else []
    real = os.path.realpath(path)
    if real in seen or not os.path.isfile(path):
        return seen
    seen.append(real)
    base = os.path.dirname(path)
    with open(path, "r", errors="replace") as f:
        for line in f:
            m = re.match(r"^\s*\[include\s+(.+?)\]\s*$", line)
            if not m:
                continue
            pattern = m.group(1).strip()
            target = pattern if os.path.isabs(pattern) else os.path.join(base, pattern)
            matches = sorted(glob.glob(target)) or ([target] if os.path.isfile(target) else [])
            for found in matches:
                included_files(found, seen)
    return seen


def has_section(section, path):
    """Is `[section]` present in `path` or anything it includes? Prints the first file that has it."""
    wanted = section.strip().lower()
    for f in included_files(path):
        try:
            with open(f, "r", errors="replace") as fh:
                for line in fh:
                    name = re.match(r"^\s*\[([^\]]+)\]", line)
                    if name and name.group(1).strip().lower().split()[0] == wanted:
                        print(f)
                        return 0
        except OSError:
            continue
    return 1


def get_option(section, option, path):
    """Print the value of `option` in `[section]` from `path` or anything it includes. Klipper config is
    INI-with-colons, so both `name: value` and `name = value` are accepted."""
    wanted_section, wanted_option = section.strip().lower(), option.strip().lower()
    for f in included_files(path):
        current = None
        try:
            with open(f, "r", errors="replace") as fh:
                for line in fh:
                    header = re.match(r"^\s*\[([^\]]+)\]", line)
                    if header:
                        current = header.group(1).strip().lower().split()[0]
                        continue
                    if current != wanted_section:
                        continue
                    m = re.match(r"^\s*([A-Za-z0-9_]+)\s*[:=]\s*(.*?)\s*$", line)
                    if m and m.group(1).lower() == wanted_option:
                        print(os.path.expanduser(m.group(2)))
                        return 0
        except OSError:
            continue
    return 1


AUTOSAVE_HEADER = "#*# <---------------------- SAVE_CONFIG ---------------------->"


def append_block(path, tag, content_path):
    with open(content_path, "r") as f:
        body = f.read()
    if not body.endswith("\n"):
        body += "\n"
    block = "\n%s\n%s%s\n" % (START % tag, body, END % tag)
    with open(path, "r") as f:
        text = f.read()
    pos = text.find(AUTOSAVE_HEADER)
    if pos >= 0:
        # Klipper's SAVE_CONFIG block must stay the LAST thing in the file: klippy/configfile.py logs
        # "modifications after header" and discards the whole autosave state (bed mesh, PID, offsets)
        # if any non-`#*#` line follows it. Insert the block verbatim at the header's position, touching
        # no surrounding byte, so that removing exactly `block` (what remove_block does) restores the
        # original file byte for byte.
        text = text[:pos] + block + text[pos:]
    else:
        text = text + block
    with open(path, "w") as f:
        f.write(text)
    print(sha256_text(block))
    return 0


def remove_block(path, tag, fingerprint):
    """Remove the block only if it is still exactly what we installed. Anything else is reported, not cut."""
    if not os.path.isfile(path):
        print("missing: %s" % path, file=sys.stderr)
        return 3
    with open(path, "r") as f:
        text = f.read()
    block = find_block(text, tag)
    if block is None:
        print("no openACE %s block in %s" % (tag, path), file=sys.stderr)
        return 3
    if sha256_text(block) != fingerprint:
        print("openACE %s block in %s was edited since install; leaving it in place" % (tag, path), file=sys.stderr)
        return 4
    with open(path, "w") as f:
        f.write(text.replace(block, "", 1))
    return 0


def _test_fail_hook_name(cmd, argv):
    """Name used to match OPENACE_INSTALL_TEST_FAIL (see below)."""
    if cmd == "append-block" and len(argv) > 3:
        return "append-%s" % argv[3]
    return cmd


def main(argv):
    cmd = argv[1]
    # Test-only failure injection: install/install.sh's rollback tests set OPENACE_INSTALL_TEST_FAIL to a
    # hook name (e.g. "append-include" for `append-block <path> include ...`, or a bare subcommand name
    # such as "sha256-file" otherwise) to force that one helper invocation to fail, so the tests can verify
    # install.sh rolls back cleanly when a step deep inside the apply phase raises. Never set in production.
    fail_hook = os.environ.get("OPENACE_INSTALL_TEST_FAIL")
    if fail_hook and fail_hook == _test_fail_hook_name(cmd, argv):
        print("openace_install_helper: test hook: forced failure for %r" % fail_hook, file=sys.stderr)
        return 1
    if cmd == "sha256-file":
        print(sha256_file(argv[2]))
        return 0
    if cmd == "sha256-text":
        print(sha256_text(argv[2]))
        return 0
    if cmd == "has-section":
        return has_section(argv[2], argv[3])
    if cmd == "get-option":
        return get_option(argv[2], argv[3], argv[4])
    if cmd == "list-includes":
        for f in included_files(argv[2]):
            print(f)
        return 0
    if cmd == "append-block":
        return append_block(argv[2], argv[3], argv[4])
    if cmd == "remove-block":
        return remove_block(argv[2], argv[3], argv[4])
    if cmd == "write-text":
        with open(argv[2], "w") as f:
            f.write(argv[3] + "\n")
        print(sha256_text(argv[3] + "\n"))
        return 0
    print("unknown helper command %r" % cmd, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
