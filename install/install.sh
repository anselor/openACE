#!/usr/bin/env bash
# openACE additive installer.
#
#   * ONE link goes into Klipper: <KLIPPER_DIR>/klippy/extras/openace.py -> the checkout. openace.py
#     resolves that link (realpath), loads every sibling module from the checkout and puts the checkout
#     root on sys.path, so `import openace` works on both printers without site-packages or a package
#     link - which matters because the U1 runs Klipper on the system interpreter with no venv at all.
#   * The shipped target config is LINKED as <config>/openace-target.cfg, so a pull updates it; the
#     user's <config>/openace.cfg is created once from a template with no settings and never touched.
#     printer.cfg includes the target file first, then openace.cfg, so a line there overrides one
#     shipped value (REL-02, docs/design/2026-12-02-installer-config-upgrade.md).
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
USER_TEMPLATE="config/openace-user.cfg"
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
helper() { "$PY" "$HELPER" "$@"; }   # Klipper's own interpreter: no separate python3 needed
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
PKG_SOURCE="$SOURCE/openace"
[ -d "$PKG_SOURCE" ] || fail "precondition failed: $PKG_SOURCE is not a directory; is --source the repo root?"
# The one extras link. Klipper loads only extras/openace.py; every other module is found through it.
EXTRA_SRC="$SOURCE/klipper/extras/openace.py"
EXTRA_LINK="$EXTRAS/openace.py"
[ -f "$EXTRA_SRC" ] || fail "precondition failed: $EXTRA_SRC missing; is --source the repo root?"
NEED_EXTRA=1
if [ -e "$EXTRA_LINK" ] || [ -L "$EXTRA_LINK" ]; then
  [ -L "$EXTRA_LINK" ] || fail "precondition failed: $EXTRA_LINK exists and is not a symlink; refusing to replace it"
  target="$(readlink "$EXTRA_LINK")"
  [ "$target" = "$EXTRA_SRC" ] || fail "precondition failed: $EXTRA_LINK is a symlink to $target, not to this checkout"
  NEED_EXTRA=0
fi
# Links an older install made and this one no longer uses: harmless, but say so (the one-time hand
# conversion removes them; see the README).
for old in "$KLIPPY/openace" "$EXTRAS"/openace_*.py; do
  if [ -L "$old" ]; then log "note: $old is a link from an older openACE install and is no longer used; remove it by hand"; fi
done
# The shipped target file, linked into the config directory.
TARGET_SRC="$SOURCE/$TEMPLATE"
TARGET_LINK="$CONFIG_DIR/openace-target.cfg"
USER_CFG="$CONFIG_DIR/openace.cfg"
[ -f "$TARGET_SRC" ] || fail "precondition failed: $TARGET_SRC missing"
[ -f "$SOURCE/$USER_TEMPLATE" ] || fail "precondition failed: $SOURCE/$USER_TEMPLATE missing"
NEED_TARGET=1
if [ -e "$TARGET_LINK" ] || [ -L "$TARGET_LINK" ]; then
  [ -L "$TARGET_LINK" ] || fail "precondition failed: $TARGET_LINK exists and is not a symlink (openACE links its shipped file there); move it aside"
  target="$(readlink "$TARGET_LINK")"
  [ "$target" = "$TARGET_SRC" ] || fail "precondition failed: $TARGET_LINK is a symlink to $target, not to this checkout"
  NEED_TARGET=0
fi
# The shipped file must be exactly what this checkout committed: an edit (a save from the web editor
# writes through the link) would be lost on the next pull or hide a fix. Changes belong in openace.cfg.
if git -C "$SOURCE" rev-parse --is-inside-work-tree >/dev/null 2>&1; then
  if [ -n "$(git -C "$SOURCE" status --porcelain -- "$TEMPLATE" 2>/dev/null)" ]; then
    fail "precondition failed: $TARGET_SRC has local changes; openACE's shipped file must not be edited. Move your change into openace.cfg (a section with just the line you change), then restore the file with: git -C $SOURCE checkout -- $TEMPLATE"
  fi
fi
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
# printer.cfg's openACE include block: the target file first, then the user's file.
INCLUDE_LINES=("[include openace-target.cfg]" "[include openace.cfg]")
WANT_BLOCK="$(printf '%s\n' "${INCLUDE_LINES[@]}")"
NEED_INCLUDE=1
if HAVE_BLOCK="$(helper block-body "$PCFG" include)"; then
  if [ "$HAVE_BLOCK" = "$WANT_BLOCK" ]; then
    NEED_INCLUDE=0
  else
    fail "precondition failed: printer.cfg's openACE include block is not the current one. Replace everything between '# >>> openACE include >>>' and '# <<< openACE include <<<' with these two lines, in this order:
$WANT_BLOCK"
  fi
elif grep -Eq '^\[include openace(-target)?\.cfg\]' "$PCFG"; then
  fail "precondition failed: $PCFG includes openACE's config outside openACE's include block; remove those [include] lines and run the installer again"
fi
NEED_TEMPLATE=1
[ -f "$USER_CFG" ] && NEED_TEMPLATE=0
# The user's config against the shipped file, across every active include (REL-02): a copy of a whole
# shipped macro, or a setting the shipped macro no longer has, is refused; an option this version does
# not use is a warning (openACE ignores it and shows it on the screen); every override is listed.
FINDINGS="$(helper config-check "$SOURCE" "$TARGET_SRC" "$PCFG" "$USER_CFG" "$TARGET_LINK")" \
  || fail "precondition failed: could not check your config against $TARGET_SRC"
REFUSALS=0
OVERRIDES=()
while IFS="$TAB" read -r kind message; do
  case "$kind" in
    "") ;;
    refuse) echo "openace-install: $message" >&2; REFUSALS=$((REFUSALS + 1));;
    warn) log "$message";;
    override) OVERRIDES+=("$message");;
  esac
done <<< "$FINDINGS"
[ "$REFUSALS" = 0 ] || fail "precondition failed: $REFUSALS problem(s) in your config (listed above); nothing was written"
report_overrides() {
  if [ -f "$USER_CFG" ]; then
    if [ "${#OVERRIDES[@]}" = 0 ]; then
      log "${1}openace.cfg: yours, left as it is; it overrides no shipped setting"
    else
      log "${1}openace.cfg: yours, left as it is; it overrides ${#OVERRIDES[@]} shipped setting(s):"
      for o in "${OVERRIDES[@]}"; do log "    $o"; done
    fi
  fi
}
NEED_MOONRAKER=0
if [ -n "${MOONRAKER_CONF:-}" ] && [ -f "$MOONRAKER_CONF" ] && ! grep -q '^\[update_manager openace\]' "$MOONRAKER_CONF"; then
  NEED_MOONRAKER=1
fi
log "Klipper Python $PYVER at $PY; checkout $SOURCE"
NEED_SV_COPY=0
if [ -n "$SAVE_VARS_FILE" ] && ! ls "$CONFIG_DIR"/openace-save-variables-backup-* >/dev/null 2>&1; then NEED_SV_COPY=1; fi
if [ "$DRY" = 1 ]; then
  [ "$NEED_EXTRA" = 1 ] && log "(dry-run) link $EXTRA_LINK -> $EXTRA_SRC"
  [ "$NEED_TARGET" = 1 ] && log "(dry-run) link $TARGET_LINK -> $TARGET_SRC"
  [ "$NEED_SV_COPY" = 1 ] && log "(dry-run) copy $SAVE_VARS_FILE to $CONFIG_DIR/openace-save-variables-backup-<stamp>"
  [ "$NEED_SAVE_VARIABLES" = 1 ] && log "(dry-run) append [save_variables] filename: $CONFIG_DIR_ON_PRINTER/openace-variables.cfg to $PCFG"
  [ "$NEED_INCLUDE" = 1 ] && log "(dry-run) append the openACE include block (openace-target.cfg, then openace.cfg) to $PCFG"
  [ "$NEED_TEMPLATE" = 1 ] && log "(dry-run) create $USER_CFG from $SOURCE/$USER_TEMPLATE (no settings)"
  [ "$NEED_MOONRAKER" = 1 ] && log "(dry-run) append [update_manager openace] block to $MOONRAKER_CONF"
  report_overrides "(dry-run) "
  log "(dry-run) nothing was written"
  exit 0
fi
if [ "$NEED_EXTRA$NEED_TARGET$NEED_SV_COPY$NEED_SAVE_VARIABLES$NEED_INCLUDE$NEED_TEMPLATE$NEED_MOONRAKER" = "0000000" ]; then
  report_overrides ""
  log "nothing to do: openACE is installed and up to date with this checkout"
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

# --- the one extras link
if [ "$NEED_EXTRA" = 1 ]; then
  note drop "$EXTRA_LINK"
  ln -sfn "$EXTRA_SRC" "$EXTRA_LINK"
  record symlink "$EXTRA_LINK" "$(helper sha256-text "$EXTRA_SRC")" absent
  log "linked $EXTRA_LINK"
fi
checkpoint symlinks

# --- the shipped target file, linked so a pull updates it
if [ "$NEED_TARGET" = 1 ]; then
  note drop "$TARGET_LINK"
  ln -sfn "$TARGET_SRC" "$TARGET_LINK"
  record target "$TARGET_LINK" "$(helper sha256-text "$TARGET_SRC")" absent
  log "linked $TARGET_LINK (openACE's shipped file: do not edit it; changes go in openace.cfg)"
fi
checkpoint target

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
  append_block "$PCFG" include "${INCLUDE_LINES[@]}"
fi
checkpoint include
if [ "$NEED_TEMPLATE" = 1 ]; then
  note drop "$USER_CFG"
  cp "$SOURCE/$USER_TEMPLATE" "$USER_CFG"
  record template "$USER_CFG" "$(helper sha256-file "$USER_CFG")" absent
  log "created $USER_CFG (your settings; it starts with none)"
fi
report_overrides ""
checkpoint template
if [ "$NEED_MOONRAKER" = 1 ]; then
  ORIGIN="$(git -C "$SOURCE" remote get-url origin 2>/dev/null || echo unknown)"
  append_block "$MOONRAKER_CONF" update_manager "[update_manager openace]" "type: git_repo" \
               "path: $SOURCE" "origin: $ORIGIN" "managed_services: klipper"
fi
checkpoint moonraker

# --- prove the import works under the interpreter Klipper will use, the way extras/openace.py does it:
# --- resolve the link and load the package by its own location (the checkout root is never on sys.path).
IMPORTED="$("$PY" -I -c 'import importlib.util, os, sys
link = sys.argv[1]
package = os.path.join(os.path.realpath(os.path.join(os.path.dirname(os.path.realpath(link)), "..", "..")), "openace")
spec = importlib.util.spec_from_file_location("openace", os.path.join(package, "__init__.py"), submodule_search_locations=[package])
module = importlib.util.module_from_spec(spec)
sys.modules["openace"] = module
spec.loader.exec_module(module)
import openace.binding.config_model
sys.stdout.write(os.path.realpath(openace.__file__))' "$EXTRA_LINK")" \
  || fail "the openace package is not importable by $PY through $EXTRA_LINK"
case "$IMPORTED" in
  "$(cd "$PKG_SOURCE" && pwd -P)"/*) log "verified: $PY imports openace from $IMPORTED" ;;
  *) fail "verification failed: $PY imported openace from $IMPORTED, not from $PKG_SOURCE" ;;
esac

trap - ERR
drop "$JOURNAL" "$MANIFEST_BEFORE"
log "done. Restart Klipper to load openACE: sudo systemctl restart $KLIPPER_SERVICE"
