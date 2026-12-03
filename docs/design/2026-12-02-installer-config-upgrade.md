# REL-02: getting new target config to existing installs

Status: proposed (spec only, no code). R1. Revision 4 folds in the rel02-review findings, the
owner's answers of 2026-12-02, and the lead's WM+ inversion, which replaces the earlier runtime
WM+ default (see "openACE and WM+").

## The gap

`install.sh` copies the target file (`config/openace-zr_ultra.cfg`) to the printer's `openace.cfg`
only when `openace.cfg` is absent (`install/install.sh:112-113`, copy at `:234-239`). From then on
that copy is the user's file: uninstall always leaves it (`install/uninstall.sh:42-43`). Nothing ever
brings a later version of the target file to it. Three kinds of content are lost on an upgrade:

1. **Target option values.** `hold_resume_commands: WMP_RECOVERY_RETRY_TOOL`
   (`config/openace-zr_ultra.cfg:16-18`, RB-14). It is read raw from the config section
   (`klipper/extras/openace.py:5727-5732`) with an empty default, so an old `openace.cfg` silently
   disables the screen's retry release during a start-up hold. This spec does not ship that value
   at all: it moves to a hook the screen defines (see "openACE and WM+").
2. **openACE's own macros.** `_OPENACE_ZRU_PARK`, `_PURGE`, `_EXTRUDE`, `_RETRACT`, `_HOME`,
   `_FEED_POSITION` live in the same file (`config/openace-zr_ultra.cfg:84-299`). This is the worse
   case: PURGE-01's front-to-back lane logic (`:97-137`) never reaches an old install. The target
   still writes `lane_y` into the macro (`klipper/extras/openace_printer_zr_ultra.py:227-231`), but the
   old macro body ignores it and keeps the old moves. A missing macro is caught (`preflight_load`,
   `klipper/extras/openace_printer_base.py:1354,1386`); an outdated one is not.
3. **Head sections and `printer_adapter`** (`config/openace-zr_ultra.cfg:6,39-60`). These change rarely,
   but they are the same file with the same problem.

Most of the remaining `[openace]` keys in that file only restate core defaults: `standby_temp: 0`,
`max_virtual_tools: 32`, `own_tool_commands: auto`, `stock_temp_policy: standard`,
`temp_tolerance: 10` and `inventory_publication: auto` (`config/openace-zr_ultra.cfg:5-15` against
`openace/binding/config_model.py:29-48` and `openace/interfaces/defaults.py:64`). Once copied, they
fix those values on the printer: a later change to a core default would never reach it either.

A second, related gap sits on the code side. The extras are linked one file at a time
(`install.sh:73-81,194-202`). `_HERE` is `dirname(abspath(__file__))` (`openace.py:19`), which is the
vendor's `extras/` directory, not the checkout. `_load_sibling` (`openace.py:96`) and
`_discover_adapters` (`openace.py:108`) look there, and so do the per-target loaders
(`openace_adapter_zr_ultra.py:129`, `openace_printer_zr_ultra.py:76`). A Moonraker pull that adds a
new `openace_*.py` therefore leaves the code unable to find it until `install.sh` runs again.

## Q1. Should target defaults live in the cfg at all?

**Recommendation: no user-owned file holds anything openACE ships. Remove the merge problem rather
than build a merge.** Split what is now one copied file into two:

| File in the config dir | Owner | Contents | On upgrade |
|---|---|---|---|
| `openace-target.cfg` | openACE: a **symlink** into the checkout (`config/openace-zr_ultra.cfg`), like the extras | only what Klipper itself must parse: `[openace] printer_adapter`, the `[openace_head]` sections, openACE's `[gcode_macro _OPENACE_ZRU_*]` sections | follows `git pull`; nothing to merge |
| `openace.cfg` | the user | created once from a short generic template: comments only, no keys | never touched |

The include block that the installer already owns in `printer.cfg` (`install.sh:230-232`) includes
both files, the target file first:

```
# >>> openACE include >>>
[include openace-target.cfg]
[include openace.cfg]
# <<< openACE include <<<
```

Klipper's config reader runs with `strict=False` and applies sections in include order, so a later
file overrides individual options of an earlier section (`klippy/configfile.py:249-251,272-273` in
the vendor Klipper, `Wondermaker_plus/analysis/fw_1.1.13_payload/root/home/t13dp/klipper/`). A user
who needs `variable_load_mm: 95` or a head's `capture_mm` writes only that section header and that
one line in `openace.cfg`. The shipped macro body still applies.

**Editing the shipped file is caught, not prevented.** A symlink is edit-through. The vendor
Moonraker (fw 1.1.13, `moonraker/components/file_manager/file_manager.py`) saves an upload over a
link by resolving it to its real path and moving the temp file onto that path (`:979-982`). An
existing read-only destination is only logged (`:885-892`). So a save from the Fluidd or Mainsail
editor replaces the checkout's file, and the symlink stays. A `chmod a-w` would not stop that,
because a rename ignores the file's mode, and git rewrites changed files as 644 on the next pull
anyway. This spec therefore makes no read-only claim. Three things protect the shipped file
instead:
- The file's first line says it is openACE's file and that changes go in `openace.cfg`. The README
  install section says the same.
- The installer refuses, in preflight, if `git -C <checkout> status --porcelain -- config/` shows the
  shipped file modified. It names the file and says to move the change into `openace.cfg`.
- The runtime macro check (Q2) compares each shipped macro's body against its committed hash, and
  raises an attention on any difference, whatever caused it.
If some other Moonraker version replaced the symlink with a regular file, `openace-target.cfg` would
stop following pulls. The installer's foreign-file refusal names it, and the runtime revision and
hash attentions catch it on the next update that changes a macro.

**Code side: resolve the checkout, not the link.** `_HERE` becomes
`dirname(realpath(__file__))` in `openace.py:19`, and the same change is made in
`openace_adapter_zr_ultra.py:129` and `openace_printer_zr_ultra.py:76`. Klipper itself loads only
`extras/openace.py`: the `[openace_head]`, `[openace_unit]` and `[openace_path]` sections have no
module of their own and are read by `openace.py` (`openace.py:317-323`). Every other module is
loaded through `_load_sibling`. So the installer links only `openace.py` into `extras/`, and a pull
that adds or renames a module needs no install run. The preflight check for foreign files at the
destination (`install.sh:73-81`) then covers only the single `openace.py` link.

The `klippy/openace` package link (`install.sh:64-71,185-191`) is dropped too. With `realpath`,
`_ROOT` (`openace.py:20`) is the checkout root, and `openace.py:21-22` puts it on `sys.path` before
`import openace` (`:24`). Every module imports the package only after that. The installer's import
check (`install.sh:248-255`) changes to load `extras/openace.py`'s resolved path under `$PY` and
check that `openace` resolves inside the checkout.

**No per-target option defaults in Python.** Revision 2 added an `OPTION_DEFAULTS` table in the
adapter, and moved adapter loading ahead of `parse_config` (`openace.py:329-331` against `:345`) to
apply it. Its only entry was `hold_resume_commands`, which is now a screen hook. Nothing else
needs the table, so both the table and the reorder are dropped. Every target default is either a
core default (`config_model.py`) or content of the shipped target file. Keys that only restate
core defaults are deleted from the shipped file. `hold_resume_commands` stays as a plain user
option with an empty default. It becomes a declared, validated field of `OpenACEConfig` instead of
a raw read (`openace.py:5731`).

**Measured settings: the target owns the defaults (owner, 2026-12-02).** `load_mm`, `front_y` and
`capture_mm` stay optional config lines for now. Their defaults belong to the per-printer target,
which means the shipped target file. `openace.cfg` is empty by default:

| Setting | Default lives in (shipped `openace-target.cfg`) | Today |
|---|---|---|
| `load_mm` | `variable_load_mm` of `_OPENACE_ZRU_PURGE` | `config/openace-zr_ultra.cfg:266` |
| `front_y` | `variable_front_y` of `_OPENACE_ZRU_FEED_POSITION` | `config/openace-zr_ultra.cfg:180` |
| `capture_mm` (per head) | the shipped `[openace_head hN]` section, once it has been measured for this printer | unset (0) everywhere: core's 0 = unset (`openace_printer_base.py:404,574`) and a commented line (`config/openace-zr_ultra.cfg:47`) |

Core supplies no printer value for any of the three. A line in `openace.cfg` is only ever an
override, and the installer's dry-run lists every override it finds.

Rejected: a three-way merge of `openace.cfg` (shipped base, shipped new, user copy). It needs the old
shipped text, and the manifest keeps only its sha256 (`install.sh:237`). It also needs conflict UI
on a printer shell, and every future target change becomes an upgrade risk.

## Q2. Detecting user edits; removed and renamed keys

With the split, **nothing is merged**, so no edit detection is needed for content. The remaining
checks run in preflight, before anything is written (the existing rule, `install.sh:54`). The helper
runs under Klipper's interpreter (`$PY`, `install.sh:42,57-59`), not the system `python3` that
`install.sh:49,63` uses today. That way it can import the key lists from the checkout, and the
python3 precondition goes away.

- **The target symlink.** It is refused if the path exists and is not openACE's symlink, by the same
  rule as the extras (`install.sh:73-81`).
- **The include block.** On a fresh install, it is written as above. If `printer.cfg` already has an
  openACE include block that differs from the two-line block, the installer refuses and prints the
  exact block to put in its place. Replacing it is a **manual step**, like the `openace.cfg`
  migration: automating it would be upgrade code before R1.
- **Shadowing, across every active include.** The check walks `printer.cfg` and everything it
  includes, recursively, the way `helper has-section` does
  (`install/openace_install_helper.py:43-78`). The target file itself is skipped. It refuses when
  any of these files:
  - gives a `gcode:` option to a section that the target file defines as an openACE macro. That is
    a full redefinition, and the shipped body would never run.
  - sets a `variable_*` in such a section that the shipped macro no longer declares. Klipper would
    accept it as a new, unused variable, so a renamed or removed tunable would silently do nothing.
  Overriding a variable the shipped macro still declares is allowed. Each refusal names the file,
  the section and the line. This is not migration code: it permanently guards against the
  silent-loss problem this spec exists for.

**Removed and unknown keys never stop Klipper (owner, 2026-12-02).** openACE ignores them and
raises a screen attention naming each one. This has to be built: Klipper refuses to start on any
option that nobody read (`configfile.py:294-313`, the raise at `:309-313`). Today openACE reads only
its known keys (`openace.py:315,317-325`), so a removed key left in a user file stops Klipper after
an upgrade.

Mechanism: openACE reads every option of its own sections. In `openace.py.__init__`, it sweeps
every section from `config.get_prefix_sections("openace")` (`configfile.py:119-121`), not a fixed
list of four prefixes. That covers `[openace]`, `[openace_head]`, `[openace_unit]`, `[openace_path]`
and any `openace_*` type a later version adds. For each section it lists the options with `get_prefix_options("")` (`configfile.py:122-124`, every option of that section). It
calls `get(option)` on each option that is not in the key list. That `get` records the option as
read (`configfile.py:41-42`), so `check_unused_options` passes, and the value is then discarded.
The ignored options are kept as a list of (section, option) pairs. At `klippy:ready` they raise one
attention, using labels: "Head 1 setting `foo` in your openACE config is not used by this version
and was ignored." Each is also logged once with its section name. The value is never parsed, so a
malformed stale value cannot raise either. This read covers the Moonraker path, because it runs on
every start.

**Limit: empty sections.** An empty `openace_*` section still halts Klipper with "Section '...' is
not a valid config section" (`configfile.py:302-308`). Klipper counts a section as valid only if
one of its options was read or it is a loaded object, and an empty section has no option to read.
A section of a removed type that still has options does **not** halt. The sweep reads its options,
which makes the section valid. Klipper's `load_object` returns quietly when no module of that name
exists, because the section loop passes a default (`klippy.py:91-101`). Such a section gets the
ordinary unknown-option attention. (The review assumed that a removed type also halts. The vendor
code above says it does not, as long as the section has an option.) openACE cannot prevent the
empty-section halt. The installer's unknown-key warning also lists empty `openace_*` sections, so
an install run reports them. After a Moonraker-only update, Klipper's own message names the section.

Out of scope: options in macro sections. Klipper's `gcode_macro` reads every `variable_*` itself, so
those options never stop Klipper. A `variable_*` that the shipped macro no longer declares is found
by the installer's shadowing check above, and by the runtime macro check below.

The installer reports the same unknown keys as **warnings**, not refusals, naming the key, the file
and the line, in dry-run and in a real run. `MAIN_KEYS`, `HEAD_KEYS` and `UNIT_KEYS`
(`openace.py:68-85`) move into `openace/binding/config_model.py` so that the helper can import them
without klippy.

**Renamed keys: release notes only (owner, 2026-12-02).** There is no rename table, before or after
R1. A renamed key is an unknown key: it is ignored with an attention, and the release notes give
the new name.

**Paths that skip the installer: a runtime macro check.** The `[update_manager openace]` block
(`install.sh:241-245`) pulls the repo and restarts Klipper without running `install.sh`. With the
split and the `realpath` change, shipped content and new modules both follow the pull. The
preflight checks above do not run on that path, though. A full-copy macro left in some user file
would still shadow the shipped one. So each shipped macro declares `variable_openace_rev: <n>`. The
target's Python declares, for each macro, the expected revision and the sha256 of its committed
`gcode` body, as Klipper's config reader returns it. At `klippy:ready`, and again in
`preflight_load` (`openace_printer_base.py:1354`, beside the missing-macro check at `:1386`), the
target compares both against the loaded macro (its `variables` and the `gcode` value in the
`configfile` settings). A mismatch of either, including a missing `openace_rev`, raises an
**attention**, never a halt and never a refused load. The attention reads, for example, "The park macro in your config is
older than this openACE (revision 3, expected 5). A copy in openace.cfg may be replacing the shipped
one." A body that differs at the same revision reads: "The park macro in your config differs from
the one this openACE ships; it may have been edited." Each is raised once per macro per restart.
`<n>` and the hash are updated by hand whenever a macro body changes, and a test enforces this (see
the test plan). The same check compares each
`variable_*` in a shipped macro section against the variables the target expects for that macro.
An unexpected one raises the same kind of attention ("The purge macro setting `purge_speed` in your
config is not used by this version").

**Where the comparison lives (GEN-04).** The owner decided on 2026-11-29 (GEN-04,
`tests/architecture/test_no_macro_fingerprinting.py`) that printer target and adapter files never
recognise macro text by hash. This check is different in purpose, because it compares openACE's OWN
shipped macros with this version's committed hashes. It still follows the rule. The comparison lives
in the printer-agnostic `openace/binding/shipped_macros.py`. The target only declares, as data, which
macros it ships, with their revisions, hashes and variables (`SHIPPED_MACROS`, `MACRO_LABELS`). The
comparison applies only to openACE-owned macros (`_OPENACE_*`). It skips any other name, so it can
never become a fingerprint of another package's macros.

## Q3. ZR-Ultra with WM+ and zero unit sections

Nothing changes for units. Units are registered by command and screen and kept in
`save_variables` `openace_state` (`openace.py:66`; `config/openace-zr_ultra.cfg:67-71`). The
installer never writes a unit section, and the user template contains none. Install and upgrade
touch the variables file only to back it up once (`install.sh:172-182`). A fresh install has a
shipped target file, an empty `openace.cfg` and zero units, which matches the zero-config rule.

WM+ never installs openACE, and its cleanup skips every file named `*openace*` (as WM+ reports:
`tools/printer_cleanup.py:131` in its tree, not verified from this checkout). After this change, no shipped openACE file names WM+ at all (see
"openACE and WM+"). With WM+ absent, no resume macro is marked and no pre-home hook exists, so
both extension points do nothing.

Two existing installer checks must learn about the second file:

- `install.sh:105-108` refuses an `[openace]` section in any file whose basename is not
  `openace.cfg`. It must accept `openace-target.cfg` as well.
- `install.sh:111` treats a lone `[include openace.cfg]` line as "included". It must check for the
  two-line block instead.

Known hazard, unchanged by this design: the vendor wizard can revert `printer.cfg`, which drops the
include block. The next run of the installer re-adds it.

**Pre-R1 installs (the owner's ZR-Ultra; owner decision, 2026-12-02).** The current `openace.cfg`
there is a full copy of the old target file, and its include block is the old one-line block. The
installer refuses to run until both are converted by hand. There is no conversion code. The owner
does the conversion at the int-2 deploy, following hardware step 3 below.

## openACE and WM+ (joint)

**Rule (lead, 2026-12-02).** No shipped openACE file names a WM+ command or object: nothing under
`config/`, `klipper/extras/` or `openace/`. A screen extends openACE only through openACE-named hooks
that the screen defines in its own config. Today there are exactly three WM+ names in those trees,
all in `config/openace-zr_ultra.cfg`: `:18`, `:152` and `:155`. All three go. A lint test fails on
`WMP`, `wmp_` or `wm_material` anywhere under `config/`, `klipper/extras/` or `openace/`. The only
exemption is `tests/fixtures/`, where test doubles of a screen may use real names. The exemption is
written into the test with its reason.

Why the earlier runtime default was withdrawn: `script_release` (`openace/binding/hold.py:43-58`)
only recognises a single-line script that a screen sends through `gcode/script`. openACE never sends
or calls the resume command itself. So a default of "use the command only if it is registered"
guarded nothing. It only put a WM+ name into openACE.

**Hook 1: hold resume, marked by the screen.** A screen marks its own resume macro with a variable:

```
[gcode_macro <SCREEN_RESUME_MACRO>]
variable_openace_hold_resume: True
gcode: ...
```

At `klippy:ready` (`openace.py:512`), openACE collects every `gcode_macro` object whose `variables`
has `openace_hold_resume` equal to `True` (`printer.lookup_objects("gcode_macro")`; the target
already reads macro `variables` this way, `openace_printer_zr_ultra.py:212`). It reads them with
`getattr(obj, "variables", None)`. `lookup_objects("gcode_macro")` also returns the bare
`gcode_macro` module object, which has no `variables` (`klippy.py:82-90`), and that object is
skipped. The macro name is the part after `gcode_macro `, upper-cased, because G-code command names
are upper case. openACE adds these names to the resume names that `script_release` matches,
together with any `hold_resume_commands` the user set, and logs the collected names once.

Collecting at ready is order-safe: every config section is loaded before `klippy:ready` fires, so
the screen's macro can live in any file and be included in any order. The collected name is the
macro's own section name, so **the marked macro's name must be the command the screen actually
sends**. A marked macro that the screen never sends releases nothing. (A `rename_existing` wrapper
would also work, since the matched name is the section name. WM+ chose not to use one; see below.)

**Hook 2: pre-home.** `_OPENACE_ZRU_HOME` replaces the WM+ branch (`config/openace-zr_ultra.cfg:152-156`)
with:

```
{% if 'gcode_macro _OPENACE_PRE_HOME' in printer %}
    _OPENACE_PRE_HOME AXIS={axis}
{% endif %}
```

`_OPENACE_PRE_HOME` runs before the `G28` and outside a print only, because the macro already
refuses inside a print (`:149-151`). The macro comment documents the hook as "a screen or user step
before openACE's X/Y homing". The WM+-call table from revision 2 is gone.

**What WM+ adds (agreed with WM+, 2026-12-02), in its own config files, not in files named
`*openace*`:**

1. **Resume: decided, option (a).** WM+ defines a marked macro `_WMP_OPENACE_HOLD_RESUME`, with
   `variable_openace_hold_resume: True`, whose body calls `WMP_RECOVERY_RETRY_TOOL`.
   `WMP_RECOVERY_RETRY_TOOL` is a Python-registered command in WM+ (`register_command`, WM+
   `.agent-mail/attachments/20261128-r5-openace-rebuild-combined-draft.patch:1660`), so it cannot
   carry the marker itself. During an active hold, the WM+ retry button sends
   `_WMP_OPENACE_HOLD_RESUME`, which is the name openACE collects. Outside a hold, the button sends
   `WMP_RECOVERY_RETRY_TOOL` as it does today. There is no `rename_existing`. This ships with WM+'s
   RB-14 screen work.
2. **`[gcode_macro _OPENACE_PRE_HOME]`**, defined in WM+'s own config, with exactly that name in
   upper case. The `in printer` check in `_OPENACE_ZRU_HOME` compares the object name
   `gcode_macro _OPENACE_PRE_HOME` case-sensitively, so a lower-case section name would never be
   called. The macro runs `_WMP_HOME_Z_BOTTOM` when `wmp_recovery.z_reference_valid` is false:
   exactly the branch removed from openACE.

**Deploy gate.** The REL-02 build, which removes the direct `_WMP_HOME_Z_BOTTOM` call from
`_OPENACE_ZRU_HOME`, ships to the ZR-Ultra only after WM+ confirms that an installed WM+ build
defines `_OPENACE_PRE_HOME`. The check before deploy: the printer's `configfile` settings contain
`gcode_macro _OPENACE_PRE_HOME`. This gate removes the homing regression described below on the
owner's printer. The resume hook has no gate: until WM+'s RB-14 screen work lands, the retry button
gives the plain pause the owner already expects.

**Interim effect, until WM+'s builds have them** (on any WM+ install not covered by the deploy gate):

- **Hold resume.** A Resume from the WM+ screen's retry button during a start-up hold is not
  recognised as a release. It runs as ordinary G-code inside the held start macro, which is what
  RB-14 existed to prevent. The owner already expects a plain pause there. `RESUME` itself is still
  recognised (`hold.py:54`). After WM+'s RB-14 screen work lands, the button sends the marked
  `_WMP_OPENACE_HOLD_RESUME` during a hold, and the release works with no openACE config.
- **Homing.** `_OPENACE_ZRU_HOME` skips WM+'s Z-bottom reference and runs the stock `G28 X Y`
  through the vendor `[homing_override]`. That override runs `z_rise` first (WM+
  `config/stock/printer.cfg:313-315`). When Z is unhomed and the Z endstop is not triggered, `z_rise`
  declares Z=3 and lifts 3 mm blind (`:298-309`). WM+'s notes say its own older "synthetic lift
  fallbacks" now use bottom homing (WM+ `docs/print-mesh-recovery.md:225-227`). They do not say
  whether stock `z_rise` is one of those fallbacks. The 2026-09-27 operator
  note in the macro (`config/openace-zr_ultra.cfg:153-154`) states a preference: with WM+ installed,
  use its real Z reference first, "the way it homes an unhomed tool change". It does not record any
  hazard in the stock path. **Is skipping it safe?** It is exactly what a stock ZR-Ultra without WM+
  does on every X/Y home, and it happens only outside a print. So it is as safe as the stock
  printer, but not proven safer. With WM+ installed, the interim is a regression from the 2026-09-27
  behaviour. For it to happen, the printer must home with Z unhomed (motors off, or after a restart)
  and with the head low over the bed, where a blind 3 mm lift is the stock risk. On the owner's
  printer, the deploy gate above prevents this regression.

## Q4. Idempotence and dry-run

A second run with nothing changed writes nothing, leaves the manifest byte-identical and prints
`nothing to do`. A run after `git pull` also writes nothing: the symlinks already point at the
checkout. The manifest gains one kind, `target` (a symlink, removed by uninstall under the
`symlink` rule, `uninstall.sh:32-35`). `template` stays for `openace.cfg`, which is never removed.

Uninstall treats a manifest link that is already gone as done, not as kept. Today a missing path
falls into "not a symlink any more" and is reported as kept (`uninstall.sh:33`). After the hand
conversion removes the old per-file extras links and the package link, their manifest entries
point at nothing. Uninstall logs "already removed" for each and does not set the kept flag. A path
that exists but is not openACE's symlink is still kept.

Dry-run prints the plan and every finding, in labels a person can read (no ids):

```
openace-install: (dry-run) link openace-target.cfg -> <checkout>/config/openace-zr_ultra.cfg
openace-install: (dry-run) link extras/openace.py -> <checkout>/klipper/extras/openace.py
openace-install: (dry-run) openace.cfg: yours, left as it is; it overrides 2 shipped settings:
openace-install:     purge macro: load_mm = 95 (shipped 100)
openace-install:     Head 1: capture_mm = 42 (shipped: not set)
openace-install: (dry-run) nothing was written
```

A refusal reads the same in dry-run and in a real run, for example:

`openace.cfg line 84: [gcode_macro _OPENACE_ZRU_PARK] redefines gcode:, so the shipped park would
never run. Keep only the variable_ lines you changed, or remove the section.`

A warning does not stop the run:

`openace.cfg line 12: warning: Head 1 setting foo is not used by this version; openACE will ignore
it. You can remove the line.`

## Q5. Test plan

Offline tests in the style of `tests/install/test_install.py`, using `--root` fixtures. These tests
are outside the routine gate directories (see `test_install.py:108-111`), so run them explicitly as
well as `OPENACE_REQUIRE_UPSTREAM_EMULATOR=1 ../../.venv38/bin/python -m pytest -q`.

1. Fresh install: `openace-target.cfg` is a symlink into the source, only `openace.py` is linked
   into `extras/`, there is no `klippy/openace` package link, the import check passes, `openace.cfg` has no keys, and the include block lists target then user.
   This test replaces `test_the_template_ships_automatic_tool_ownership` (`:107-118`), which asserts
   a restated default.
2. Idempotence: a second run writes nothing, and files and manifest are byte-identical.
3. Upgrade: change the shipped file and add a new `openace_*.py` in `--source`, then re-run. Nothing
   is written. A merged read that mimics Klipper (`RawConfigParser(strict=False)`, include order)
   shows the new value, and `_load_sibling` finds the new module through the single link.
4. Overrides survive: `variable_load_mm` and a head `capture_mm` in `openace.cfg` win in the merged
   read, and the file is byte-identical after install.
5. Shadowing: a `gcode:` in an `_OPENACE_ZRU_*` section is refused before any write, in dry-run too,
   whether it is in `openace.cfg` or in another file that `printer.cfg` includes. A `variable_*` that
   the shipped macro no longer declares is refused the same way.
6. Unknown key: the installer warns, naming the key, the file and the line, and the install still
   completes. A key that exists in `config_model` produces no warning.
7. A foreign file at `openace-target.cfg` or `extras/openace.py` is refused (mirrors `:231-243`).
8. An old one-line include block is refused, and the message contains the exact two-line block.
9. Uninstall removes both links and the block, and keeps `openace.cfg`. A manifest whose old
   per-file extras links and package link are already gone finishes with "already removed" for
   each and no "kept" items.
10. Zero units: no `[openace_unit]` anywhere after install, and the variables file sha is unchanged.
11. The helper runs under `--root`'s `KLIPPER_PYTHON`, and the install succeeds when `python3` is
    absent from `PATH`.
12. Hold resume hook (`tests/klipper`): a `gcode_macro` with `variable_openace_hold_resume: True`
    is released as a resume during a hold, with or without parameters. An unmarked macro, or one
    marked `False`, passes through. `hold_resume_commands` set by the user is added to the marked
    names. With neither, only `RESUME` releases. One log line lists the names.
    `test_start_hold.py:466` uses a fixture macro name, not the WM+ name, under `tests/fixtures/`.
13. Macro revision and body: a macro whose `openace_rev` is lower, higher or absent raises one
    attention at ready, and the load still runs. So does a macro at the right revision whose body
    hash differs, as after an editor save into the checkout. A matching revision and hash raise
    nothing.
14. Lint, on the shipped cfg:
    - it sets no `[openace]` key other than `printer_adapter`;
    - `_OPENACE_ZRU_HOME` calls `_OPENACE_PRE_HOME` only behind the `in printer` guard;
    - every macro has `variable_openace_rev`;
    - each macro's body hash equals the committed per-macro hash in the target's Python, which is
      stored with its revision. A changed body fails until both the hash and the revision are
      updated. No merge-base diff is involved.
15. Unknown options at start (`tests/klipper`, through the Klipper config harness): an unknown key in
    `[openace]`, `[openace_head h0]`, `[openace_unit]`, `[openace_path]` and an unknown
    `[openace_future x]` with an option each pass Klipper's `check_unused_options`. A malformed value is never parsed. Each raises one attention at ready,
    in labels ("Head 1 setting ..."), and each is logged once. A known key produces nothing.
16. Unexpected macro variable: a `variable_purge_speed` added to the purge macro raises one
    attention at ready and does not stop the load.
17. Target-owned measured defaults: with an empty `openace.cfg`, `load_mm`, `front_y` and each
    head's `capture_mm` resolve to the shipped target file's values. An override in `openace.cfg`
    wins, and the dry-run lists it.
18. No WM+ names: a lint test greps `config/`, `klipper/extras/` and `openace/` for `WMP`, `wmp_`
    and `wm_material`, and fails on any match. The `tests/fixtures/` exemption is documented in the
    test.
19. Pre-home hook (template test on the macro body): with `gcode_macro _OPENACE_PRE_HOME` defined,
    it runs once before the `G28`, with the axis. Without it, only the `G28` runs.

Hardware, on the ZR-Ultra. `print_stats.state` must be idle and the owner present for the restart.
openACE is detached today for the WM+ window, so this runs after re-attach.

1. Back up `printer.cfg`, `openace.cfg` and the variables file.
2. Dry-run against the real pre-split install. It must refuse, naming every `_OPENACE_ZRU_*` macro
   in `openace.cfg` and the old include block. This is the guard's live proof.
3. Manual migration:
   - diff `openace.cfg` against the shipped file at the commit it came from, and keep only real
     edits as variable or key overrides (expected: none, or `load_mm`/`front_y`);
   - replace the include block with the two-line block the installer printed;
   - remove the now-unneeded per-file extras links.
4. Install, then restart the Klipper service through Moonraker. Check:
   - `configfile` shows `_openace_zru_park` with `lane_y` and the expected `openace_rev`;
   - the Klipper log lists the marked hold-resume names (empty until WM+ adds its marked macro);
   - ACE A and B are connected and slot assignments are unchanged;
   - no macro-revision attention.
5. Regression walk: a park behind the lane moves front-to-back only, plus one T change.
6. Upgrade path: deploy a later commit with a changed shipped value, restart without running the
   installer, and confirm the new value is live. Re-run the installer: `nothing to do`.
7. Shadow check through the runtime path: put a copy of the old park macro in `openace.cfg`,
   restart without the installer, and confirm one attention naming the park macro and no halt.
   Then remove the copy and restart.
8. Pre-home hook, outside a print, with the owner present. Before deploying, confirm the deploy
   gate: the `configfile` settings contain `gcode_macro _OPENACE_PRE_HOME`. After deploying, with Z
   unhomed and the head well clear of the bed, run a park, which homes X/Y. Confirm from the log
   that WM+'s Z-bottom step runs before the `G28`.
   Once WM+'s RB-14 screen work is installed, run a dry-run start-up hold and press the WM+ retry
   button. Confirm that `_WMP_OPENACE_HOLD_RESUME` is in the logged marked names and that it
   releases the hold.
9. Unknown setting through the runtime path: add `foo: 1` to `[openace]` in `openace.cfg`, restart
   without the installer, and confirm that Klipper starts and one attention names the setting.
   Then remove the line and restart.

## Owner decisions (2026-12-02)

1. **Pre-R1 installs:** convert the old `openace.cfg` by hand. The installer refuses until that is
   done, and there is no conversion code. The owner converts it at the int-2 deploy (Q3).
2. **Stale or unknown settings** never stop Klipper. openACE reads and ignores them and shows a
   screen attention naming each one. This covers Moonraker updates too (Q2, mechanism and tests 15
   and 16).
3. **Renames after R1:** release notes only, with no rename table (Q2).
4. **Measured settings** (`load_mm`, `front_y`, `capture_mm`) stay optional config lines. The
   per-printer target, through the shipped target file, owns their defaults, and `openace.cfg` is
   empty by default (Q1).

Lead decisions (2026-12-02): WM+ never installs openACE. No shipped openACE file names WM+, and
screens extend openACE through openACE-named hooks ("openACE and WM+"). This also settles the
earlier question about `_WMP_HOME_Z_BOTTOM`, which therefore does not go to the owner.

Agreed with WM+ (2026-12-02): WM+ defines `_OPENACE_PRE_HOME` in its own config. Its retry button
sends the marked `_WMP_OPENACE_HOLD_RESUME` during a hold, with RB-14's screen work. The REL-02 build
deploys only after an installed WM+ build has `_OPENACE_PRE_HOME` (deploy gate).

No open questions remain.

## Implementation notes (wip/rel02, 2026-12-02)

Where the build differs from, or adds to, the text above:

- **Key lists.** `MAIN_KEYS` in `openace.py` was missing `tip_identify_push_mm`, `tip_identify_moved_mm`
  and `tip_identify_step_mm`, which `parse_config` already reads: setting one stopped Klipper. The
  lists now live in `config_model.py` (`SECTION_KEYS`) and include them.
- **Macro check timing.** The revision and hash check runs once, when the printer target starts at
  ready. It does not run again in `preflight_load`: the loaded config cannot change without a restart,
  so a second check would find nothing new.
- **One attention.** The screen shows one attention object, so every config notice (ignored options and
  macro problems) is combined into one `config_notice` message, at the lowest priority. Each is also
  logged once.
- **Test rig.** The shared test rig defines stub macros, which the check would report; the rig turns
  the check off unless a test asks for it (`Rig(check_shipped_macros=True)`).
- **Older links.** A package link or a per-file extras link left by an older install is named by the
  installer and left alone, not refused: it is harmless, and the hand conversion removes it.
- **Installer labels.** Overrides and warnings name heads ("Head 1") and macros ("purge macro"). The
  installer cannot know a unit's letter, so `[openace_unit]` and `[openace_path]` findings name the
  section as written.
- **Empty sections.** The installer warns about an empty `openace_*` section (it would stop Klipper),
  but does not refuse it.
- **The U1 file.** `config/openace-u1.cfg` is linked the same way. The U1 is unsupported in R1 (D3:
  openACE refuses the target at startup), so it is not part of R1's hardware scope. It still follows
  the shipped-file rules: the WM+-name lint scans it, and a lint test checks that no linked target
  file restates a core default. Its own `own_tool_commands: false` stays, because it is a real target
  choice. It ships no openACE macros, so the macro revision check has nothing to compare.
- **Package import.** `openace.py` loads the `openace` package by its own location and never puts the
  checkout root on `sys.path`, so `config/`, `scripts/` and `install/` can never be imported as code
  (review of the build; `tests/klipper/test_checkout_root_imports.py`).
- **Pause text.** A `config_notice` is never copied into a paused operation's progress text.
- **Malformed known keys.** A malformed value of a known key, such as `hold_resume_commands`, is a
  start-up config error like every other known key. The no-halt rule covers unknown and stale keys
  only.
