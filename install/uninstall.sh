#!/usr/bin/env bash
# Reverse exactly what install.sh recorded, and nothing else.
#
# Each manifest line is "<kind>\t<path>\t<sha256>\t<extra>". A destination is removed only when what is
# there now still matches the fingerprint recorded at install time; anything changed afterwards is
# reported and left alone. A recorded link that is already gone (the one-time hand conversion removes
# an older install's links) is done, not kept. openace.cfg and the variables file are user data and
# always stay. The helper runs under Klipper's own interpreter, as in install.sh.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
HELPER="$HERE/openace_install_helper.py"
ROOT=""; PRINTER=""
while [ $# -gt 0 ]; do
  case "$1" in
    --printer) PRINTER="$2"; shift 2;;
    --root) ROOT="$2"; shift 2;;
    *) echo "unknown argument: $1" >&2; exit 2;;
  esac
done
[ -n "$PRINTER" ] || { echo "--printer is required" >&2; exit 2; }
# shellcheck disable=SC1090
. "$HERE/profiles/$PRINTER.env"
CONFIG_DIR="$ROOT$CONFIG_DIR"
PY="$ROOT$KLIPPER_PYTHON"
[ -x "$PY" ] || { echo "KLIPPER_PYTHON $PY not executable" >&2; exit 1; }
MANIFEST="$CONFIG_DIR/openace-install.manifest"
TAB="$(printf '\t')"
[ -f "$MANIFEST" ] || { echo "no manifest at $MANIFEST; nothing to undo" >&2; exit 1; }
KEPT=0
log() { echo "openace-uninstall: $*"; }
keep() { echo "openace-uninstall: kept $*" >&2; KEPT=1; }
drop() { command rm -f -- "$@"; }
while IFS="$TAB" read -r kind path sha extra; do
  [ -n "${kind:-}" ] || continue
  case "$kind" in
    package|symlink|target)
      if [ ! -e "$path" ] && [ ! -L "$path" ]; then log "$path was already removed"; continue; fi
      if [ ! -L "$path" ]; then keep "$path (not a symlink any more)"; continue; fi
      if [ "$("$PY" "$HELPER" sha256-text "$(readlink "$path")")" != "$sha" ]; then keep "$path (points somewhere else)"; continue; fi
      drop "$path"; log "removed $path";;
    append)
      if "$PY" "$HELPER" remove-block "$path" "$extra" "$sha"; then log "removed the openACE $extra block from $path"; else keep "the $extra block in $path"; fi;;
    backup)
      log "left the pre-install backup $extra in place";;
    savevars)
      log "left the pre-install copy of $path at $extra (restore it by hand if openACE damaged the file)";;
    template)
      log "left $path in place (your configuration)";;
    *) keep "unknown manifest entry '$kind'";;
  esac
done < <(tac "$MANIFEST")
drop "$MANIFEST"
if [ "$KEPT" = 1 ]; then
  log "finished with items left in place (listed above); openace.cfg and openace-variables.cfg always stay"
else
  log "done (openace.cfg and openace-variables.cfg were left in place)"
fi
