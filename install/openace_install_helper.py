#!/usr/bin/env python3
"""Text and fingerprint helper for install.sh / uninstall.sh.

Every operation takes paths as ARGUMENTS, so the shell never interpolates a path into a command string
and a directory containing a quote or a space cannot become shell syntax. install.sh runs it under
Klipper's own interpreter (KLIPPER_PYTHON, 3.8-3.11), so it needs nothing beyond the standard library
and, for `config-check`, the checkout's own `openace.binding.config_model` key lists.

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


def block_body(path, tag):
    """Print the body of the openACE `tag` block (between the markers); exit 3 when there is none."""
    with open(path, "r") as f:
        block = find_block(f.read(), tag)
    if block is None:
        return 3
    lines = block.strip("\n").split("\n")
    sys.stdout.write("\n".join(lines[1:-1]) + "\n")
    return 0


# ------------------------------------------------------------------ REL-02 config checks
def parse_cfg(path):
    """Sections of one Klipper config file, with line numbers: [(name, line, {option: (value, line)})].
    Klipper's own preprocessing first (every line is cut at its first '#'); an indented line continues
    the previous option. `[include ...]` lines are not sections."""
    sections = []
    current = None
    last = None
    with open(path, "r", errors="replace") as f:
        for number, raw in enumerate(f, 1):
            line = raw.rstrip("\n")
            pos = line.find("#")
            if pos >= 0:
                line = line[:pos]
            if not line.strip():
                continue
            header = re.match(r"^\[([^\]]+)\]\s*$", line)
            if header:
                name = header.group(1).strip()
                last = None
                if name.lower().startswith("include "):
                    current = None
                    continue
                current = (name, number, {})
                sections.append(current)
                continue
            if line[:1] in (" ", "\t"):
                continue                                   # continuation of a multi-line value
            m = re.match(r"^([A-Za-z0-9_]+)\s*[:=]\s*(.*?)\s*$", line)
            if m and current is not None:
                last = m.group(1).lower()
                current[2][last] = (m.group(2), number)
    return sections


def _macro_label(name):
    """_OPENACE_ZRU_FEED_POSITION -> "feed-position macro"."""
    parts = [p for p in name.split("_") if p]
    rest = parts[2:] if len(parts) > 2 and parts[0].upper() == "OPENACE" else parts
    return "%s macro" % "-".join(rest).lower()


def config_check(source, target_src, pcfg, user_cfg, target_link):
    """REL-02 preflight of the user's config against the shipped target file. Prints one finding per
    line, tab-separated: `refuse`, `warn` or `override`, then the message. Always exits 0."""
    sys.path.insert(0, source)
    from openace.binding.config_model import SECTION_KEYS
    shipped = parse_cfg(target_src)
    shipped_by_name = {name.lower(): options for name, _l, options in shipped}
    shipped_macros = {name.split(None, 1)[1].upper(): options for name, _l, options in shipped
                      if name.lower().startswith("gcode_macro ") and name.split(None, 1)[1].upper().startswith("_OPENACE_")}
    skip = {os.path.realpath(target_src), os.path.realpath(target_link)}
    files = []
    for start in (pcfg, user_cfg):
        if os.path.isfile(start):
            for f in included_files(start):
                if f not in files and os.path.realpath(f) not in skip:
                    files.append(f)
    parsed = [(f, parse_cfg(f)) for f in files]
    head_ids = sorted({name.split(None, 1)[1] for name, _l, _o in shipped if name.startswith("openace_head ")} |
                      {name.split(None, 1)[1] for _f, secs in parsed for name, _l, _o in secs
                       if name.startswith("openace_head ") and len(name.split(None, 1)) == 2})

    def where(path, line):
        return "%s line %d" % (os.path.basename(path), line)

    def section_label(name):
        kind, _sep, ident = name.partition(" ")
        if kind == "openace":
            return "openACE"
        if kind == "openace_head":
            return "Head %d" % (head_ids.index(ident) + 1) if ident in head_ids else "head %s" % ident
        if kind == "gcode_macro":
            return _macro_label(ident)
        return "[%s]" % name

    out = []
    for path, sections in parsed:
        for name, line, options in sections:
            kind = name.split()[0].lower()
            if kind == "openace" and os.path.basename(path) != os.path.basename(user_cfg):
                out.append(("refuse", "%s: an [openace] section already exists in %s; move its settings "
                                      "into openace.cfg or remove it" % (where(path, line), path)))
                continue
            macro = name.split(None, 1)[1].upper() if kind == "gcode_macro" and len(name.split()) == 2 else None
            if macro in shipped_macros:
                declared = {o for o in shipped_macros[macro] if o.startswith("variable_")}
                for option, (value, oline) in sorted(options.items(), key=lambda kv: kv[1][1]):
                    if option == "gcode":
                        out.append(("refuse", "%s: [%s] redefines gcode:, so the shipped %s would never run. "
                                              "Keep only the variable_ lines you changed, or remove the "
                                              "section." % (where(path, oline), name, _macro_label(macro)[:-6])))
                    elif option.startswith("variable_") and option not in declared:
                        out.append(("refuse", "%s: the %s has no setting %s any more; remove the line."
                                              % (where(path, oline), _macro_label(macro), option[len("variable_"):])))
                    elif option.startswith("variable_"):
                        shipped_value = shipped_macros[macro][option][0]
                        out.append(("override", "%s: %s = %s (shipped %s)" % (
                            _macro_label(macro), option[len("variable_"):], value, shipped_value)))
                continue
            if not kind.startswith("openace"):
                continue
            if not options:
                out.append(("warn", "%s: an empty [%s] section stops Klipper from starting; remove it"
                                    % (where(path, line), name)))
                continue
            known = SECTION_KEYS.get(kind, ())
            base = shipped_by_name.get(name.lower(), {})
            for option, (value, oline) in sorted(options.items(), key=lambda kv: kv[1][1]):
                if option not in known:
                    out.append(("warn", "%s: warning: %s setting %s is not used by this version; openACE "
                                        "will ignore it. You can remove the line."
                                        % (where(path, oline), section_label(name), option)))
                    continue
                shipped_value = base.get(option, (None,))[0]
                out.append(("override", "%s: %s = %s (%s)" % (
                    section_label(name), option, value,
                    "shipped %s" % shipped_value if shipped_value is not None else "shipped: not set")))
    for kind, message in out:
        print("%s\t%s" % (kind, message))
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
    if cmd == "block-body":
        return block_body(argv[2], argv[3])
    if cmd == "config-check":
        return config_check(argv[2], argv[3], argv[4], argv[5], argv[6])
    if cmd == "write-text":
        with open(argv[2], "w") as f:
            f.write(argv[3] + "\n")
        print(sha256_text(argv[3] + "\n"))
        return 0
    print("unknown helper command %r" % cmd, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
