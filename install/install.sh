#!/usr/bin/env bash
# openACE additive installer.
#
#   * The openace PACKAGE is symlinked to <KLIPPER_DIR>/klippy/openace. That directory is sys.path[0] for
#     klippy.py, so `import openace` resolves on both printers without touching site-packages - which
#     matters because the U1 runs Klipper on the system interpreter with no venv at all.
#   * Every destination is computed and every conflict is checked BEFORE anything is written (preflight).
#   * Each change is recorded in a manifest with a sha256 of what was installed and what was there before,
#     so uninstall.sh removes only what is still openACE's.
#   * If a later step fails, this run rolls back everything it already wrote.
#   * No sudo, no vendor files touched, and no path is ever interpolated into a command string: paths are
#     passed as arguments to helper programs.
#
# Usage: install.sh --printer <zr_ultra|u1> [--root DIR] [--dry-run] [--source DIR]
set -Eeuo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SOURCE="$(cd "$HERE/.." && pwd)"
HELPER="$HERE/openace_install_helper.py"
ROOT=""; DRY=0; PRINTER=""; FAIL_AFTER=""
while [ $# -gt 0 ]; do
  case "$1" in
    --printer) PRINTER="$2"; shift 2;;
    --root) ROOT="$2"; shift 2;;
    --source) SOURCE="$(cd "$2" && pwd)"; shift 2;;
    --dry-run) DRY=1; shift;;
    --fail-after) FAIL_AFTER="$2"; shift 2;;   # test hook: abort after this step to exercise rollback
    *) echo "unknown argument: $1" >&2; exit 2;;
  esac
done
[ -n "$PRINTER" ] || { echo "--printer is required (zr_ultra|u1)" >&2; exit 2; }
PROFILE="$HERE/profiles/$PRINTER.env"
[ -f "$PROFILE" ] || { echo "no profile for printer '$PRINTER'" >&2; exit 2; }
# shellcheck disable=SC1090
. "$PROFILE"
# The printer's own view of the config directory, without the test --root prefix: what openACE writes
# INTO a config file must be the path Klipper will read, not the path this script is touching.
CONFIG_DIR_ON_PRINTER="$CONFIG_DIR"
KLIPPER_DIR="$ROOT$KLIPPER_DIR"; CONFIG_DIR="$ROOT$CONFIG_DIR"
[ -z "${MOONRAKER_CONF:-}" ] || MOONRAKER_CONF="$ROOT$MOONRAKER_CONF"
KLIPPY="$KLIPPER_DIR/klippy"
EXTRAS="$KLIPPY/extras"
PY="$ROOT$KLIPPER_PYTHON"
MANIFEST="$CONFIG_DIR/openace-install.manifest"
PCFG="$CONFIG_DIR/$PRINTER_CFG"
TAB="$(printf '\t')"
log() { echo "openace-install: $*"; }
ARMED=0   # set to 1 once the rollback journal/trap exist; fail() must roll back from that point on
fail() { echo "openace-install: $*" >&2; [ "$ARMED" = 1 ] && rollback; exit 1; }
helper() { python3 "$HELPER" "$@"; }
drop() { command rm -f -- "$@"; }

[ "${VERIFIED:-0}" = 1 ] || log "WARNING: profile '$PRINTER' is not verified on hardware; paths may be wrong"

# =========================================================== preflight: decide everything, write nothing
[ -d "$KLIPPY" ] && [ -w "$KLIPPY" ] || fail "precondition failed: $KLIPPY is not a writable directory"
[ -d "$EXTRAS" ] && [ -w "$EXTRAS" ] || fail "precondition failed: $EXTRAS is not a writable directory"
[ -x "$PY" ] || fail "precondition failed: KLIPPER_PYTHON $PY not executable"
PYVER="$("$PY" -c 'import sys;print("%d.%d"%sys.version_info[:2])')"
case "$PYVER" in 3.8|3.9|3.10|3.11) ;; *) fail "precondition failed: Klipper's Python $PYVER unsupported (need 3.8-3.11)";; esac
[ -f "$EXTRAS/save_variables.py" ] || fail "precondition failed: Klipper lacks save_variables.py"
[ -d "$CONFIG_DIR" ] && [ -w "$CONFIG_DIR" ] || fail "precondition failed: $CONFIG_DIR not writable"
[ -f "$PCFG" ] || fail "precondition failed: $PCFG missing"
command -v python3 >/dev/null 2>&1 || fail "precondition failed: python3 (used by the installer helper) not found"
# The package goes next to klippy.py, which is sys.path[0] for klippy: no site-packages, no venv needed.
PKG_LINK="$KLIPPY/openace"
PKG_SOURCE="$SOURCE/openace"
[ -d "$PKG_SOURCE" ] || fail "precondition failed: $PKG_SOURCE is not a directory; is --source the repo root?"
if [ -e "$PKG_LINK" ] || [ -L "$PKG_LINK" ]; then
  [ -L "$PKG_LINK" ] || fail "precondition failed: $PKG_LINK exists and is not a symlink; refusing to replace it"
  [ "$(readlink "$PKG_LINK")" = "$PKG_SOURCE" ] || fail "precondition failed: $PKG_LINK is a symlink to $(readlink "$PKG_LINK"), not to this checkout"
fi
EXTRA_FILES=()
for f in "$SOURCE"/klipper/extras/openace*.py; do
  dest="$EXTRAS/$(basename "$f")"
  if [ -e "$dest" ] || [ -L "$dest" ]; then
    [ -L "$dest" ] || fail "precondition failed: $dest exists and is not a symlink; refusing to replace it"
    target="$(readlink "$dest")"
    [ "$target" = "$f" ] || fail "precondition failed: $dest is a symlink to $target, not to this checkout"
  fi
  EXTRA_FILES+=("$f")
done
# Sections must be searched in printer.cfg AND in every file it includes.
NEED_SAVE_VARIABLES=1
SAVE_VARS_FILE=""
if OWNER="$(helper has-section save_variables "$PCFG")"; then
  NEED_SAVE_VARIABLES=0
  log "[save_variables] already configured in $OWNER; leaving it alone"
  # openACE will share that file with whatever already lives in it (vendor state on the ZR-Ultra), and
  # SAVE_VARIABLE rewrites the whole file, so keep a copy of it before touching anything.
  if SAVE_VARS_FILE="$(helper get-option save_variables filename "$PCFG")"; then
    SAVE_VARS_FILE="$ROOT$SAVE_VARS_FILE"
    SAVE_VARS_DIR="$(dirname "$SAVE_VARS_FILE")"
    [ -d "$SAVE_VARS_DIR" ] && [ -w "$SAVE_VARS_DIR" ] || fail "precondition failed: the [save_variables] file's directory $SAVE_VARS_DIR is not writable, so openACE could never save state"
    if [ -e "$SAVE_VARS_FILE" ]; then
      [ -w "$SAVE_VARS_FILE" ] || fail "precondition failed: the [save_variables] file $SAVE_VARS_FILE is not writable"
    else
      log "note: [save_variables] filename $SAVE_VARS_FILE does not exist yet; nothing to back up"
      SAVE_VARS_FILE=""
    fi
  else
    SAVE_VARS_FILE=""
    log "WARNING: [save_variables] has no filename option; openACE cannot back up the variables file"
  fi
fi
if OWNER="$(helper has-section openace "$PCFG")"; then
  if [ "$(basename "$OWNER")" != "openace.cfg" ]; then
    fail "precondition failed: an [openace] section already exists in $OWNER; remove it or install by hand"
  fi
fi
NEED_INCLUDE=1
grep -q '^\[include openace.cfg\]' "$PCFG" && NEED_INCLUDE=0
NEED_TEMPLATE=1
[ -f "$CONFIG_DIR/openace.cfg" ] && NEED_TEMPLATE=0
NEED_MOONRAKER=0
if [ -n "${MOONRAKER_CONF:-}" ] && [ -f "$MOONRAKER_CONF" ] && ! grep -q '^\[update_manager openace\]' "$MOONRAKER_CONF"; then
  NEED_MOONRAKER=1
fi
log "Klipper Python $PYVER at $PY; package link $PKG_LINK -> $PKG_SOURCE"
if [ "$DRY" = 1 ]; then
  log "(dry-run) symlink $PKG_LINK -> $PKG_SOURCE"
  for f in "${EXTRA_FILES[@]}"; do log "(dry-run) symlink $EXTRAS/$(basename "$f") -> $f"; done
  [ -n "$SAVE_VARS_FILE" ] && log "(dry-run) copy $SAVE_VARS_FILE to $CONFIG_DIR/openace-save-variables-backup-<stamp>"
  [ "$NEED_SAVE_VARIABLES" = 1 ] && log "(dry-run) append [save_variables] filename: $CONFIG_DIR_ON_PRINTER/openace-variables.cfg to $PCFG"
  [ "$NEED_INCLUDE" = 1 ] && log "(dry-run) append [include openace.cfg] block to $PCFG"
  [ "$NEED_TEMPLATE" = 1 ] && log "(dry-run) copy $SOURCE/$TEMPLATE to $CONFIG_DIR/openace.cfg"
  [ "$NEED_MOONRAKER" = 1 ] && log "(dry-run) append [update_manager openace] block to $MOONRAKER_CONF"
  log "(dry-run) nothing was written"
  exit 0
fi

# =========================================================== apply, with a per-run rollback journal
JOURNAL="$(mktemp)"
MANIFEST_BEFORE="$(mktemp)"
MANIFEST_EXISTED_BEFORE=0
if [ -f "$MANIFEST" ]; then cp "$MANIFEST" "$MANIFEST_BEFORE"; MANIFEST_EXISTED_BEFORE=1; else : > "$MANIFEST_BEFORE"; fi
INSTALL_PID=$$          # the ONE process allowed to actually roll back (see rollback() below)
ROLLED_BACK=0           # guards a second rollback within that process (e.g. ERR firing again while rolling back)
rollback() {
  # With errtrace (-E) the ERR trap is ALSO inherited by the subshell that runs a failing command
  # substitution (e.g. `sha="$(helper ...)"` in append_block) -- a separate process from the parent, with
  # its own $BASHPID. Rolling back there would be wrong even if it were harmless: cleanup belongs to the
  # one process that owns $JOURNAL/$MANIFEST, not to a throwaway subshell. So a subshell's trap does
  # nothing and returns non-zero; `set -e` (inherited into the subshell too) then terminates IT with the
  # original failure, which propagates to the parent's own failing command (the `sha=` assignment) and
  # re-fires this trap there -- in $INSTALL_PID, where the real rollback runs, exactly once.
  [ "$BASHPID" = "$INSTALL_PID" ] || return 1
  [ "$ROLLED_BACK" = 1 ] && return 0
  ROLLED_BACK=1
  trap - ERR   # the parent owns this rollback now; don't re-enter it if a command below also fails
  echo "openace-install: rolling back this run" >&2
  local kind a b
  while IFS="$TAB" read -r kind a b; do
    case "$kind" in
      drop) drop "$a";;
      restore) cp "$b" "$a"; drop "$b";;
    esac
  done < <(tac "$JOURNAL")
  if [ "$MANIFEST_EXISTED_BEFORE" = 1 ]; then cp "$MANIFEST_BEFORE" "$MANIFEST"; else drop "$MANIFEST"; fi
  drop "$JOURNAL" "$MANIFEST_BEFORE"
  exit 1
}
trap 'rollback' ERR
ARMED=1
note() { printf '%s\t%s\t%s\n' "$1" "$2" "${3:-}" >> "$JOURNAL"; }
record() { printf '%s\t%s\t%s\t%s\n' "$1" "$2" "$3" "$4" >> "$MANIFEST"; }
checkpoint() {   # returns non-zero so the ERR trap rolls this run back, exactly as a real failure would
  if [ "$FAIL_AFTER" = "$1" ]; then echo "openace-install: test hook: aborting after step '$1'" >&2; return 1; fi
}

touch "$MANIFEST"

# --- back up the shared variables file FIRST: from here on openACE may rewrite it in place
if [ -n "$SAVE_VARS_FILE" ]; then
  SV_STAMP="$(date +%Y%m%d_%H%M%S)"
  SV_BACKUP="$CONFIG_DIR/openace-save-variables-backup-$SV_STAMP"
  if ! ls "$CONFIG_DIR"/openace-save-variables-backup-* >/dev/null 2>&1; then
    cp "$SAVE_VARS_FILE" "$SV_BACKUP"
    note drop "$SV_BACKUP"
    record savevars "$SAVE_VARS_FILE" "$(helper sha256-file "$SV_BACKUP")" "$SV_BACKUP"
    log "copied $SAVE_VARS_FILE to $SV_BACKUP"
  fi
fi
checkpoint savevars

# --- the package link, so `import openace` works from klippy.py's own directory
if [ ! -L "$PKG_LINK" ]; then
  note drop "$PKG_LINK"
  ln -sfn "$PKG_SOURCE" "$PKG_LINK"
  record package "$PKG_LINK" "$(helper sha256-text "$PKG_SOURCE")" absent
  log "linked $PKG_LINK"
fi
checkpoint package

# --- extras symlinks
for f in "${EXTRA_FILES[@]}"; do
  dest="$EXTRAS/$(basename "$f")"
  if [ -L "$dest" ] && [ "$(readlink "$dest")" = "$f" ]; then continue; fi
  note drop "$dest"
  ln -sfn "$f" "$dest"
  record symlink "$dest" "$(helper sha256-text "$f")" absent
  log "linked $dest"
done
checkpoint symlinks

# --- printer.cfg: back up once, then append delimited blocks
if [ "$NEED_SAVE_VARIABLES" = 1 ] || [ "$NEED_INCLUDE" = 1 ]; then
  if ! ls "$PCFG".openace-backup-* >/dev/null 2>&1; then
    STAMP="$(date +%Y%m%d_%H%M%S)"
    cp "$PCFG" "$PCFG.openace-backup-$STAMP"
    note drop "$PCFG.openace-backup-$STAMP"
    record backup "$PCFG" "$(helper sha256-file "$PCFG")" "$PCFG.openace-backup-$STAMP"
    log "backed up $PCFG"
  fi
fi
append_block() {   # append_block <file> <tag> <body line...>
  local file="$1" tag="$2"; shift 2
  local body undo sha
  body="$(mktemp)"; printf '%s\n' "$@" > "$body"
  undo="$(mktemp)"; cp "$file" "$undo"
  note restore "$file" "$undo"
  sha="$(helper append-block "$file" "$tag" "$body")"
  drop "$body"
  record append "$file" "$sha" "$tag"
  log "added the openACE $tag block to $file"
}
if [ "$NEED_SAVE_VARIABLES" = 1 ]; then
  append_block "$PCFG" save_variables "[save_variables]" "filename: $CONFIG_DIR_ON_PRINTER/openace-variables.cfg"
fi
checkpoint save_variables
if [ "$NEED_INCLUDE" = 1 ]; then
  append_block "$PCFG" include "[include openace.cfg]"
fi
checkpoint include
if [ "$NEED_TEMPLATE" = 1 ]; then
  note drop "$CONFIG_DIR/openace.cfg"
  cp "$SOURCE/$TEMPLATE" "$CONFIG_DIR/openace.cfg"
  record template "$CONFIG_DIR/openace.cfg" "$(helper sha256-file "$CONFIG_DIR/openace.cfg")" absent
  log "installed $CONFIG_DIR/openace.cfg"
fi
checkpoint template
if [ "$NEED_MOONRAKER" = 1 ]; then
  ORIGIN="$(git -C "$SOURCE" remote get-url origin 2>/dev/null || echo unknown)"
  append_block "$MOONRAKER_CONF" update_manager "[update_manager openace]" "type: git_repo" \
               "path: $SOURCE" "origin: $ORIGIN" "managed_services: klipper"
fi
checkpoint moonraker

# --- prove the import actually works under the interpreter Klipper will use. sys.path[0] for `python -c`
# --- is the working directory, which is exactly how klippy.py sees its own directory.
IMPORTED="$(cd "$KLIPPY" && "$PY" -c 'import openace, os, sys; sys.stdout.write(os.path.realpath(openace.__file__))')" \
  || fail "the openace package is not importable by $PY from $KLIPPY"
case "$IMPORTED" in
  "$(cd "$PKG_SOURCE" && pwd -P)"/*) log "verified: $PY imports openace from $IMPORTED" ;;
  *) fail "verification failed: $PY imported openace from $IMPORTED, not from $PKG_SOURCE" ;;
esac

trap - ERR
drop "$JOURNAL" "$MANIFEST_BEFORE"
log "done. Restart Klipper to load openACE: sudo systemctl restart $KLIPPER_SERVICE"
