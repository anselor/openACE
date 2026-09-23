# openACE Phase 2 (Klipper Binding, No Motion) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Bind the phase 1 core into Klipper as the `openace` extra: configuration, the editing commands, persistence through `[save_variables]`, the `printer.openace` status object, `lane_data` publication to Moonraker, tool-command ownership, the M104/M109 wrapper, the print-start and lifecycle hooks, and additive install profiles for both printers. No ACE driver and no motion: every selection refuses with "no ACE driver loaded".

**Architecture:** `klipper/extras/openace.py` is a thin Klipper module that loads the pure-Python `openace` package, owns the config-to-model translation, registers commands, and delegates every decision to the phase 1 model and coordinator. New pure-Python helpers under `openace/binding/` (state store, publisher, command parsers, parameter serialisation, ownership detection) stay Klipper-free and unit-tested; only `klipper/extras/*.py` touches Klipper objects, and those are tested against a fake-Klipper harness that reproduces the exact Klipper APIs used — including the parameter-parsing and registration semantics that make wrapping a command safe or unsafe.

**Tech Stack:** Python 3.8-compatible syntax (targets run **Python 3.9.2** in `klippy-env` on the ZR-Ultra; the U1 is unverified); standard library only (`urllib`, `threading`, `json`, `configparser`, `shlex`); pytest with the phase 1 simulators and a new fake-Klipper harness; bash for the installer.

**Spec:** `docs/superpowers/specs/2026-09-12-openace-design.md` sections 2 (commands, ownership, heater routing), 3 (status object, lane_data, start command, expectations, lifecycle), 4 (config, editing commands, persistence, bootstrap), 5 (adapters and install), 6 (tests). Roadmap: `docs/superpowers/plans/2026-09-15-openace-roadmap.md` phase 2. Device evidence: `docs/research/target-environments.md`.

## Global Constraints

- No `import serial` anywhere in this phase. Klipper imports (`klippy` objects obtained through `config.get_printer()`) are allowed **only** under `klipper/extras/`; everything under `openace/` stays Klipper-free (enforced by the ast-based `scripts/check_imports.py` from Task 12, run on `openace/` with the Klipper names forbidden and on `klipper/` with only `serial` forbidden).
- Python 3.8 syntax; the gate runs under 3.8, 3.9 and 3.11 (the ZR-Ultra's klippy-env is 3.9.2; the U1 runs Klipper on the system Python 3.11) plus the default interpreter. No third-party runtime dependencies. Memory is tight on the ZR-Ultra (487 MB): no background polling faster than 0.5 Hz, no unbounded queues.

### Verified upstream Klipper facts this phase depends on

Read from the ZR-Ultra's Klipper source (`/home/t13dp/klipper/klippy`, probed 2026-09-16) and cross-checked against `https://raw.githubusercontent.com/Klipper3d/klipper/<ref>/klippy/...` at the refs named below. Every hook this plan installs cites the upstream line that makes it possible.

- **`gcode.register_command(name, None)` returns the previous handler** and rebuilds the status command list (`klippy/gcode.py`, `GCodeDispatch.register_command`). `create_gcode_command(command, commandline, params)` exists and builds a `GCodeCommand` with exactly those three values.
- **A registered handler for a non-traditional (extended) command is not the function you passed.** `register_command` wraps it: `origfunc = func; func = lambda params: origfunc(self._get_extended_params(params))` (`klippy/gcode.py`). Therefore the handler returned by `register_command(name, None)` **re-parses the command line** it is given, and a wrapper that rebuilds a command must rebuild the *command line*, not only the parameter dictionary. Re-registering a returned handler under a new name wraps it a second time, so the same rule applies to preserved vendor handlers.
- **Two upstream forms of `_get_extended_params` exist.** The ZR-Ultra was re-probed on 2026-09-16 and runs the **first** form (`extended_r` + `shlex.split`, `klippy/gcode.py` lines 260/272 there), but its Klipper is not a git checkout and carries no `.version`, so the exact upstream revision is unknown and the U1 is unprobed. The harness therefore defaults to that form and openACE stays correct under both. Both reference files were fetched on 2026-09-16 and verified against the GitHub API blob hashes; the harness ports them verbatim and records these identifiers in `tests/klipper/extended_params.py`:
  - Klipper **v0.12.0 and earlier** (`klippy/gcode.py`, `extended_r`): strip everything from the first `#`, `*` or `;` in the command line with a regex, then `shlex.split(args)` (POSIX) and `split('=', 1)` per token. Ref: tag `v0.12.0` (tag commit `0d67d9c45d2dc39f8b4be7d1bb54b94b2698a2b6`); file blob `07e312f98f3d583b460fb7800e068c93052e259d` (19619 bytes); last commit touching that file at or before the tag `f97fd7c6e392e376bd1552afdd39a2150d3e21d0`.
  - Klipper **v0.13.0 and master**: `shlex.shlex(rawparams, posix=True)` with `whitespace_split = True` and `commenters = '#;'`, then the same `split('=', 1)`. Ref: `master` at `9871eeef13b7e9d37287b0df4106b25d7e47bdf8` (2026-09-15); file blob `f18bde12dca9c62e026ada493c99d8929a366191` (21351 bytes); last commit touching that file `e7592888311aec3893b37badc9c69d35507c951e` (2026-07-30).
  - Re-check before trusting the ports against a newer Klipper: `curl -s "https://api.github.com/repos/Klipper3d/klipper/commits?path=klippy/gcode.py&per_page=1"`, and compare a printer's file with `git hash-object klippy/gcode.py`.
- **Traditional G-code parsing keeps the command letter in the parameter dict.** `args_r = re.compile('([A-Z_]+|[A-Z*])')` splits the upper-cased line and `params = {parts[i]: parts[i+1].strip() ...}` (`klippy/gcode.py`, `_process_commands`), so `M104 S200 T1` yields `{"M": "104", "S": "200", "T": "1"}`. A wrapper must never re-emit that dict verbatim.
- **`virtual_sdcard`** registers `SDCARD_PRINT_FILE`, `M23` and `M24` (`klippy/extras/virtual_sdcard.py`). `cmd_M23` takes the filename from `gcmd.get_raw_command_parameters().strip()` — raw text, not a parameter dictionary. `cmd_SDCARD_PRINT_FILE` reads `FILENAME`. **`cmd_M24` is `do_resume()` for both a start and a resume**: the command itself does not distinguish them.
- **`print_stats` has no lifecycle events** (confirmed on the ZR-Ultra's own tree, 2026-09-16: `print_stats.py` registers none, `virtual_sdcard.py` sends only `virtual_sdcard:reset_file`, and `extruder.py` sends only `extruder:activate_extruder` — none of which marks a print starting or finishing). `klippy/extras/print_stats.py` contains no `send_event` call; `note_start`/`note_complete`/`note_cancel`/`note_error` only assign `self.state`, which is readable through `get_status(eventtime)["state"]` (`standby`, `printing`, `paused`, `complete`, `cancelled`, `error`). `virtual_sdcard` publishes no start/finish event either.
- **`save_variables.cmd_SAVE_VARIABLE`** parses `VALUE` with `ast.literal_eval` and writes `repr` values (`klippy/extras/save_variables.py`). It rewrites the whole file through `open(self.filename, "w")` — **not an atomic replacement** — then re-reads it, and raises `gcmd.error(...)` when either step fails. Current master additionally rejects a `VARIABLE` containing upper case and submits the write through `aio_executor.submit`, which blocks and re-raises, so a failure is still synchronous. openACE's only key is `openace_state` (lower case). On the ZR-Ultra (re-probed 2026-09-16) `[save_variables]` is already configured at `printer.cfg` line 49 and its file already holds vendor state (`box_modify_t0..3`, `current_extruder`, `probe_tool`), so openACE shares that file and every openACE save rewrites the vendor's variables too. That is what makes the non-atomic write worth stating plainly, and why the installer reuses the existing section instead of adding a second one.
- **`extruder.cmd_M104`** (`klippy/kinematics/extruder.py`) reads `S` as a float defaulting to `0.`, `T` as an optional int with `minval=0`, maps `T` to `extruder`/`extruder<N>`, returns silently when that extruder is missing and the target is `<= 0`, raises `Extruder not configured` otherwise, and finally calls `heaters.set_temperature(heater, temp, wait)`. `cmd_M109` is `cmd_M104(gcmd, wait=True)`.
- **`gcode_macro` with `rename_existing`** registers the *previous* handler under the rename target and the macro under the alias, at `klippy:connect` (`klippy/extras/gcode_macro.py`, `handle_connect`). This is how a vendor `[gcode_macro M104] rename_existing: ...` preserves the physical heater command, and it is the only verified way to reach it. On the ZR-Ultra (re-probed 2026-09-16) the targets are **`M99104` and `M99109`** (`macros.cfg` lines 693 and 664); the vendor bodies map `T` through `save_variables.box_modify_t<T>` before heating, which is exactly the second mapping openACE must not trigger. openACE reads the names from `configfile` settings at runtime and never hard-codes them.
- **`pause_resume`** registers `CANCEL_PRINT`; Fluidd's macro re-registers it with `rename_existing`, so wrapping at `klippy:ready` wraps the macro.
- **`gcode_macro` objects do not expose their source text.** Vendor macro bodies are read from `printer.lookup_object("configfile").get_status(eventtime)["settings"]["gcode_macro t0"]["gcode"]` (section names lower-cased).
- **klippy-env already processes `.pth` files** (`_virtualenv.pth` present), so the installer's `.pth` deployment works without patching `sys.path` in the extra.

### Global rules derived from those facts

1. **Transactional persistence, with no claims openACE cannot keep.** Every editing command builds a *candidate* state and a candidate revision, serialises the candidate, hands it to the persist callback, and swaps it into the live store **only if the persist call returned without raising**. Three failures are kept distinct because they need different answers:
   - *A malformed `openace_state` value*: status reports `persistence = "corrupt"`, defaults are loaded, the stored value is left alone, and **every editing command is refused until `OPENACE_RESET_STATE FORCE=1`** deliberately discards it. That command rewrites only the `openace_state` variable through `SAVE_VARIABLE`, so the vendor keys sharing the file survive.
   - *An unparseable `save_variables` file*: `SaveVariables.loadVariables` raises at config time, so **Klipper refuses to start and openACE never loads**. openACE cannot mitigate this and must not pretend to; the user restores the file from the copy `install/install.sh` took before its first write.
   - *A failed write*: openACE makes **no claim about the file's contents** — `save_variables` rewrites it in place, so it may be intact, truncated or partly written. openACE reports the failure, leaves the in-memory state unchanged, and does not retry automatically.
2. **No persistence, no editing.** If `[save_variables]` is absent, the module still loads (read-only configuration from `printer.cfg` defaults) but every editing command is refused with `openACE persistence is not configured: add [save_variables] to printer.cfg ...`. Silent acceptance of an unsaved edit is forbidden.
3. **No reactor use off the reactor thread.** Worker threads touch only the object they were handed. They never call `register_timer`, `update_timer`, `lookup_object` or anything else on `printer`/`reactor`. The only channel out of a worker is a result callback, which the binding immediately marshals with `reactor.register_async_callback`; retry timers are armed inside that callback. `klippy:disconnect` and `klippy:shutdown` cancel timers and mark background work stopped.
4. **Rebuild command lines, not parameter dicts.** Any wrapper that forwards to a preserved extended-command handler serialises a full command line with `openace.binding.gcode_params.serialize_extended_params`, which POSIX single-quotes any value containing whitespace, a quote, a backslash or `=`, and **refuses** a value containing `#`, `*`, `;` or a newline, because no upstream parser form can carry those. `M23` is not an extended command: its raw text is forwarded byte-for-byte with only the `OPENACE_*` tokens removed.
5. **No lifecycle events are assumed.** Job lifetime is driven by the command wrappers openACE installs (`SDCARD_PRINT_FILE`, the adapter's vendor start commands, `M23`, `M24`, `CANCEL_PRINT`) plus `klippy:ready`, `klippy:shutdown` and `klippy:disconnect`. States are reconciled by bounded polling of `print_stats.get_status()["state"]` (`job_poll_interval`, default 2 s, i.e. 0.5 Hz) **and** by a check at the entry of every wrapper and every guard, so that a job shorter than one poll interval is still observed. The poll runs **continuously** from `klippy:ready` until shutdown or disconnect, whether or not a job is active: a print that resumed without openACE has to be noticed too, and no event announces it. Nothing else disarms it — in particular `_clear_job` does not, because a cleared job is exactly the state in which the next unannounced print must still be seen.
6. **Ownership is opt-in and never clobbers.** `own_tool_commands` defaults to `false`, because phase 2 installs on a working printer for non-moving validation and must not disable stock tool changes (roadmap phase 2: "Initial printer installation uses `own_tool_commands: false`"). Before any registration changes, the decision inspects every name openACE would replace **and every private destination it would create** — `T0..T<max-1>` plus `_OPENACE_VENDOR_T<n>` for every handler that would be preserved, which on a U1-shaped registry is all 32, not just the heads — and refuses with the list if any is unsafe. At a *public* alias the vendor's own macro is excused, because preserving it is the point; at a *private* name nothing is excused whatever its origin, since that is precisely where openACE is about to put the handler it is preserving. Forced mode (`own_tool_commands: true`) still preserves the vendor handlers and still refuses on a private-name collision.
7. **Registering a command is a separate decision from owning `T<n>`.** `decide_ownership` answers only "does openACE take over `T<n>`?"; `decide_command_registration` answers "may openACE register this name?", one name at a time. Declining ownership must not make openACE register a Happy Hare command somebody else already holds, and declining that command must not stop openACE loading — it is dropped, logged, and listed in `status.declined_commands`.
8. **A start is a transaction.** From the moment the outermost start wrapper begins until it returns, `_start_in_progress` suppresses terminal-state reconciliation everywhere — inner wrappers and the poll timer alike. Between activating the new job and the underlying command actually starting the print, `print_stats` still reports the *previous* job's terminal state, and reconciling there clears the job that was just installed.
9. **A staged job is revalidated at the start, never trusted.** `M23` validates a proposed map before forwarding (a rejected map must not change the selected file), forwards the raw text, and stages only after the selection succeeds, binding the stage to the file `virtual_sdcard` reports and to the configuration revision. `M24` re-resolves that map against the *current* configuration: a stage for a different file is discarded with a warning and the start proceeds as an ordinary start; a map that no longer resolves refuses the start. A stale destination is never used.
10. **Every timer has exactly one owner.** `_poll_timer` belongs to the print lifecycle and `_retry_timer` to publication. `_stop_publication` never touches the lifecycle poll, and `klippy:shutdown` / `klippy:disconnect` disarm both through their owners (`_stop_publication` and `_stop_lifecycle_poll`).
11. **A print openACE did not start fails closed, and the guards check synchronously.** Every guard — `_require_established` and the Editor's `_job_active` — calls `_reconcile_print_state()` **first** and then decides. The poll is background *detection*; it is never the safety boundary, because a resume that began since the last tick is exactly the case these guards exist for, and waiting up to `job_poll_interval` to notice it would leave a window where routed motion runs on a map openACE never validated. When reconciliation sees `print_stats` `printing`/`paused` with no established job, the job becomes `unestablished` and every routed operation refuses until `OPENACE_JOB_MAP MAP=... | DEFAULT=1` validates a map against the current configuration. That command's whole scope is the `unestablished` state: it refuses when the printer is idle and when the job is already established. openACE never guesses a mapping for a print it did not set up.
12. **Heater routing resolves once.** The M104/M109 wrapper maps a logical tool to a physical head exactly once and then calls a *physical heater primitive* supplied by the adapter. It never re-enters a vendor macro that would apply the vendor's own mapping a second time. The adapter proves the primitive is upstream's handler before using it — a registered `rename_existing` target is not on its own evidence, since another add-on can have taken over the chain. If no *verified* physical primitive exists, openACE does not wrap M104/M109 at all and status reports `heater_routing: "unavailable"`; the accompanying `heater_routing_reason` must say so in words — **"vendor M104/M109 untouched; T<n> on those commands keeps the vendor's physical-head meaning; logical tool aliases are not temperature-routed"** — because an operator who reads only "unavailable" would otherwise have to guess whether `T` is logical or physical.
- Persistence keys: `openace_state` (the phase 1 `to_document` JSON, stored as a Python literal via `SAVE_VARIABLE`) and nothing else; `[save_variables]` must exist (the installer reuses an existing section anywhere in the included config tree, as on the ZR-Ultra, and appends one only when none exists).
- `lane_data` rows use exactly the phase 1 `project_lane_data` output; keys `openace_tool_<n>`; publication never blocks the reactor; a failed publish sets `inventory_publication: "stale"` in status and never affects printing; a namespace owned by another publisher is declined **before** anything is written.
- Every failure reaching the console names the tool/head/unit/slot and the recovering command; no tracebacks.
- Commit after every task with the message shown; do not squash within the phase (the controller squashes at the end).

---

## File Structure

```
openace/binding/__init__.py
openace/binding/config_model.py      # OpenACEConfig dataclasses + parse from a plain dict (no Klipper); validation errors
openace/binding/state_store.py       # StateStore: RuntimeState <-> save_variables literal, revisions, candidate/apply
openace/binding/commands.py          # pure command semantics with persist-then-swap commit
openace/binding/gcode_params.py      # serialize/quote extended parameters; strip OPENACE_* from raw text
openace/binding/start_parsers.py     # parse OPENACE_MAP payload; MMU_SLICER_TOOL_MAP state; purge matrix expansion
openace/binding/ownership.py         # decide_ownership(...) with a full conflict scan -> Ownership
openace/binding/publisher.py         # LaneDataPublisher: read->decide->write worker with an injectable transport
openace/binding/status.py            # build_status(...) -> dict for printer.openace
scripts/check_imports.py             # ast-based import gate for openace/ (make lint calls it)
openace/model/persistence.py         # (modified) RuntimeState/document gain unit display names
klipper/extras/openace.py            # Klipper module: load_config, wiring of everything above, commands, status
klipper/extras/openace_adapter_zr_ultra.py   # phase-2 subset: vendor signatures, start command, sensors, heater primitive
klipper/extras/openace_adapter_u1.py         # phase-2 subset (unverified target; marked so)
config/openace-zr_ultra.cfg          # template with heads/sensors pre-filled from target-environments.md
config/openace-u1.cfg                # template (unverified)
install/profiles/zr_ultra.env        # KLIPPER_DIR, KLIPPY_ENV, CONFIG_DIR, SERVICE, VENDOR_START_CMD
install/profiles/u1.env
install/install.sh                   # --printer <profile> [--dry-run]; preflight, manifest-driven, additive, reversible
install/uninstall.sh
tests/klipper/__init__.py
tests/klipper/fake_klippy.py         # FakePrinter, FakeConfig, FakeGCode (faithful dispatch), FakeReactor, ...
tests/klipper/loader.py
tests/klipper/test_fake_klippy.py
tests/klipper/test_openace_load.py
tests/klipper/test_commands.py
tests/klipper/test_publisher.py
tests/klipper/test_ownership.py
tests/klipper/test_temp_wrapper.py
tests/klipper/test_lifecycle.py
tests/klipper/test_u1_profile.py
tests/binding/*.py                   # pure tests for openace/binding modules
tests/lint/test_check_imports.py
tests/install/test_install.py        # runs install.sh --dry-run and real runs into a fixture tree
docs/testing/phase2-acceptance.md
```

Every `openace/binding` module is pure and unit-tested; `klipper/extras/openace.py` is the only place that knows Klipper, and it is kept to translation and registration. Adapters in phase 2 carry only what ownership detection, the start wrapper and the heater primitive need; motion actions arrive in phase 3.

---

### Task 1: Fake Klipper harness and extended-parameter serialisation

**Files:**
- Create: `tests/klipper/__init__.py`, `tests/klipper/extended_params.py`, `tests/klipper/fake_klippy.py`, `openace/binding/__init__.py`, `openace/binding/gcode_params.py`, `tests/binding/__init__.py`
- Test: `tests/klipper/test_fake_klippy.py`, `tests/binding/test_gcode_params.py`

The harness and the parameter serialiser ship together because they are two halves of one fact: Klipper wraps every extended command handler in `_get_extended_params`, so a preserved handler re-parses the *command line*. The harness proves that; `gcode_params` is what makes rebuilding a line safe.

**Interfaces:** the harness is a *faithful port*, not a convenience mock. Where a Klipper behaviour decides whether an openACE wrapper is safe, the port copies upstream's code rather than approximating it, so that a green test means something about the printer.

- `tests/klipper/extended_params.py`: literal ports of **both** upstream `_get_extended_params` implementations — `parse_extended_params_v012(commandline)` (the `extended_r` regex plus `shlex.split`, Klipper ≤ v0.12.0) and `parse_extended_params_v013(rawparams)` (`shlex.shlex(posix=True)` with `commenters='#;'`, v0.13.0 and master). Its docstring records the **exact revision each port reproduces** — ref, commit SHA, `klippy/gcode.py` blob hash and size, and the last commit touching that file — so a future reader can tell whether the port is still current, and `tests/klipper/fake_klippy.py`, `tests/klipper/test_fake_klippy.py` and `openace/binding/gcode_params.py` all point back to it. The identifiers are listed in Global Constraints above.
- `tests/klipper/fake_klippy.py`:
  - `FakeConfig(printer, section_name, values, all_sections)` with `get_printer()`, `get_name()`, `error(msg)`, `get/getint/getfloat/getboolean/getchoice`, `get_prefix_sections(prefix)`, `getsection(name)`; a missing required key raises `FakeConfigError` (mirrors `config.error`).
  - `FakeGCode(printer, extended_parser="v0.12")` with the **ported** dispatch: `args_r` splitting and the `{parts[i]: parts[i+1]}` parameter dict from `GCodeDispatch._process_commands` (so `M104 S200 T1` yields `{"M": "104", "S": "200", "T": "1"}`), `is_traditional_gcode`, and `register_command` with upstream's exact semantics — `func=None` removes and returns the previous handler; re-registering an existing name raises; an invalid extended name raises; **a non-traditional command is wrapped in `_get_extended_params`**, so a returned handler re-parses the command line it is given. `set_extended_parser("v0.12"|"v0.13")` chooses which upstream form the dispatch uses. `registered_commands()` lists names for the ownership tests.
  - `FakeGCodeCommand(command, params, gcode, commandline)` with `get`, `get_int`, `get_float`, `get_command`, `get_commandline`, **`get_raw_command_parameters()` ported from upstream** (line-number and checksum handling included), `get_command_parameters()`, `respond_info`, `respond_raw`, `error(msg) -> FakeCommandError`.
  - `FakeReactor()` with `NEVER`, `monotonic()`, `pause(eventtime)` (advances the clock, drains async callbacks, fires due timers, drains again), `register_timer`, `update_timer`, `unregister_timer`, `register_async_callback`, `advance(seconds)`.
  - `FakeSaveVariables(path)` mirroring `klippy/extras/save_variables.py`: `allVariables`, `cmd_SAVE_VARIABLE(gcmd)` with `ast.literal_eval`, the lower-case `VARIABLE` check, a whole-file rewrite and a re-read, plus **`fail_next`** to make the next write raise the way a full disk would.
  - `FakePrintStats()` with `state`, `note_start/note_pause/note_complete/note_cancel/note_error` and `get_status`, and **no events** — matching upstream. `FakeVirtualSD()` with `file_path`, `select(path)` and `get_status`.
  - `FakeHeater` / `FakeHeaters(printer)`: a **contract model** of `PrinterHeaters.set_temperature` (`klippy/extras/heaters.py`), not a reproduction. It reproduces exactly what openACE's behaviour depends on — `set_temperature` waits only `if wait and temp` (so `S0` never blocks, even from M109), `_wait_for_temperature` loops `while not printer.is_shutdown() and heater.check_busy()` calling `reactor.pause(eventtime + 1.)` (so a shutdown cancels a pending wait), and `check_busy` settles at `abs(target - current) <= PID_SETTLE_DELTA` (1 °C) in **both** directions (so cooling waits exactly as heating does). Simplified and documented as such: heaters are keyed by name, temperature ramps linearly at `ramp_c_per_s` as the fake clock advances, the PID slope term is omitted, and the `toolhead.register_lookahead_callback` / `debugoutput` paths are not modelled. `on_tick` lets a test trip a shutdown mid-wait. Without a settling model, a test asserting `wait=True` only proves the flag was forwarded, never that readiness, cooling or cancellation behave.
  - `FakeExtruder(printer, name)`: contract model of `PrinterExtruder`'s M104/M109 (S default `0.`, optional `T` with `minval=0`, silent return for a missing extruder at `S<=0`, `Extruder not configured` otherwise, `wait` on M109). One object per name in `extruders`; **only the object named `extruder` registers the commands**, as upstream does. `FakeToolhead` points at the first. This is what Task 9 verifies the ZR-Ultra heater primitive against — and what makes the identity check meaningful, since `printer.lookup_object("extruder")` is a real object with real bound methods.
  - `FakePrinter` also has `is_shutdown()`, `invoke_shutdown(msg)` and `get_start_args()`; `FakeReactor.pause` returns the new eventtime, as upstream does.
  - `FakeConfigFile(sections)` with `get_status(eventtime) -> {"settings": {<section name lower-cased>: {...}}}`.
  - `FakeGCodeMacro(name, source)` — no public source text, calls recorded.
  - `FakePrinter()` with `objects`, `lookup_object(name, default)`, `lookup_objects(module)`, `load_object`, `register_event_handler`, `send_event`, `get_reactor()`, `command_error`, `config_error`.
  - `make_printer(config_text, extended_parser="v0.12", extruders=("extruder",)) -> (FakePrinter, FakeConfig)` which parses an INI string, creates the standard objects, creates one `FakeExtruder` per name with a toolhead pointing at the first, registers `M104`/`M109` from the object named `extruder`, and creates one `gcode_macro <name>` object per section — **reproducing `rename_existing`**: the previous handler for the alias is re-registered under the rename target and the macro takes the alias, exactly as `gcode_macro.handle_connect` does. That is what lets Task 9 test the ZR-Ultra's preserved physical heater command.
- `openace/binding/gcode_params.py`:
  - `quote_param_value(value) -> str`: POSIX single-quotes a value containing whitespace, a quote, a backslash or `=`; raises `ParamError` for `#`, `*`, `;`, `\n` or `\r`, which no upstream parser form can carry.
  - `serialize_extended_params(command, params, order=None) -> str`: a full command line that `_get_extended_params` parses back to `params`; rejects parameter names that are not valid Klipper extended names.
  - `strip_openace_tokens(raw) -> (remainder, {token: value})`: removes `OPENACE_*=<value>` tokens from a **raw** command remainder (for `M23`, whose filename is the raw text) and returns the rest unchanged.

- [ ] **Step 1: Write the failing tests**

```python
# tests/klipper/test_fake_klippy.py
"""Harness tests.

These assert the behaviour of Klipper revisions recorded in tests/klipper/extended_params.py:
klippy/gcode.py at tag v0.12.0 (blob 07e312f98f3d583b460fb7800e068c93052e259d) and at master
9871eeef13b7e9d37287b0df4106b25d7e47bdf8 (blob f18bde12dca9c62e026ada493c99d8929a366191), both fetched
2026-09-16. If a target printer runs a different revision, re-fetch and re-check these before trusting them.
"""
import pytest
from openace.binding.gcode_params import serialize_extended_params
from tests.klipper.fake_klippy import FakeCommandError, FakeConfigError, make_printer

CFG = """
[save_variables]
filename: {sv}

[gcode_macro T0]
gcode:
    _CHANGE_TOOL T=0

# The ZR-Ultra's real rename targets (docs/research/target-environments.md, re-probed 2026-09-16).
[gcode_macro M104]
rename_existing: M99104
gcode:
    M99104 {{ rawparams }}

[gcode_macro M109]
rename_existing: M99109
gcode:
    M99109 {{ rawparams }}

[openace]
printer_adapter: zr_ultra
max_virtual_tools: 8

[openace_head h0]
extruder: extruder
feed: ace
"""


def test_config_sections_and_values(tmp_path):
    printer, config = make_printer(CFG.format(sv=tmp_path / "vars.cfg"))
    assert config.get_name() == "openace"
    assert config.get("printer_adapter") == "zr_ultra"
    assert config.getint("max_virtual_tools", 32) == 8
    assert config.getint("missing", 5) == 5
    with pytest.raises(FakeConfigError):
        config.get("missing")
    heads = config.get_prefix_sections("openace_head ")
    assert [h.get_name() for h in heads] == ["openace_head h0"]


def test_register_command_semantics(tmp_path):
    printer, _ = make_printer(CFG.format(sv=tmp_path / "vars.cfg"))
    gcode = printer.lookup_object("gcode")
    seen = []
    gcode.register_command("FOO", lambda g: seen.append(g.get("X", "none")))
    with pytest.raises(FakeConfigError, match="already registered"):
        gcode.register_command("FOO", lambda g: None)
    prev = gcode.register_command("FOO", None)
    assert callable(prev)
    gcode.register_command("FOO", lambda g: prev(g))
    gcode.run("FOO X=1")
    assert seen == ["1"]
    with pytest.raises(FakeConfigError, match="invalid name"):
        gcode.register_command("bad name", lambda g: None)


def test_extended_params_are_parsed_at_dispatch_like_klipper(tmp_path):
    printer, _ = make_printer(CFG.format(sv=tmp_path / "vars.cfg"))
    gcode = printer.lookup_object("gcode")
    seen = []
    gcode.register_command("MY_CMD", lambda g: seen.append(dict(g.get_command_parameters())))
    gcode.run('MY_CMD FILENAME="a b.gcode" N=2 ; a comment')
    assert seen[-1] == {"FILENAME": "a b.gcode", "N": "2"}
    # Traditional G-code is split by letter, and upstream keeps the command letter in the dict too:
    # a wrapper that re-emits get_command_parameters() verbatim would resend "M": "104".
    assert gcode._make_command("M104 S200 T1").get_command_parameters() == {"M": "104", "S": "200", "T": "1"}


def test_a_preserved_handler_reparses_the_command_line(tmp_path):
    """The exact trap R3 addresses: `register_command(name, None)` returns the WRAPPED handler."""
    printer, _ = make_printer(CFG.format(sv=tmp_path / "vars.cfg"))
    gcode = printer.lookup_object("gcode")
    seen = []
    gcode.register_command("START_IT", lambda g: seen.append(dict(g.get_command_parameters())))
    prev = gcode.register_command("START_IT", None)
    # Passing only a correct parameter dict is not enough: prev re-parses the command line it is handed.
    bad = gcode.create_gcode_command("START_IT", "START_IT", {"FILENAME": 'a"b.gcode'})
    prev(bad)
    assert seen[-1] == {}
    good = gcode.create_gcode_command("START_IT",
                                      serialize_extended_params("START_IT", {"FILENAME": 'a"b.gcode'}),
                                      {"FILENAME": 'a"b.gcode'})
    prev(good)
    assert seen[-1] == {"FILENAME": 'a"b.gcode'}


@pytest.mark.parametrize("parser", ["v0.12", "v0.13"])
def test_round_trip_under_both_upstream_parsers(tmp_path, parser):
    printer, _ = make_printer(CFG.format(sv=tmp_path / "vars.cfg"), extended_parser=parser)
    gcode = printer.lookup_object("gcode")
    seen = []
    gcode.register_command("START_IT", lambda g: seen.append(dict(g.get_command_parameters())))
    for value in ["plain.gcode", "my model.gcode", 'a"b.gcode', "it's here.gcode", "back\\slash.gcode"]:
        gcode.run(serialize_extended_params("START_IT", {"FILENAME": value}))
        assert seen[-1] == {"FILENAME": value}


def test_rename_existing_preserves_the_physical_handler(tmp_path):
    printer, _ = make_printer(CFG.format(sv=tmp_path / "vars.cfg"), extruders=("extruder", "extruder1"))
    gcode = printer.lookup_object("gcode")
    heaters = printer.lookup_object("heaters")
    gcode.run("M104 S200 T1")                                   # the vendor macro, not the physical handler
    assert heaters.calls == [] and printer.lookup_object("gcode_macro M104").calls
    gcode.run("M99104 S200 T1")                                 # the preserved physical handler
    assert heaters.calls == [("extruder1", 200.0, False)]
    gcode.run("M99109 S210 T0")
    assert heaters.calls[-1] == ("extruder", 210.0, True)
    gcode.run("M99104 S0 T3")                                   # unconfigured extruder, S0: upstream returns
    assert heaters.calls[-1] == ("extruder", 210.0, True)
    with pytest.raises(FakeCommandError, match="Extruder not configured"):
        gcode.run("M99104 S200 T3")


def test_the_heater_model_reaches_readiness_and_records_the_wait(tmp_path):
    printer, _ = make_printer(CFG.format(sv=tmp_path / "vars.cfg"), extruders=("extruder", "extruder1"))
    gcode, heaters = printer.lookup_object("gcode"), printer.lookup_object("heaters")
    gcode.run("M99109 S210 T0")                                 # M109: waits for readiness
    name, waited, still_busy = heaters.waits[-1]
    assert name == "extruder" and waited > 0 and still_busy is False
    assert abs(heaters.heater("extruder").current - 210.0) <= 1.0


def test_the_heater_model_waits_when_cooling_too(tmp_path):
    printer, _ = make_printer(CFG.format(sv=tmp_path / "vars.cfg"), extruders=("extruder", "extruder1"))
    gcode, heaters = printer.lookup_object("gcode"), printer.lookup_object("heaters")
    gcode.run("M99109 S250 T0")
    gcode.run("M99109 S120 T0")                                 # cooling settles the same way
    assert heaters.waits[-1][1] > 0 and heaters.waits[-1][2] is False
    assert abs(heaters.heater("extruder").current - 120.0) <= 1.0


def test_S0_never_waits_even_from_M109(tmp_path):
    printer, _ = make_printer(CFG.format(sv=tmp_path / "vars.cfg"), extruders=("extruder", "extruder1"))
    gcode, heaters = printer.lookup_object("gcode"), printer.lookup_object("heaters")
    gcode.run("M99109 S200 T0")
    n = len(heaters.waits)
    before = printer.get_reactor().monotonic()
    gcode.run("M99109 S0 T0")                                   # upstream: `if wait and temp`
    assert len(heaters.waits) == n and printer.get_reactor().monotonic() == before
    assert heaters.heater("extruder").target == 0.0


def test_a_shutdown_cancels_a_pending_wait(tmp_path):
    printer, _ = make_printer(CFG.format(sv=tmp_path / "vars.cfg"), extruders=("extruder", "extruder1"))
    gcode, heaters = printer.lookup_object("gcode"), printer.lookup_object("heaters")
    heaters.ramp_c_per_s = 1.0                                  # slow, so the wait is still running
    ticks = []
    heaters.on_tick = lambda h: (ticks.append(1), printer.invoke_shutdown("test") if len(ticks) == 3 else None)
    gcode.run("M99109 S300 T0")
    name, waited, still_busy = heaters.waits[-1]
    assert len(ticks) == 3 and still_busy is True               # it gave up before reaching the target
    assert printer.is_shutdown() and heaters.heater("extruder").current < 300.0


def test_save_variables_roundtrip_and_write_failure(tmp_path):
    printer, _ = make_printer(CFG.format(sv=tmp_path / "vars.cfg"))
    sv = printer.lookup_object("save_variables")
    gcode = printer.lookup_object("gcode")
    gcmd = gcode.create_gcode_command("SAVE_VARIABLE", "SAVE_VARIABLE",
                                      {"VARIABLE": "openace_state", "VALUE": repr({"schema": 1, "a": [1, 2]})})
    sv.cmd_SAVE_VARIABLE(gcmd)
    assert sv.allVariables["openace_state"] == {"schema": 1, "a": [1, 2]}
    sv2 = type(sv)(sv.path); sv2.load()
    assert sv2.allVariables["openace_state"]["a"] == [1, 2]
    sv.fail_next = "No space left on device"
    with pytest.raises(FakeCommandError, match="No space left"):
        sv.cmd_SAVE_VARIABLE(gcode.create_gcode_command("SAVE_VARIABLE", "SAVE_VARIABLE",
                                                        {"VARIABLE": "openace_state", "VALUE": "{'schema': 1}"}))
    assert sv.allVariables["openace_state"] == {"schema": 1, "a": [1, 2]}
    sv.cmd_SAVE_VARIABLE(gcode.create_gcode_command("SAVE_VARIABLE", "SAVE_VARIABLE",
                                                    {"VARIABLE": "openace_state", "VALUE": "{'schema': 1}"}))
    assert sv.allVariables["openace_state"] == {"schema": 1}     # fail_next is one-shot


def test_print_stats_has_no_events_only_state(tmp_path):
    printer, _ = make_printer(CFG.format(sv=tmp_path / "vars.cfg"))
    ps = printer.lookup_object("print_stats")
    assert ps.get_status(0.0)["state"] == "standby"
    ps.note_start(); assert ps.get_status(0.0)["state"] == "printing"
    ps.note_complete(); assert ps.get_status(0.0)["state"] == "complete"
    assert printer.send_event("print_stats:complete") == []      # no such event exists upstream


def test_reactor_timers_and_async(tmp_path):
    printer, _ = make_printer(CFG.format(sv=tmp_path / "vars.cfg"))
    r = printer.get_reactor()
    fired = []
    r.register_timer(lambda et: (fired.append(et), r.NEVER)[1], r.monotonic() + 1.0)
    r.register_async_callback(lambda et: fired.append("async"))
    r.pause(r.monotonic() + 0.5)
    assert fired == ["async"]
    r.pause(r.monotonic() + 1.0)
    assert len(fired) == 2 and isinstance(fired[1], float)


def test_gcmd_error_is_command_error(tmp_path):
    printer, _ = make_printer(CFG.format(sv=tmp_path / "vars.cfg"))
    gcode = printer.lookup_object("gcode")
    gcode.register_command("BAR", lambda g: (_ for _ in ()).throw(g.error("bad %s" % g.get("X"))))
    with pytest.raises(FakeCommandError, match="bad 2"):
        gcode.run("BAR X=2")
    assert printer.command_error is FakeCommandError
```

```python
# tests/binding/test_gcode_params.py
import pytest
from openace.binding.gcode_params import (ParamError, quote_param_value, serialize_extended_params,
                                          strip_openace_tokens)
from tests.klipper.extended_params import parse_extended_params_v012, parse_extended_params_v013

ROUND_TRIP = [
    "plain.gcode",
    "my model.gcode",
    'a"b.gcode',
    "it's here.gcode",
    "back\\slash.gcode",
    "key=value.gcode",
    "  leading and trailing  ",
    "",
]


@pytest.mark.parametrize("value", ROUND_TRIP)
def test_filenames_round_trip_through_both_klipper_parsers(value):
    line = serialize_extended_params("SDCARD_PRINT_FILE", {"FILENAME": value})
    assert parse_extended_params_v012(line) == {"FILENAME": value}
    assert parse_extended_params_v013(line[len("SDCARD_PRINT_FILE "):]) == {"FILENAME": value}


@pytest.mark.parametrize("bad", ["a#b", "a;b", "a*b", "a\nb"])
def test_values_the_parser_cannot_carry_are_rejected(bad):
    with pytest.raises(ParamError, match="cannot carry"):
        quote_param_value(bad)
    with pytest.raises(ParamError):
        serialize_extended_params("SDCARD_PRINT_FILE", {"FILENAME": bad})


def test_multiple_params_keep_order_and_case():
    line = serialize_extended_params("SDCARD_PRINT_FILE_WITH_PARAMETERS",
                                     {"FILENAME": "a b.gcode", "MAP_TABLE": "0,1,2", "BED_LEVELING": "1"},
                                     order=["FILENAME", "MAP_TABLE", "BED_LEVELING"])
    assert line.startswith("SDCARD_PRINT_FILE_WITH_PARAMETERS FILENAME='a b.gcode' ")
    assert parse_extended_params_v012(line) == {"FILENAME": "a b.gcode", "MAP_TABLE": "0,1,2", "BED_LEVELING": "1"}


def test_bad_parameter_name_is_rejected():
    with pytest.raises(ParamError, match="valid Klipper extended parameter name"):
        serialize_extended_params("X", {"1BAD": "v"})


def test_strip_openace_tokens_leaves_raw_m23_text_alone():
    assert strip_openace_tokens("my model.gcode") == ("my model.gcode", {})
    rest, found = strip_openace_tokens('my model.gcode OPENACE_MAP="[[0,1],[1,1]]"')
    assert rest == "my model.gcode" and found == {"OPENACE_MAP": "[[0,1],[1,1]]"}
    rest, found = strip_openace_tokens("OPENACE_MAP=[[0,1]] dir/a\"b.gcode")
    assert rest == 'dir/a"b.gcode' and found == {"OPENACE_MAP": "[[0,1]]"}
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `.venv/bin/python -m pytest tests/klipper/test_fake_klippy.py tests/binding/test_gcode_params.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'tests.klipper'`

- [ ] **Step 3: Write minimal implementation**

```python
# tests/klipper/extended_params.py
"""Literal ports of Klipper's two `GCodeDispatch._get_extended_params` implementations.

Kept in one place so both the harness and the pure serialisation tests exercise the same code.
Both files were fetched on 2026-09-16 and their content verified against the GitHub API blob hashes,
so the exact revision each port reproduces is recorded here and can be re-checked with
`git hash-object klippy/gcode.py` in a Klipper checkout:

  v0.12 form (`extended_r` + `shlex.split`)
    ref:          tag v0.12.0 (tag commit 0d67d9c45d2dc39f8b4be7d1bb54b94b2698a2b6)
    file blob:    07e312f98f3d583b460fb7800e068c93052e259d  (klippy/gcode.py, 19619 bytes)
    last commit touching that file at or before the tag:
                  f97fd7c6e392e376bd1552afdd39a2150d3e21d0  (2022-01-18)
    url:          https://raw.githubusercontent.com/Klipper3d/klipper/v0.12.0/klippy/gcode.py

  v0.13 form (`shlex.shlex(posix=True)` with commenters '#;')
    ref:          master at 9871eeef13b7e9d37287b0df4106b25d7e47bdf8 (2026-09-15)
    file blob:    f18bde12dca9c62e026ada493c99d8929a366191  (klippy/gcode.py, 21351 bytes)
    last commit touching that file:
                  e7592888311aec3893b37badc9c69d35507c951e  (2026-07-30)
    url:          https://raw.githubusercontent.com/Klipper3d/klipper/master/klippy/gcode.py

Re-verify before trusting these ports against a newer Klipper:
  curl -s "https://api.github.com/repos/Klipper3d/klipper/commits?path=klippy/gcode.py&per_page=1"
"""
import re
import shlex


class MalformedCommand(Exception):
    pass


# v0.12.0: strip from the first '#', '*' or ';' with a regex, then shlex.split the remainder.
extended_r = re.compile(
    r'^\s*(?:N[0-9]+\s*)?'
    r'(?P<cmd>[a-zA-Z_][a-zA-Z0-9_]+)(?:\s+|$)'
    r'(?P<args>[^#*;]*?)'
    r'\s*(?:[#*;].*)?$')


def parse_extended_params_v012(commandline):
    m = extended_r.match(commandline)
    if m is None:
        raise MalformedCommand("Malformed command '%s'" % (commandline,))
    try:
        eparams = [earg.split('=', 1) for earg in shlex.split(m.group('args'))]
        return {k.upper(): v for k, v in eparams}
    except ValueError:
        raise MalformedCommand("Malformed command '%s'" % (commandline,))


def parse_extended_params_v013(rawparams):
    """v0.13.0 and master: shlex.shlex(posix) with whitespace_split and commenters '#;'."""
    s = shlex.shlex(rawparams, posix=True)
    s.whitespace_split = True
    s.commenters = '#;'
    try:
        eparams = [earg.split('=', 1) for earg in s]
        return {k.upper(): v for k, v in eparams}
    except ValueError:
        raise MalformedCommand("Malformed command '%s'" % (rawparams,))
```

```python
# tests/klipper/fake_klippy.py
"""A fake of the Klipper (klippy) object surface openACE uses.

Deliberately literal: the dispatch, parameter parsing and registration semantics are ported from
klippy/gcode.py so that a test which passes here means something about the printer. In particular

  * `register_command` wraps every NON-traditional command in `_get_extended_params`, exactly as upstream
    does, so a handler returned by `register_command(name, None)` re-parses the COMMAND LINE it is given.
    A wrapper that rebuilds a command must therefore rebuild the line, not only the parameter dict.
  * two upstream forms of `_get_extended_params` exist; `set_extended_parser()` selects which one the fake
    dispatch uses, and the round-trip tests run under both. The exact Klipper revisions these ports
    reproduce (refs, commit SHAs and file blob hashes) are recorded in tests/klipper/extended_params.py;
    the dispatch, registration and GCodeCommand ports below come from the same two files.
  * `save_variables` mirrors klippy/extras/save_variables.py: literal `VALUE`, lower-case `VARIABLE`,
    truncate-and-rewrite of the whole file, and a re-read afterwards, so a write failure raises.
  * `print_stats` exposes state ONLY through `get_status`; it emits no events (klippy/extras/print_stats.py
    contains no `send_event` call), which is why openACE reconciles by polling and at wrapper entry.
"""
import ast
import configparser
import heapq
import re
from typing import Any, Callable, Dict, List, Optional, Tuple

from tests.klipper.extended_params import MalformedCommand, parse_extended_params_v012, parse_extended_params_v013

_SENTINEL = object()


class FakeConfigError(Exception):
    pass


class FakeCommandError(Exception):
    pass


# ---------------------------------------------------------------- extended parameter parsing
# Both upstream forms live in tests/klipper/extended_params.py as literal ports; the fake dispatch
# adapts them to a gcmd the way `GCodeDispatch._get_extended_params` does.
def _extended_v012(gcmd):
    try:
        return parse_extended_params_v012(gcmd.get_commandline())
    except MalformedCommand as e:
        raise FakeCommandError(str(e))


def _extended_v013(gcmd):
    try:
        return parse_extended_params_v013(gcmd.get_raw_command_parameters())
    except MalformedCommand as e:
        raise FakeCommandError(str(e))


EXTENDED_PARSERS = {"v0.12": _extended_v012, "v0.13": _extended_v013}


class FakeConfig:
    def __init__(self, printer, section_name, values, all_sections):
        self._printer = printer
        self._name = section_name
        self._values = dict(values)
        self._all = all_sections

    def get_printer(self):
        return self._printer

    def get_name(self):
        return self._name

    def error(self, msg):
        return FakeConfigError(msg)

    def _raw(self, key, default):
        if key in self._values:
            return self._values[key]
        if default is _SENTINEL:
            raise FakeConfigError("Option '%s' in section '%s' must be specified" % (key, self._name))
        return default

    def get(self, key, default=_SENTINEL):
        return self._raw(key, default)

    def getint(self, key, default=_SENTINEL, minval=None, maxval=None):
        v = self._raw(key, default)
        return v if v is default else int(v)

    def getfloat(self, key, default=_SENTINEL, minval=None, maxval=None):
        v = self._raw(key, default)
        return v if v is default else float(v)

    def getboolean(self, key, default=_SENTINEL):
        v = self._raw(key, default)
        if isinstance(v, bool):
            return v
        return str(v).strip().lower() in ("1", "true", "yes", "on")

    def getchoice(self, key, choices, default=_SENTINEL):
        v = self._raw(key, default)
        if v not in choices:
            raise FakeConfigError("Choice '%s' for option '%s' in section '%s' is not a valid choice"
                                  % (v, key, self._name))
        return choices[v] if isinstance(choices, dict) else v

    def get_prefix_sections(self, prefix):
        return [FakeConfig(self._printer, n, v, self._all) for n, v in self._all.items() if n.startswith(prefix)]

    def getsection(self, name):
        return FakeConfig(self._printer, name, self._all.get(name, {}), self._all)


class FakeGCodeCommand:
    def __init__(self, command, params, gcode, commandline=""):
        self._command = command
        self._params = dict(params)
        self._gcode = gcode
        self._commandline = commandline or command

    def get_command(self):
        return self._command

    def get_commandline(self):
        return self._commandline

    def get_raw_command_parameters(self):
        """Ported from klippy/gcode.py GCodeCommand.get_raw_command_parameters."""
        command = self._command
        origline = self._commandline
        param_start = len(command)
        param_end = len(origline)
        if origline[:param_start].upper() != command:
            param_start += origline.upper().find(command)
            end = origline.rfind('*')
            if end >= 0 and origline[end + 1:].isdigit():
                param_end = end
        if origline[param_start:param_start + 1].isspace():
            param_start += 1
        return origline[param_start:param_end]

    def get(self, name, default=_SENTINEL, parser=str, minval=None, maxval=None):
        value = self._params.get(name)
        if value is None:
            if default is _SENTINEL:
                raise self.error("Error on '%s': missing %s" % (self._commandline, name))
            return default
        try:
            value = parser(value)
        except Exception:
            raise self.error("Error on '%s': unable to parse %s" % (self._commandline, value))
        if minval is not None and value < minval:
            raise self.error("Error on '%s': %s must have minimum of %s" % (self._commandline, name, minval))
        if maxval is not None and value > maxval:
            raise self.error("Error on '%s': %s must have maximum of %s" % (self._commandline, name, maxval))
        return value

    def get_int(self, name, default=_SENTINEL, minval=None, maxval=None):
        return self.get(name, default, parser=int, minval=minval, maxval=maxval)

    def get_float(self, name, default=_SENTINEL, minval=None, maxval=None):
        return self.get(name, default, parser=float, minval=minval, maxval=maxval)

    def get_command_parameters(self):
        return self._params

    def respond_info(self, msg, log=True):
        self._gcode.responses.append(msg)

    def respond_raw(self, msg):
        self._gcode.responses.append(msg)

    def error(self, msg):
        return FakeCommandError(msg)


class FakeGCode:
    args_r = re.compile('([A-Z_]+|[A-Z*])')

    def __init__(self, printer, extended_parser="v0.12"):
        self._printer = printer
        self._handlers = {}     # type: Dict[str, Callable]
        self.help = {}          # type: Dict[str, str]
        self.responses = []     # type: List[str]
        self._parse_extended = EXTENDED_PARSERS[extended_parser]

    def set_extended_parser(self, name):
        self._parse_extended = EXTENDED_PARSERS[name]

    @staticmethod
    def is_traditional_gcode(cmd):
        try:
            cmd = cmd.upper().split()[0]
            float(cmd[1:])
            return cmd[0].isupper() and cmd[1].isdigit()
        except Exception:
            return False

    def _get_extended_params(self, gcmd):
        gcmd._params.clear()
        gcmd._params.update(self._parse_extended(gcmd))
        return gcmd

    def register_command(self, cmd, func, when_not_ready=False, desc=None):
        if func is None:
            old = self._handlers.pop(cmd, None)
            self.help.pop(cmd, None)
            return old
        if cmd in self._handlers:
            raise FakeConfigError("gcode command %s already registered" % (cmd,))
        if not self.is_traditional_gcode(cmd):
            if (cmd.upper() != cmd or not cmd.replace('_', 'A').isalnum()
                    or cmd[0].isdigit() or cmd[1:2].isdigit()):
                raise FakeConfigError("Can't register '%s' as it is an invalid name" % (cmd,))
            origfunc = func
            func = lambda gcmd: origfunc(self._get_extended_params(gcmd))   # noqa: E731 - mirrors upstream
        self._handlers[cmd] = func
        if desc is not None:
            self.help[cmd] = desc
        return None

    def registered_commands(self):
        return sorted(self._handlers)

    def get_status(self, eventtime):
        """Upstream publishes the registration table here; openACE reads it for the conflict scan."""
        return {"commands": {cmd: ({"help": self.help[cmd]} if cmd in self.help else {})
                             for cmd in self._handlers}}

    def create_gcode_command(self, command, commandline, params):
        return FakeGCodeCommand(command, params, self, commandline)

    def _make_command(self, line):
        """Ported from klippy/gcode.py GCodeDispatch._process_commands."""
        line = origline = line.strip()
        cpos = line.find(';')
        if cpos >= 0:
            line = line[:cpos]
        parts = self.args_r.split(line.upper())
        if ''.join(parts[:2]) == 'N':
            cmd = ''.join(parts[3:5]).strip()
        else:
            cmd = ''.join(parts[:3]).strip()
        params = {parts[i]: parts[i + 1].strip() for i in range(1, len(parts), 2)}
        return FakeGCodeCommand(cmd, params, self, origline)

    def run(self, cmdline):
        gcmd = self._make_command(cmdline)
        handler = self._handlers.get(gcmd.get_command())
        if handler is None:
            raise FakeCommandError('Unknown command:"%s"' % gcmd.get_command())
        return handler(gcmd)

    def run_script_from_command(self, script):
        for line in script.split("\n"):
            if line.strip():
                self.run(line)

    def respond_info(self, msg, log=True):
        self.responses.append(msg)


class FakeReactor:
    NEVER = 9999999999999999.0

    def __init__(self):
        self._now = 100.0
        self._timers = []   # type: List[Tuple[float, int, Any]]
        self._n = 0
        self._async = []    # type: List[Callable]

    def monotonic(self):
        return self._now

    def register_timer(self, callback, waketime=NEVER):
        self._n += 1
        timer = {"cb": callback, "wake": waketime, "id": self._n}
        heapq.heappush(self._timers, (waketime, self._n, timer))
        return timer

    def update_timer(self, timer, waketime):
        timer["wake"] = waketime
        self._n += 1
        heapq.heappush(self._timers, (waketime, self._n, timer))

    def unregister_timer(self, timer):
        timer["wake"] = self.NEVER

    def register_async_callback(self, callback, waketime=NEVER):
        self._async.append(callback)

    def pause(self, waketime):
        target = max(waketime, self._now)
        while self._async:
            self._async.pop(0)(self._now)
        while self._timers and self._timers[0][0] <= target:
            wake, _, timer = heapq.heappop(self._timers)
            if timer["wake"] != wake:
                continue                                      # superseded by update_timer/unregister_timer
            self._now = wake
            nxt = timer["cb"](wake)
            while self._async:
                self._async.pop(0)(self._now)
            if nxt is not None and nxt != self.NEVER:
                self.update_timer(timer, nxt)
            else:
                timer["wake"] = self.NEVER
        self._now = target
        while self._async:
            self._async.pop(0)(self._now)
        return self._now                                  # upstream reactor.pause returns the new eventtime

    def advance(self, seconds):
        self.pause(self._now + seconds)


class FakeSaveVariables:
    """Mirrors klippy/extras/save_variables.py, including its non-atomic rewrite of the whole file."""

    def __init__(self, path):
        self.path = str(path)
        self.allVariables = {}   # type: Dict[str, Any]
        self.fail_next = None    # set to a message to make the NEXT write raise, as a full disk would

    def load(self):
        cp = configparser.ConfigParser()
        cp.read(self.path)
        if cp.has_section("Variables"):
            self.allVariables = {k: ast.literal_eval(v) for k, v in cp.items("Variables")}

    def cmd_SAVE_VARIABLE(self, gcmd):
        varname = gcmd.get("VARIABLE")
        if varname.lower() != varname:
            raise gcmd.error("VARIABLE must not contain upper case")
        value = gcmd.get("VALUE")
        try:
            value = ast.literal_eval(value)
        except ValueError:
            raise gcmd.error("Unable to parse '%s' as a literal" % (value,))
        newvars = dict(self.allVariables)
        newvars[varname] = value
        cp = configparser.ConfigParser()
        cp.add_section("Variables")
        for k, v in sorted(newvars.items()):
            cp.set("Variables", k, repr(v))
        try:
            if self.fail_next:
                reason, self.fail_next = self.fail_next, None     # one-shot, so a retry can succeed
                raise IOError(reason)
            with open(self.path, "w") as f:
                cp.write(f)
        except Exception as e:
            raise gcmd.error("Unable to save variable: %s" % e)
        self.load()


class FakePrintStats:
    """klippy/extras/print_stats.py: state is readable only through get_status; no events are emitted."""

    def __init__(self):
        self.state = "standby"
        self.filename = ""

    def set_current_file(self, filename):
        self.filename = filename
        self.state = "standby"

    def note_start(self):
        self.state = "printing"

    def note_pause(self):
        self.state = "paused"

    def note_complete(self):
        self.state = "complete"

    def note_cancel(self):
        self.state = "cancelled"

    def note_error(self, message=""):
        self.state = "error"

    def get_status(self, eventtime):
        return {"state": self.state, "filename": self.filename}


class FakeVirtualSD:
    def __init__(self):
        self.file_path = None

    def select(self, path):
        self.file_path = path

    def get_status(self, eventtime):
        return {"file_path": self.file_path, "is_active": self.file_path is not None}


PID_SETTLE_DELTA = 1.0          # klippy/extras/heaters.py


class FakeHeater:
    """One heater's target and current temperature, with upstream's `check_busy` settle rule."""

    def __init__(self, name, ambient=25.0):
        self.name = name
        self.current = float(ambient)
        self.target = 0.0

    def set_temp(self, temp):
        self.target = float(temp)

    def check_busy(self):
        # Upstream ControlPID.check_busy also tests the temperature slope; this model omits that term,
        # which only makes it settle sooner, never later.
        return abs(self.target - self.current) > PID_SETTLE_DELTA


class FakeHeaters:
    """A contract MODEL of `PrinterHeaters.set_temperature` (klippy/extras/heaters.py), not a reproduction.

    Reproduced exactly, because openACE's behaviour depends on it:
      * `set_temperature(heater, temp, wait)` sets the target and waits only `if wait and temp` - so an
        `S0` shutdown never blocks, even from M109;
      * `_wait_for_temperature` loops `while not printer.is_shutdown() and heater.check_busy()`, calling
        `reactor.pause(eventtime + 1.)` each turn - so a shutdown cancels a pending wait;
      * `check_busy` settles at `abs(target - current) <= PID_SETTLE_DELTA` (1 degree C), in both
        directions, so cooling waits exactly as heating does.
    Simplified: heaters are keyed by name rather than by heater object, temperature ramps linearly at
    `ramp_c_per_s` as the fake clock advances, the PID slope term is omitted, and the upstream
    `toolhead.register_lookahead_callback` and `debugoutput` early-out are not modelled.
    """

    def __init__(self, printer, ramp_c_per_s=50.0):
        self.printer = printer
        self.reactor = printer.get_reactor()
        self.ramp_c_per_s = float(ramp_c_per_s)
        self.heaters = {}   # type: Dict[str, FakeHeater]
        self.calls = []     # type: List[Tuple[str, float, bool]]
        self.waits = []     # type: List[Tuple[str, float, bool]]
        self.on_tick = None  # called after each simulated second; a test can trip a shutdown here

    def heater(self, name):
        return self.heaters.setdefault(name, FakeHeater(name))

    def set_temperature(self, heater_name, temp, wait=False):
        self.calls.append((heater_name, float(temp), bool(wait)))
        heater = self.heater(heater_name)
        heater.set_temp(temp)
        if wait and temp:
            self._wait_for_temperature(heater)

    def _wait_for_temperature(self, heater):
        start = self.reactor.monotonic()
        eventtime = start
        while not self.printer.is_shutdown() and heater.check_busy():
            eventtime = self.reactor.pause(eventtime + 1.0)
            self._advance_temperatures(1.0)
            if self.on_tick is not None:
                self.on_tick(self)
        self.waits.append((heater.name, self.reactor.monotonic() - start, heater.check_busy()))

    def _advance_temperatures(self, dt):
        for heater in self.heaters.values():
            delta = heater.target - heater.current
            step = min(abs(delta), self.ramp_c_per_s * dt)
            heater.current += step if delta > 0 else -step


class FakeExtruder:
    """Contract model of `PrinterExtruder` (klippy/kinematics/extruder.py) for M104/M109 only.

    Upstream `cmd_M104` reads `S` (float, default 0.) and `T` (int, optional, minval 0), resolves `T` to
    'extruder'/'extruder<N>', silently returns when that extruder is missing and the target is <= 0, raises
    'Extruder not configured' otherwise, and calls `heaters.set_temperature(heater, temp, wait)`.
    `cmd_M109` is `cmd_M104(gcmd, wait=True)`. Only the object named 'extruder' registers the commands.
    """

    def __init__(self, printer, name):
        self.printer = printer
        self.name = name

    def get_name(self):
        return self.name

    def get_heater(self):
        return self.printer.lookup_object("heaters").heater(self.name)

    def cmd_M104(self, gcmd, wait=False):
        temp = gcmd.get_float('S', 0.)
        index = gcmd.get_int('T', None, minval=0)
        if index is not None:
            section = 'extruder' if not index else 'extruder%d' % (index,)
            extruder = self.printer.lookup_object(section, None)
            if extruder is None:
                if temp <= 0.:
                    return
                raise gcmd.error("Extruder not configured")
        else:
            extruder = self.printer.lookup_object('toolhead').get_extruder()
        self.printer.lookup_object("heaters").set_temperature(extruder.get_name(), temp, wait)

    def cmd_M109(self, gcmd):
        self.cmd_M104(gcmd, wait=True)


class FakeToolhead:
    def __init__(self, printer, extruder_name="extruder"):
        self.printer = printer
        self._extruder_name = extruder_name

    def get_extruder(self):
        return self.printer.lookup_object(self._extruder_name)

    def set_extruder(self, name):
        self._extruder_name = name

    def get_last_move_time(self):
        return self.printer.get_reactor().monotonic()

    def register_lookahead_callback(self, cb):
        cb(self.get_last_move_time())


class FakeConfigFile:
    def __init__(self, sections):
        self._settings = {name.lower(): dict(values) for name, values in sections.items()}

    def get_status(self, eventtime):
        return {"settings": self._settings}


class FakeGCodeMacro:
    """Mirrors Klipper: a gcode_macro object exposes no source text; the body lives in configfile settings."""

    def __init__(self, name, source=""):
        self.name = name
        self.source = source
        self.calls = []   # type: List[Dict[str, str]]

    def cmd(self, gcmd):
        self.calls.append(dict(gcmd.get_command_parameters()))


class FakePrinter:
    def __init__(self):
        self.objects = {}     # type: Dict[str, Any]
        self._handlers = {}   # type: Dict[str, List[Callable]]
        self._reactor = FakeReactor()
        self.command_error = FakeCommandError
        self.config_error = FakeConfigError
        self._shutdown = False

    def lookup_object(self, name, default=_SENTINEL):
        if name in self.objects:
            return self.objects[name]
        if default is _SENTINEL:
            raise FakeConfigError("Unknown config object '%s'" % name)
        return default

    def lookup_objects(self, module=None):
        return [(n, o) for n, o in self.objects.items() if module is None or n.split()[0] == module]

    def load_object(self, config, name, default=_SENTINEL):
        return self.lookup_object(name, default)

    def add_object(self, name, obj):
        self.objects[name] = obj

    def register_event_handler(self, event, callback):
        self._handlers.setdefault(event, []).append(callback)

    def send_event(self, event, *params):
        return [cb(*params) for cb in self._handlers.get(event, [])]

    def get_reactor(self):
        return self._reactor

    def get_start_args(self):
        return {}

    def is_shutdown(self):
        return self._shutdown

    def invoke_shutdown(self, msg=""):
        self._shutdown = True
        self.send_event("klippy:shutdown")


def make_printer(config_text, extended_parser="v0.12", extruders=("extruder",)):
    """Build a fake printer from an INI config string and return (printer, the [openace] FakeConfig).

    Creates: gcode, configfile, save_variables (when the section is present), print_stats, virtual_sdcard,
    heaters, one `FakeExtruder` per name in `extruders` with a toolhead pointing at the first, the
    upstream-shaped M104/M109 handlers on the object named 'extruder', and one `gcode_macro` object. A
    `[gcode_macro X]` with `rename_existing:` reproduces Klipper's klippy:connect behaviour: the previous
    handler for X is re-registered under the rename target and the macro takes over X.
    """
    cp = configparser.ConfigParser(interpolation=None)
    cp.optionxform = str
    cp.read_string(config_text)
    sections = {name: dict(cp.items(name)) for name in cp.sections()}
    printer = FakePrinter()
    gcode = FakeGCode(printer, extended_parser)
    printer.add_object("gcode", gcode)
    printer.add_object("configfile", FakeConfigFile(sections))
    if "save_variables" in sections:
        sv = FakeSaveVariables(sections["save_variables"]["filename"])
        sv.load()
        printer.add_object("save_variables", sv)
        gcode.register_command("SAVE_VARIABLE", sv.cmd_SAVE_VARIABLE)
    printer.add_object("print_stats", FakePrintStats())
    printer.add_object("virtual_sdcard", FakeVirtualSD())
    printer.add_object("heaters", FakeHeaters(printer))
    for name in extruders:
        printer.add_object(name, FakeExtruder(printer, name))
    printer.add_object("toolhead", FakeToolhead(printer, extruders[0] if extruders else "extruder"))
    if "extruder" in extruders:                       # upstream: only the object named 'extruder' registers
        first = printer.lookup_object("extruder")
        gcode.register_command("M104", first.cmd_M104)
        gcode.register_command("M109", first.cmd_M109)
    for name, values in sections.items():
        if not name.startswith("gcode_macro "):
            continue
        alias = name.split(" ", 1)[1]
        macro = FakeGCodeMacro(alias, values.get("gcode", ""))
        printer.add_object(name, macro)
        rename = values.get("rename_existing")
        if rename:
            prev = gcode.register_command(alias.upper(), None)
            if prev is None:
                raise FakeConfigError("Existing command '%s' not found in gcode_macro rename" % alias)
            gcode.register_command(rename.upper(), prev, desc="Renamed builtin of '%s'" % alias)
        gcode.register_command(alias.upper(), macro.cmd)
    config = FakeConfig(printer, "openace", sections.get("openace", {}), sections)
    return printer, config
```

```python
# openace/binding/gcode_params.py
"""Serialise and strip G-code parameters so a wrapped command can be rebuilt without corruption.

Klipper parses extended (non-traditional) command parameters with `GCodeDispatch._get_extended_params`.
Two upstream forms exist and this module is safe under both:
  * Klipper <= v0.12.0: `extended_r` strips everything from the FIRST `#`, `*` or `;` in the command line,
    then `shlex.split(eargs)` (POSIX) splits the remainder and each token is `split('=', 1)`.
  * Klipper >= v0.13.0 / master: `shlex.shlex(rawparams, posix=True)` with `whitespace_split = True` and
    `commenters = '#;'`, then the same `split('=', 1)`.
The exact revisions this module is checked against (refs, commit SHAs and file blob hashes) are recorded
in tests/klipper/extended_params.py, which ports both forms verbatim.
Because the older form cuts at `#`, `*` and `;` even inside quotes, values containing those characters (or a
newline) cannot be carried by any extended command and are rejected here instead of being silently truncated.
"""
import re
from typing import Dict, Iterable, List, Optional, Tuple

REJECTED_CHARS = ("#", "*", ";", "\n", "\r")
_KEY_RE = re.compile(r"^[A-Z_][A-Z0-9_]*$")
_NEEDS_QUOTES = re.compile(r"[\s'\"\\=]")


class ParamError(Exception):
    pass


def quote_param_value(value: str) -> str:
    """POSIX single-quote a value the way `shlex.split` will undo. Raises on characters the parser cannot carry."""
    text = "" if value is None else str(value)
    for bad in REJECTED_CHARS:
        if bad in text:
            raise ParamError("value %r contains %r, which Klipper's extended-command parser treats as a comment "
                             "or line break and cannot carry" % (text, bad))
    if text and not _NEEDS_QUOTES.search(text):
        return text
    return "'" + text.replace("'", "'\\''") + "'"


def serialize_extended_params(command: str, params: Dict[str, str], order: Optional[Iterable[str]] = None) -> str:
    """Rebuild a full extended command line that `_get_extended_params` parses back to `params`."""
    keys = list(order) if order is not None else list(params)
    parts = [command]
    for key in keys:
        if key not in params:
            continue
        up = str(key).upper()
        if not _KEY_RE.match(up):
            raise ParamError("parameter name %r is not a valid Klipper extended parameter name" % (key,))
        parts.append("%s=%s" % (up, quote_param_value(params[key])))
    return " ".join(parts)


_TOKEN_RE = re.compile(r"""\s*\b(OPENACE_[A-Z0-9_]*)\s*=\s*("[^"]*"|'[^']*'|\S+)""")


def strip_openace_tokens(raw: str) -> Tuple[str, Dict[str, str]]:
    """Remove `OPENACE_*=<value>` tokens from a RAW command line remainder, returning the remainder and the
    tokens found. Used for M23, whose filename is `gcmd.get_raw_command_parameters().strip()` upstream
    (klippy/extras/virtual_sdcard.py `cmd_M23`), so the rest of the line must be forwarded byte-for-byte."""
    found = {}  # type: Dict[str, str]

    def take(m):
        value = m.group(2)
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        found[m.group(1)] = value
        return ""

    remainder = _TOKEN_RE.sub(take, raw)
    return remainder.strip(), found
```

Also create `tests/klipper/__init__.py`, `tests/binding/__init__.py` and `openace/binding/__init__.py` (empty).

- [ ] **Step 4: Run tests to verify they pass**

Run: `.venv/bin/python -m pytest tests/klipper/test_fake_klippy.py tests/binding/test_gcode_params.py -v`
Expected: 30 passed (15 harness + 15 serialisation)

- [ ] **Step 5: Commit**

```bash
git add tests/klipper tests/binding openace/binding
git commit -m "test: fake Klipper harness porting gcode dispatch, extended params, save_variables and heater semantics"
```

---

### Task 2: Config model, unit display names in the document, and the state store (pure)

**Files:**
- Create: `openace/binding/config_model.py`, `openace/binding/state_store.py`
- Modify: `openace/model/persistence.py` (unit display names join the document schema)
- Test: `tests/binding/test_config_model.py`, `tests/binding/test_state_store.py`

**Interfaces:**
- `config_model.py`:
  - `OpenACEConfig(printer_adapter, max_virtual_tools=32, own_tool_commands="false", stock_temp_policy="standard", temp_tolerance=10, inventory_publication="auto", moonraker_url="http://127.0.0.1:7125", ready_band_c=2.0, job_poll_interval=2.0)`. **`own_tool_commands` defaults to `false`**: phase 2 installs on a working printer for non-moving validation, and an omitted option must never disable stock tool changes (roadmap phase 2 exit check). `job_poll_interval` is the terminal-state reconciliation period (Task 10) and is bounded to 2–60 s (the global 0.5 Hz polling ceiling).
  - `HeadConfig(id, extruder, feed, toolhead_sensor, nozzle=0.4)`; `UnitConfig(id, generation, usb_serial, usb_path, slots=4)`.
  - `parse_config(main, heads, units)` raising `ConfigError` naming section and key for: unknown adapter (`zr_ultra`, `u1`), bad enum values, `max_virtual_tools` outside 1..256, `job_poll_interval` outside 2..60, a head with `feed` not in `ace|direct`, a unit with neither `usb_serial` nor `usb_path`, zero heads.
  - `build_topology(heads, units) -> Topology` using phase 1 `Head`/`Unit`.
- `openace/model/persistence.py` (modified): `RuntimeState` gains `unit_names: Dict[str, str]`; `to_document` emits `"units": [{"id": ..., "name": ...}]` (sorted) and `from_document` reads it back. Without this, unit display names set by `OPENACE_RENAME_UNIT` vanish at the next restart.
- `state_store.py`:
  - `StateStore(topology, max_tools)` holding `default_map`, `identities`, `unit_names`, `loaded`, `layout`, `config_revision`, `document_status` (`"empty" | "ok" | "corrupt"`).
  - `load_document(doc) -> List[str]`: applies a persisted document, re-wiring the topology, demoting loads to PERSISTED, dropping and reporting anything that no longer matches the config. An unreadable document sets `document_status = "corrupt"`, returns a warning, and **leaves the stored document alone** so its evidence survives (roadmap: "Corruption is reported without silently overwriting its evidence").
  - `copies()` → a deep copy of everything an edit may change; `candidate_literal(...)` → `repr(to_document(candidate))` for `SAVE_VARIABLE VALUE=`; `apply(..., revision)` → swap a candidate in. The Editor (Task 3) persists the candidate literal **before** calling `apply`.
  - `snapshot()` / `to_literal()` for the live state.

- [ ] **Step 1: Write the failing tests**

```python
# tests/binding/test_config_model.py
import pytest
from openace.binding.config_model import ConfigError, build_topology, parse_config


def base():
    return ({"printer_adapter": "zr_ultra"},
            {"h0": {"extruder": "extruder", "feed": "ace", "toolhead_sensor": "filament_switch_sensor filament0"},
             "h1": {"extruder": "extruder1", "feed": "direct"}},
            {"ace0": {"generation": "ace2", "usb_serial": "ABC"}})


def test_defaults_and_parsing():
    cfg, heads, units = parse_config(*base())
    assert cfg.max_virtual_tools == 32 and cfg.temp_tolerance == 10 and cfg.job_poll_interval == 2.0
    # Phase 2 installs non-moving: ownership is opt-in, so an omitted option leaves stock T<n> alone.
    assert cfg.own_tool_commands == "false"
    assert heads[0].toolhead_sensor == "filament_switch_sensor filament0" and heads[1].feed == "direct"
    assert units[0].generation == "ace2" and units[0].slots == 4
    topo = build_topology(heads, units)
    assert set(topo.heads) == {"h0", "h1"} and "ace0" in topo.units


def test_ownership_can_be_opted_in():
    cfg, _, _ = parse_config({"printer_adapter": "zr_ultra", "own_tool_commands": "auto"}, base()[1], base()[2])
    assert cfg.own_tool_commands == "auto"


@pytest.mark.parametrize("main,heads,units,msg", [
    ({"printer_adapter": "prusa"}, base()[1], base()[2], "printer_adapter"),
    ({"printer_adapter": "zr_ultra", "own_tool_commands": "maybe"}, base()[1], base()[2], "own_tool_commands"),
    ({"printer_adapter": "zr_ultra", "max_virtual_tools": "0"}, base()[1], base()[2], "max_virtual_tools"),
    ({"printer_adapter": "zr_ultra", "job_poll_interval": "1"}, base()[1], base()[2], "job_poll_interval"),
    ({"printer_adapter": "zr_ultra"}, {"h0": {"extruder": "extruder", "feed": "bowden"}}, base()[2], "feed"),
    ({"printer_adapter": "zr_ultra"}, base()[1], {"ace0": {"generation": "ace2"}}, "usb_serial"),
    ({"printer_adapter": "zr_ultra"}, {}, base()[2], "at least one"),
])
def test_config_errors_name_the_problem(main, heads, units, msg):
    with pytest.raises(ConfigError, match=msg):
        parse_config(main, heads, units)
```

```python
# tests/binding/test_state_store.py
import ast
from openace.binding.config_model import build_topology, parse_config
from openace.binding.state_store import StateStore
from openace.model.loaded import Evidence, FilamentIdentity, HeadLoad
from openace.model.persistence import RuntimeState, to_document
from openace.model.topology import Destination


def make_store():
    cfg, heads, units = parse_config({"printer_adapter": "zr_ultra"},
                                     {"h0": {"extruder": "extruder", "feed": "ace"},
                                      "h1": {"extruder": "extruder1", "feed": "direct"}},
                                     {"ace0": {"generation": "ace2", "usb_serial": "X"}})
    return StateStore(build_topology(heads, units), cfg.max_virtual_tools)


def test_fresh_store_is_empty_and_literal_roundtrips():
    s = make_store()
    assert s.default_map.assigned() == {} and s.config_revision == 0
    doc = ast.literal_eval(s.to_literal())
    assert doc["schema"] == 1 and doc["wiring"] == [] and doc["units"] == []


def test_load_document_rewires_demotes_and_restores_unit_names():
    s = make_store()
    st = RuntimeState(wiring={("ace0", 0): "h0"}, default_map={0: Destination("h0", "ace0", 0)},
                      identities={"ace0:0": FilamentIdentity("PLA", "#FF0000", 210, 60)},
                      loads={"h0": HeadLoad.loaded(Destination("h0", "ace0", 0), FilamentIdentity("PLA"), Evidence.BOTH)},
                      layout="head_major", unit_names={"ace0": "Left ACE"})
    warnings = s.load_document(to_document(st))
    assert warnings == []
    assert s.topology.head_for_slot("ace0", 0) == "h0"
    assert s.default_map.get(0) == Destination("h0", "ace0", 0)
    assert s.loaded.get("h0").evidence is Evidence.PERSISTED
    assert s.unit_names == {"ace0": "Left ACE"} and s.document_status == "ok"


def test_load_document_drops_unknown_units_with_warning():
    s = make_store()
    st = RuntimeState(wiring={("ace9", 1): "h0"}, default_map={}, identities={}, loads={},
                      layout="head_major", unit_names={"ace9": "Ghost"})
    warnings = s.load_document(to_document(st))
    assert any("ace9" in w for w in warnings) and s.topology.wiring == {} and s.unit_names == {}


def test_unreadable_document_is_reported_not_guessed():
    s = make_store()
    warnings = s.load_document({"schema": 1, "wiring": "garbage"})
    assert warnings and "unreadable" in warnings[0]
    assert s.document_status == "corrupt" and s.loaded.get("h0").state == "unknown"
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `.venv/bin/python -m pytest tests/binding/test_config_model.py tests/binding/test_state_store.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'openace.binding.config_model'`

- [ ] **Step 3: Write minimal implementation**

First extend `openace/model/persistence.py` (three edits; the existing phase-1 tests must keep passing because the field and key both default to empty):

```python
@dataclass
class RuntimeState:
    wiring: Dict[Tuple[str, int], str] = field(default_factory=dict)
    default_map: Dict[int, Destination] = field(default_factory=dict)
    identities: Dict[str, FilamentIdentity] = field(default_factory=dict)
    loads: Dict[str, HeadLoad] = field(default_factory=dict)
    layout: str = "head_major"
    unit_names: Dict[str, str] = field(default_factory=dict)
```

```python
def to_document(state: RuntimeState) -> Dict[str, Any]:
    return {
        ...                                       # unchanged keys
        "units": [{"id": u, "name": n} for u, n in sorted(state.unit_names.items())],
    }
```

```python
        unit_names = {}
        for entry in doc.get("units", []):
            unit_names[entry["id"]] = str(entry.get("name", ""))
        return RuntimeState(wiring, default_map, identities, loads, doc.get("layout", "head_major"), unit_names)
```

```python
# openace/binding/config_model.py
"""Klipper-free view of [openace] configuration. openace.py fills the dicts from config sections."""
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

from ..model.topology import Head, Topology, Unit

ADAPTERS = ("zr_ultra", "u1")


class ConfigError(Exception):
    pass


@dataclass
class OpenACEConfig:
    printer_adapter: str
    max_virtual_tools: int = 32
    # Phase 2 installs non-moving: an omitted option must never disable a working stock tool change
    # (roadmap phase 2: "Initial printer installation uses own_tool_commands: false").
    own_tool_commands: str = "false"
    stock_temp_policy: str = "standard"
    temp_tolerance: int = 10
    inventory_publication: str = "auto"
    moonraker_url: str = "http://127.0.0.1:7125"
    ready_band_c: float = 2.0
    job_poll_interval: float = 2.0


@dataclass
class HeadConfig:
    id: str
    extruder: str
    feed: str
    toolhead_sensor: Optional[str] = None
    nozzle: float = 0.4


@dataclass
class UnitConfig:
    id: str
    generation: str
    usb_serial: Optional[str] = None
    usb_path: Optional[str] = None
    slots: int = 4


def _choice(section, key, value, allowed):
    if value not in allowed:
        raise ConfigError("[%s] %s: %r is not one of %s" % (section, key, value, "|".join(allowed)))
    return value


def parse_config(main: Dict[str, str], heads: Dict[str, Dict[str, str]], units: Dict[str, Dict[str, str]]):
    if "printer_adapter" not in main:
        raise ConfigError("[openace] printer_adapter is required (%s)" % "|".join(ADAPTERS))
    cfg = OpenACEConfig(
        printer_adapter=_choice("openace", "printer_adapter", main["printer_adapter"], ADAPTERS),
        max_virtual_tools=int(main.get("max_virtual_tools", 32)),
        own_tool_commands=_choice("openace", "own_tool_commands", main.get("own_tool_commands", "false"),
                                  ("auto", "true", "false")),
        stock_temp_policy=_choice("openace", "stock_temp_policy", main.get("stock_temp_policy", "standard"),
                                  ("standard", "defer_same_head")),
        temp_tolerance=int(main.get("temp_tolerance", 10)),
        inventory_publication=_choice("openace", "inventory_publication", main.get("inventory_publication", "auto"),
                                      ("auto", "off")),
        moonraker_url=main.get("moonraker_url", "http://127.0.0.1:7125"),
        ready_band_c=float(main.get("ready_band_c", 2.0)),
        job_poll_interval=float(main.get("job_poll_interval", 2.0)),
    )
    if not 1 <= cfg.max_virtual_tools <= 256:
        raise ConfigError("[openace] max_virtual_tools must be 1..256")
    if not 2.0 <= cfg.job_poll_interval <= 60.0:
        raise ConfigError("[openace] job_poll_interval must be 2..60 seconds")
    if not heads:
        raise ConfigError("at least one [openace_head <id>] section is required")
    head_cfgs = []  # type: List[HeadConfig]
    for hid, v in heads.items():
        if "extruder" not in v:
            raise ConfigError("[openace_head %s] extruder is required" % hid)
        head_cfgs.append(HeadConfig(hid, v["extruder"],
                                    _choice("openace_head %s" % hid, "feed", v.get("feed", "ace"), ("ace", "direct")),
                                    v.get("toolhead_sensor") or None, float(v.get("nozzle", 0.4))))
    unit_cfgs = []  # type: List[UnitConfig]
    for uid, v in units.items():
        gen = _choice("openace_unit %s" % uid, "generation", v.get("generation", "ace2"), ("ace", "ace2"))
        if not v.get("usb_serial") and not v.get("usb_path"):
            raise ConfigError("[openace_unit %s] usb_serial or usb_path is required" % uid)
        unit_cfgs.append(UnitConfig(uid, gen, v.get("usb_serial") or None, v.get("usb_path") or None,
                                    int(v.get("slots", 4))))
    return cfg, head_cfgs, unit_cfgs


def build_topology(heads: List[HeadConfig], units: List[UnitConfig]) -> Topology:
    return Topology({h.id: Head(h.id, h.extruder, h.feed, h.toolhead_sensor) for h in heads},
                    {u.id: Unit(u.id, u.generation,
                                "usb_serial:%s" % u.usb_serial if u.usb_serial else "usb_path:%s" % u.usb_path,
                                u.slots) for u in units})
```

```python
# openace/binding/state_store.py
"""Runtime state held by the binding: default map, identities, loaded registry, unit names, revisions.

Every edit is prepared as a candidate and only applied after it has been persisted (see commands.Editor),
so this class exposes `candidate_literal()` (serialise a proposed state) separately from `apply()`.
"""
import copy
from typing import Dict, List, Optional

from ..model.loaded import FilamentIdentity, LoadedRegistry
from ..model.maps import DefaultToolMap
from ..model.persistence import PersistenceError, RuntimeState, from_document, to_document
from ..model.topology import Topology


class StateStore:
    def __init__(self, topology: Topology, max_tools: int) -> None:
        self.topology = topology
        self.default_map = DefaultToolMap(max_tools)
        self.identities = {}  # type: Dict[str, FilamentIdentity]
        self.unit_names = {}  # type: Dict[str, str]
        self.loaded = LoadedRegistry(list(topology.heads))
        self.layout = "head_major"
        self.config_revision = 0
        self.document_status = "empty"      # "empty" | "ok" | "corrupt"

    # ----- persistence -----
    def load_document(self, doc: Optional[dict]) -> List[str]:
        warnings = []  # type: List[str]
        if not doc:
            self.document_status = "empty"
            return warnings
        try:
            st = from_document(doc)
        except PersistenceError as e:
            self.document_status = "corrupt"
            return ["openace_state unreadable, starting from defaults (loaded state unknown; the stored "
                    "document is left untouched so it can be inspected): %s" % e]
        for (unit, slot), head in sorted(st.wiring.items()):
            if unit not in self.topology.units or head not in self.topology.heads:
                warnings.append("dropped wiring %s:%d -> %s (not in config)" % (unit, slot, head))
                continue
            try:
                current = [s for (u, s), h in self.topology.wiring.items() if u == unit and h == head]
                self.topology.wire(head, unit, current + [slot])
            except Exception as e:                       # TopologyError
                warnings.append("dropped wiring %s:%d -> %s: %s" % (unit, slot, head, e))
        for tool, d in sorted(st.default_map.items()):
            if self.topology.has_destination(d):
                self.default_map.assign(tool, d, self.topology)
            else:
                warnings.append("dropped default map T%d -> %s (destination no longer wired)" % (tool, d))
        self.identities = dict(st.identities)
        self.unit_names = {u: n for u, n in st.unit_names.items() if u in self.topology.units}
        for unit in sorted(set(st.unit_names) - set(self.topology.units)):
            warnings.append("dropped display name for unknown unit %s" % unit)
        for head, load in st.loads.items():
            if head in self.topology.heads:
                self.loaded.set(head, load)
        self.loaded.demote_to_persisted()
        self.layout = st.layout
        self.document_status = "ok"
        return warnings

    def snapshot(self) -> RuntimeState:
        return RuntimeState(dict(self.topology.wiring), self.default_map.assigned(), dict(self.identities),
                            self.loaded.all(), self.layout, dict(self.unit_names))

    def to_literal(self) -> str:
        return repr(to_document(self.snapshot()))

    # ----- candidate handling (used by the Editor's persist-then-swap commit) -----
    def copies(self):
        """A deep copy of everything an edit may change."""
        return (copy.deepcopy(self.topology), copy.deepcopy(self.default_map), dict(self.identities),
                dict(self.unit_names), self.layout)

    def candidate_literal(self, topology, default_map, identities, unit_names, layout) -> str:
        return repr(to_document(RuntimeState(dict(topology.wiring), default_map.assigned(), dict(identities),
                                             self.loaded.all(), layout, dict(unit_names))))

    def apply(self, topology, default_map, identities, unit_names, layout, revision: int) -> None:
        self.topology = topology
        self.default_map = default_map
        self.identities = identities
        self.unit_names = unit_names
        self.layout = layout
        self.config_revision = revision
        self.document_status = "ok"
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `.venv/bin/python -m pytest tests/binding/test_config_model.py tests/binding/test_state_store.py tests/model -v`
Expected: 13 passed in `tests/binding` (9 config + 4 state store); `tests/model` unchanged and still passing.

- [ ] **Step 5: Commit**

```bash
git add openace/binding openace/model/persistence.py tests/binding
git commit -m "feat(binding): Klipper-free config model, persisted unit names, and candidate-aware state store"
```

---

### Task 3: Editing command semantics (pure) with guards and transactional persistence

**Files:**
- Create: `openace/binding/commands.py`
- Test: `tests/binding/test_commands.py`

**Interfaces:**
- `EditResult(ok: bool, message: str)`; `NO_PERSISTENCE`, the refusal text used when `[save_variables]` is missing.
- `Editor(store, busy_heads, job_active, persist=None, read_only_reason=None)` where `persist(literal: str, revision: int)` writes the candidate and **raises** on failure. Methods return `EditResult` and, on success only, have mutated `store`: `wire`, `unwire`, `map_tool`, `unmap_tool`, `map_default`, `set_filament`, `rename_unit`.
- **Commit protocol (Global Constraint 1).** Every command computes the change on a deep copy, then `_commit` runs in this order: refuse if `read_only_reason` is set → run phase 1 `check_wiring_change` against the *proposed* topology → compute `revision = config_revision + 1` → serialise the candidate → `persist(literal, revision)` → only then `store.apply(...)`. A raising `persist` yields `EditResult(False, "persist failed, so nothing was applied: ... The in-memory configuration is unchanged; the state file's contents are unknown and openACE will not retry on its own")`. The message deliberately does **not** claim the file survived: `save_variables` rewrites it in place. The same edit retried after the cause is fixed succeeds at the same revision number.
- Read-only mode has two reasons, both refusing by name rather than silently accepting an unsaved change: `NO_PERSISTENCE` when `[save_variables]` is absent, and `CORRUPT_STATE` when the stored document could not be read — the latter clears only when `OPENACE_RESET_STATE FORCE=1` discards it.
- Unit display names live in `store.unit_names` and are part of the persisted document (Task 2), so `OPENACE_RENAME_UNIT` survives a restart.
- Color is normalized to `#RRGGBB` (accepts `RRGGBB`, `#RRGGBB`, `#RRGGBBAA` → drops alpha); invalid → rejected.

- [ ] **Step 1: Write the failing tests**

```python
# tests/binding/test_commands.py
import ast
import pytest
from openace.binding.commands import CORRUPT_STATE, NO_PERSISTENCE, Editor
from openace.model.loaded import Evidence, FilamentIdentity, HeadLoad
from openace.model.topology import Destination
from tests.binding.test_state_store import make_store


class Saver:
    """Stands in for the SAVE_VARIABLE call: records literals, can be made to fail."""
    def __init__(self):
        self.saved = []
        self.fail = None

    def __call__(self, literal, revision):
        if self.fail:
            raise RuntimeError(self.fail)
        self.saved.append((literal, revision))


def editor(busy=(), job=False, read_only=None):
    s = make_store()
    saver = Saver()
    return s, Editor(s, busy_heads=lambda: list(busy), job_active=lambda: job, persist=saver,
                     read_only_reason=read_only), saver


def test_wire_map_default_and_revision():
    s, e, saver = editor()
    assert e.wire("h0", "ace0", [0, 1]).ok
    assert e.map_default("head_major").ok
    assert s.default_map.get(0) == Destination("h0", "ace0", 0) and s.default_map.get(2) == Destination("h1")
    assert s.config_revision == 2 and [r for _, r in saver.saved] == [1, 2]


def test_rejected_edit_leaves_store_untouched():
    s, e, saver = editor()
    e.wire("h0", "ace0", [0])
    before = (dict(s.topology.wiring), s.config_revision, len(saver.saved))
    r = e.wire("h0", "ace0", [7])
    assert not r.ok and "out of range" in r.message
    assert (dict(s.topology.wiring), s.config_revision, len(saver.saved)) == before


def test_persist_failure_applies_nothing_and_says_so():
    s, e, saver = editor()
    assert e.wire("h0", "ace0", [0]).ok
    before = (dict(s.topology.wiring), s.config_revision)
    saver.fail = "No space left on device"
    r = e.map_default()
    assert not r.ok and "persist failed" in r.message and "No space left" in r.message
    # The message must not promise the file survived: save_variables rewrites it in place.
    assert "the state file's contents are unknown" in r.message
    assert "will not retry on its own" in r.message
    assert (dict(s.topology.wiring), s.config_revision) == before
    assert s.default_map.assigned() == {}
    saver.fail = None
    assert e.map_default().ok and s.config_revision == 2          # the retry succeeds at the same revision


def test_persisted_literal_is_the_candidate_not_the_live_state():
    s, e, saver = editor()
    e.wire("h0", "ace0", [0])
    doc = ast.literal_eval(saver.saved[-1][0])
    assert doc["wiring"] == [["ace0", 0, "h0"]]


def test_read_only_mode_refuses_every_edit():
    s, e, saver = editor(read_only=NO_PERSISTENCE)
    for result in (e.wire("h0", "ace0", [0]), e.map_default(), e.rename_unit("ace0", "x"),
                   e.unmap_tool(0), e.unwire("h0")):
        assert not result.ok and "save_variables" in result.message
    assert s.config_revision == 0 and saver.saved == []


def test_a_corrupt_document_also_makes_the_store_read_only():
    s, e, saver = editor(read_only=CORRUPT_STATE)
    r = e.wire("h0", "ace0", [0])
    assert not r.ok
    assert "left the stored value alone" in r.message and "OPENACE_RESET_STATE FORCE=1" in r.message
    assert s.config_revision == 0 and saver.saved == []


def test_unwire_blocked_while_loaded_or_busy_or_job():
    s, e, _ = editor(busy=["h0"])
    e.wire("h0", "ace0", [0]); e.map_default()
    r = e.unwire("h0")
    assert not r.ok and "h0" in r.message
    s2, e2, _ = editor()
    e2.wire("h0", "ace0", [0]); e2.map_default()
    s2.loaded.set("h0", HeadLoad.loaded(Destination("h0", "ace0", 0), FilamentIdentity("PLA"), Evidence.BOTH))
    assert not e2.unwire("h0").ok
    s3, e3, _ = editor(job=True)
    e3.wire("h0", "ace0", [0])
    assert not e3.unwire("h0").ok


def test_map_tool_requires_wired_destination_and_allows_sharing():
    s, e, _ = editor()
    e.wire("h0", "ace0", [1])
    assert not e.map_tool(0, "h0", "ace0", 0).ok
    assert e.map_tool(0, "h0", "ace0", 1).ok and e.map_tool(5, "h0", "ace0", 1).ok
    assert s.default_map.tools_using(Destination("h0", "ace0", 1)) == [0, 5]
    assert e.unmap_tool(5).ok and s.default_map.get(5) is None


def test_set_filament_normalizes_color_and_respects_rfid():
    s, e, _ = editor()
    e.wire("h0", "ace0", [0])
    assert e.set_filament("h0", "ace0", 0, "PLA", "ff6600", 210, 60, "", None, override=False, rfid_present=False).ok
    assert s.identities["ace0:0"].color == "#FF6600" and s.identities["ace0:0"].source == "user"
    r = e.set_filament("h0", "ace0", 0, "PETG", "#00FF00AA", 240, 80, "", 3, override=False, rfid_present=True)
    assert not r.ok and "RFID" in r.message
    assert e.set_filament("h0", "ace0", 0, "PETG", "#00FF00AA", 240, 80, "", 3, override=True, rfid_present=True).ok
    assert s.identities["ace0:0"].color == "#00FF00" and s.identities["ace0:0"].spool_id == 3
    assert not e.set_filament("h1", None, None, "ABS", "purple", 250, 100, "", None, False, False).ok
    assert e.set_filament("h1", None, None, "ABS", "#101010", 250, 100, "", None, False, False).ok
    assert s.identities["h1"].material == "ABS"


def test_rename_unit_is_persisted():
    s, e, saver = editor()
    assert e.rename_unit("ace0", "Left ACE").ok and s.unit_names["ace0"] == "Left ACE"
    assert ast.literal_eval(saver.saved[-1][0])["units"] == [{"id": "ace0", "name": "Left ACE"}]
    assert not e.rename_unit("ace9", "x").ok
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `.venv/bin/python -m pytest tests/binding/test_commands.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'openace.binding.commands'`

- [ ] **Step 3: Write minimal implementation**

```python
# openace/binding/commands.py
"""Editing command semantics (spec section 4).

Commit protocol (transactional): build a candidate state and a candidate revision, hand the SERIALISED
candidate to `persist`, and only swap the candidate into the live store if `persist` returned without
raising. A write failure therefore leaves the live, in-memory state and the revision exactly as they were,
and the caller is told why.

Three distinct failures, kept distinct because they need different answers:

1. **A malformed `openace_state` value.** The variable parsed as a Python literal but is not a document
   openACE understands. Status reports `persistence = "corrupt"`, defaults are loaded, and every editing
   command is refused until `OPENACE_RESET_STATE FORCE=1` deliberately discards it. openACE never
   overwrites the evidence on its own.
2. **An unparseable `save_variables` file.** `SaveVariables.loadVariables` raises at config time, so
   **Klipper refuses to start and openACE never loads**: there is nothing openACE can do about this case
   and it must not pretend otherwise. The user restores the file from the copy `install/install.sh` took
   before its first write (recorded in the install manifest with its sha256).
3. **A failed write.** `save_variables` rewrites the whole file in place (`open(filename, "w")` then
   `configparser.write`, klippy/extras/save_variables.py) — not an atomic replacement — so after a failure
   openACE makes **no claim about the file's contents**; it may be intact, truncated or partially written.
   openACE reports the failure, leaves the in-memory state unchanged, and does not retry automatically.

On the ZR-Ultra the file is shared with vendor state (`box_modify_t0..3`, `current_extruder`, ...), so
every openACE save rewrites the vendor's variables too; that is why case 3 is stated this plainly and why
`OPENACE_RESET_STATE` goes through `SAVE_VARIABLE`, which preserves every other variable.
"""
import re
from dataclasses import dataclass
from typing import Callable, List, Optional

from ..model.guards import check_wiring_change
from ..model.loaded import FilamentIdentity
from ..model.maps import MapError
from ..model.topology import Destination, TopologyError
from .state_store import StateStore

_COLOR = re.compile(r"^#?([0-9A-Fa-f]{6})([0-9A-Fa-f]{2})?$")

NO_PERSISTENCE = ("openACE persistence is not configured: add [save_variables] to printer.cfg "
                  "(install/install.sh reuses one if the config tree already has it, and appends one "
                  "otherwise) and restart Klipper; configuration is read-only until then")
CORRUPT_STATE = ("the stored openace_state could not be read, so openACE started from defaults and left the "
                 "stored value alone; configuration is read-only until OPENACE_RESET_STATE FORCE=1 discards "
                 "it (that rewrites only the openace_state variable and leaves every other saved variable "
                 "untouched)")


@dataclass(frozen=True)
class EditResult:
    ok: bool
    message: str


def normalize_color(text: str) -> Optional[str]:
    if not text:
        return ""
    m = _COLOR.match(text.strip())
    return "#" + m.group(1).upper() if m else None


class Editor:
    def __init__(self, store: StateStore, busy_heads: Callable[[], List[str]], job_active: Callable[[], bool],
                 persist: Optional[Callable[[str, int], None]] = None,
                 read_only_reason: Optional[str] = None) -> None:
        self.store = store
        self._busy = busy_heads
        self._job = job_active
        self._persist = persist
        self.read_only_reason = read_only_reason

    # ----- helpers -----
    def _copies(self):
        return self.store.copies()

    def _commit(self, topo, default_map, identities, unit_names, layout, msg: str) -> EditResult:
        if self.read_only_reason:
            return EditResult(False, self.read_only_reason)
        violations = check_wiring_change(topo, default_map, self.store.loaded, self._job(), self._busy())
        if violations:
            return EditResult(False, "; ".join(violations))
        revision = self.store.config_revision + 1
        if self._persist is not None:
            literal = self.store.candidate_literal(topo, default_map, identities, unit_names, layout)
            try:
                self._persist(literal, revision)
            except Exception as e:
                # No claim about the file: save_variables rewrites it in place, so it may be intact,
                # truncated or partly written. Only the in-memory state is known to be unchanged.
                return EditResult(False, "persist failed, so nothing was applied: %s. The in-memory "
                                         "configuration is unchanged; the state file's contents are "
                                         "unknown and openACE will not retry on its own" % e)
        self.store.apply(topo, default_map, identities, unit_names, layout, revision)
        return EditResult(True, msg)

    # ----- commands -----
    def wire(self, head: str, unit: str, slots: List[int]) -> EditResult:
        topo, dm, ids, names, layout = self._copies()
        try:
            topo.wire(head, unit, slots)
        except TopologyError as e:
            return EditResult(False, str(e))
        return self._commit(topo, dm, ids, names, layout, "wired %s <- %s slots %s" % (head, unit, slots))

    def unwire(self, head: str, unit: Optional[str] = None) -> EditResult:
        topo, dm, ids, names, layout = self._copies()
        try:
            topo.unwire(head, unit)
        except TopologyError as e:
            return EditResult(False, str(e))
        for tool, d in sorted(dm.assigned().items()):
            if not topo.has_destination(d):
                return EditResult(False, "T%d still maps to %s; unmap it first (OPENACE_UNMAP_TOOL)" % (tool, d))
        return self._commit(topo, dm, ids, names, layout,
                            "unwired %s%s" % (head, " from %s" % unit if unit else ""))

    def map_tool(self, tool: int, head: str, unit: Optional[str], slot: Optional[int]) -> EditResult:
        topo, dm, ids, names, layout = self._copies()
        d = Destination(head, unit, slot)
        try:
            dm.assign(tool, d, topo)
        except MapError as e:
            return EditResult(False, str(e))
        return self._commit(topo, dm, ids, names, layout, "T%d -> %s" % (tool, d))

    def unmap_tool(self, tool: int) -> EditResult:
        topo, dm, ids, names, layout = self._copies()
        dm.unassign(tool)
        return self._commit(topo, dm, ids, names, layout, "T%d unassigned" % tool)

    def map_default(self, layout: str = "head_major") -> EditResult:
        topo, dm, ids, names, _ = self._copies()
        try:
            dm.regenerate(topo, layout)
        except MapError as e:
            return EditResult(False, str(e))
        return self._commit(topo, dm, ids, names, layout,
                            "default map regenerated (%s): %d tools" % (layout, len(dm.assigned())))

    def set_filament(self, head: str, unit: Optional[str], slot: Optional[int], material: str, color: str,
                     temp: int, bed: int, name: str, spool_id: Optional[int], override: bool,
                     rfid_present: bool) -> EditResult:
        d = Destination(head, unit, slot)
        if not self.store.topology.has_destination(d):
            return EditResult(False, "%s is not a wired destination" % d)
        if rfid_present and not override:
            return EditResult(False, "%s has RFID data; add OVERRIDE=1 to replace it" % d)
        norm = normalize_color(color)
        if norm is None:
            return EditResult(False, "COLOR must be RRGGBB or #RRGGBB, got %r" % color)
        key = d.head if d.is_direct else "%s:%d" % (d.unit, d.slot)
        topo, dm, ids, names, layout = self._copies()
        ids[key] = FilamentIdentity(material, norm, int(temp), int(bed), name or "", spool_id, None, "user")
        return self._commit(topo, dm, ids, names, layout, "%s = %s %s %dC" % (d, material, norm, int(temp)))

    def rename_unit(self, unit: str, name: str) -> EditResult:
        if unit not in self.store.topology.units:
            return EditResult(False, "unknown unit %s" % unit)
        topo, dm, ids, names, layout = self._copies()
        names[unit] = name
        return self._commit(topo, dm, ids, names, layout, "%s named %r" % (unit, name))
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `.venv/bin/python -m pytest tests/binding/test_commands.py -v`
Expected: 10 passed

- [ ] **Step 5: Commit**

```bash
git add openace/binding/commands.py tests/binding/test_commands.py
git commit -m "feat(binding): editing commands commit only after the candidate persists"
```

---

### Task 4: Start-command and expectations parsers (pure)

**Files:**
- Create: `openace/binding/start_parsers.py`
- Test: `tests/binding/test_start_parsers.py`

**Interfaces:**
- `parse_openace_map(text, max_pairs=256) -> List[List[int]]`: strict JSON array of 2-int arrays, no other shape; raises `ParseError` naming the problem (not JSON, not a list, element not a 2-list, non-int, bool, negative, too many pairs, payload longer than 4096 chars). Never `eval`.
- `SlicerToolMapParams`: the parsed `MMU_SLICER_TOOL_MAP` parameters. `parse_slicer_tool_map(params) -> SlicerToolMapParams` (keys upper-case as Klipper delivers them). Value validation happens here: `PURGE_VOLUMES` entries must be finite and non-negative, `NOZZLE` must be finite, integers must parse. A `NaN`, `inf` or negative purge value is rejected by name rather than silently becoming a matrix cell.
- `expand_purge_volumes(values, n) -> List[List[float]]`: Happy Hare's shapes, returned in openACE's `[from][to]` orientation with a zero diagonal — length 1 → every off-diagonal cell; length N → per-destination column value; length N×N → HH's `[to][from]` matrix transposed; length 2N → "from" row values plus "to" column values. **Tie rule:** for N=2 the 2N and N×N shapes both have 4 values; the full matrix wins (it is what Orca emits) and the docstring says so. **`n` is bounded to 1..256 before any matrix is allocated**, and every value is re-checked for finiteness and sign, so a hostile or mis-generated `NUM_SLICER_TOOLS` cannot allocate an enormous matrix.
- `SlicerExpectations(alias_max)`: the per-job expectation state — an `ExpectationSet` plus the **declared `num_slicer_tools`, which survives across commands**. Only `RESET=1` (which clears it) or a new `NUM_SLICER_TOOLS=` declaration changes it. Orca sends the declaration once and the per-tool rows afterwards, so substituting the configured alias maximum on every later command would silently build a matrix of the wrong size.
- `apply_slicer_tool_map(state, p) -> List[str]`: validates the **whole** update into a deep-copied candidate — the tool id against the declared range, the tool count against 1..256, the purge matrix against the retained count — and replaces `state` only if every part succeeded. A rejected update leaves the previous expectations and the previous tool count exactly as they were. When a purge matrix arrives with no declaration ever made, the alias maximum is used **once**, recorded as the tool count, and reported as a warning; later commands reuse the recorded value.

- [ ] **Step 1: Write the failing tests**

```python
# tests/binding/test_start_parsers.py
import pytest
from openace.binding.start_parsers import (ParseError, SlicerExpectations, apply_slicer_tool_map,
                                           expand_purge_volumes, parse_openace_map, parse_slicer_tool_map)


def test_parse_openace_map_accepts_pairs_and_rejects_shapes():
    assert parse_openace_map("[[0,3],[1,3],[2,0]]") == [[0, 3], [1, 3], [2, 0]]
    assert parse_openace_map("[]") == []
    for bad in ["[[0,3,1]]", "[[0,\"3\"]]", "[[true,1]]", "[[-1,0]]", "{\"a\":1}", "[0,1]", "not json",
                "[" + ",".join("[%d,0]" % i for i in range(300)) + "]"]:
        with pytest.raises(ParseError):
            parse_openace_map(bad)
    with pytest.raises(ParseError, match="too long"):
        parse_openace_map("[" + "[0,1]," * 1000 + "[0,1]]")


def test_parse_slicer_tool_map_params():
    p = parse_slicer_tool_map({"RESET": "1", "NUM_SLICER_TOOLS": "3", "INITIAL_TOOL": "0",
                               "PURGE_VOLUMES": "0,100,200,100,0,300,200,300,0"})
    assert p.reset and p.num_slicer_tools == 3 and p.initial_tool == 0 and len(p.purge_volumes) == 9
    p = parse_slicer_tool_map({"TOOL": "1", "MATERIAL": "PETG", "COLOR": "00ff00", "TEMP": "240",
                               "NAME": "Example PETG", "USED": "1", "NOZZLE": "0.4", "FIRST_TEMP": "245", "BED": "80"})
    assert p.tool == 1 and p.material == "PETG" and p.temp == 240 and p.used and p.nozzle == 0.4
    assert parse_slicer_tool_map({"TOOL": "0", "AUTOMAP": "material"}).automap == "material"
    with pytest.raises(ParseError):
        parse_slicer_tool_map({"TOOL": "x"})


@pytest.mark.parametrize("raw,msg", [
    ("0,nan,1,0", "finite"),
    ("0,inf,1,0", "finite"),
    ("0,-5,1,0", "negative"),
    ("0,abc,1,0", "comma-separated"),
])
def test_bad_purge_values_are_rejected(raw, msg):
    with pytest.raises(ParseError, match=msg):
        parse_slicer_tool_map({"PURGE_VOLUMES": raw})


def test_nonfinite_nozzle_is_rejected():
    with pytest.raises(ParseError, match="finite"):
        parse_slicer_tool_map({"TOOL": "0", "NOZZLE": "nan"})


def test_expand_purge_volumes_variants():
    assert expand_purge_volumes([50.0], 2) == [[0.0, 50.0], [50.0, 0.0]]
    assert expand_purge_volumes([10.0, 20.0], 2) == [[0.0, 20.0], [10.0, 0.0]]
    m3 = expand_purge_volumes([1.0, 2.0, 3.0, 10.0, 20.0, 30.0], 3)
    assert m3[0][1] == 21.0 and m3[1][0] == 12.0 and m3[2][2] == 0.0
    assert expand_purge_volumes([1.0, 2.0, 10.0, 20.0], 2) == [[0.0, 10.0], [2.0, 0.0]]
    hh = [0.0, 100.0, 200.0, 100.0, 0.0, 300.0, 200.0, 300.0, 0.0]
    m = expand_purge_volumes(hh, 3)
    assert m[0][1] == 100.0 and m[1][2] == 300.0 and m[2][2] == 0.0
    asym = [0.0, 5.0, 7.0, 0.0]
    m = expand_purge_volumes(asym, 2)
    assert m[1][0] == 5.0 and m[0][1] == 7.0
    with pytest.raises(ParseError):
        expand_purge_volumes([1.0, 2.0, 3.0], 2)


def test_matrix_dimension_is_bounded_before_allocation():
    with pytest.raises(ParseError, match="outside 1..256"):
        expand_purge_volumes([1.0], 257)
    state = SlicerExpectations(alias_max=32)
    with pytest.raises(ParseError, match="outside 1..256"):
        apply_slicer_tool_map(state, parse_slicer_tool_map({"NUM_SLICER_TOOLS": "100000"}))
    assert state.num_slicer_tools is None


def test_num_slicer_tools_is_retained_across_commands():
    state = SlicerExpectations(alias_max=32)
    apply_slicer_tool_map(state, parse_slicer_tool_map({"RESET": "1", "NUM_SLICER_TOOLS": "2"}))
    assert state.num_slicer_tools == 2
    w = apply_slicer_tool_map(state, parse_slicer_tool_map({"PURGE_VOLUMES": "0,5,7,0"}))
    assert w == [] and state.exps.purge_volume(1, 0) == 5.0        # 2x2 matrix, not a 32-wide one
    apply_slicer_tool_map(state, parse_slicer_tool_map({"TOOL": "0", "MATERIAL": "PLA", "TEMP": "210"}))
    assert state.num_slicer_tools == 2 and state.exps.get(0).material == "PLA"
    apply_slicer_tool_map(state, parse_slicer_tool_map({"RESET": "1"}))
    assert state.num_slicer_tools is None and state.exps.get(0) is None and state.exps.declared


def test_alias_max_is_used_only_for_the_first_undeclared_purge_matrix():
    state = SlicerExpectations(alias_max=2)
    w = apply_slicer_tool_map(state, parse_slicer_tool_map({"PURGE_VOLUMES": "0,5,7,0"}))
    assert any("NUM_SLICER_TOOLS was not declared" in x for x in w) and state.num_slicer_tools == 2
    w2 = apply_slicer_tool_map(state, parse_slicer_tool_map({"PURGE_VOLUMES": "0,9,9,0"}))
    assert w2 == [] and state.exps.purge_volume(1, 0) == 9.0


def test_tool_ids_outside_the_declared_range_are_rejected():
    state = SlicerExpectations(alias_max=32)
    apply_slicer_tool_map(state, parse_slicer_tool_map({"RESET": "1", "NUM_SLICER_TOOLS": "2"}))
    with pytest.raises(ParseError, match="TOOL 5 is outside 0..1"):
        apply_slicer_tool_map(state, parse_slicer_tool_map({"TOOL": "5", "MATERIAL": "PLA"}))
    with pytest.raises(ParseError, match="outside"):
        apply_slicer_tool_map(state, parse_slicer_tool_map({"TOOL": "-1", "MATERIAL": "PLA"}))


def test_a_rejected_update_leaves_expectations_untouched():
    state = SlicerExpectations(alias_max=32)
    apply_slicer_tool_map(state, parse_slicer_tool_map({"RESET": "1", "NUM_SLICER_TOOLS": "2",
                                                        "PURGE_VOLUMES": "0,5,7,0"}))
    before = (state.num_slicer_tools, state.exps.purge_volume(1, 0), state.exps.declared)
    with pytest.raises(ParseError):
        apply_slicer_tool_map(state, parse_slicer_tool_map({"RESET": "1", "NUM_SLICER_TOOLS": "3",
                                                            "PURGE_VOLUMES": "0,5,7,0"}))
    assert (state.num_slicer_tools, state.exps.purge_volume(1, 0), state.exps.declared) == before
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `.venv/bin/python -m pytest tests/binding/test_start_parsers.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'openace.binding.start_parsers'`

- [ ] **Step 3: Write minimal implementation**

```python
# openace/binding/start_parsers.py
"""Parsers for SDCARD_PRINT_FILE OPENACE_MAP and Happy Hare's MMU_SLICER_TOOL_MAP (spec section 3)."""
import copy
import json
import math
from dataclasses import dataclass
from typing import Dict, List, Optional

from ..model.expectations import ExpectationSet, ToolExpectation

MAX_MAP_TEXT = 4096
MAX_SLICER_TOOLS = 256


class ParseError(Exception):
    pass


def parse_openace_map(text: str, max_pairs: int = 256) -> List[List[int]]:
    if len(text) > MAX_MAP_TEXT:
        raise ParseError("OPENACE_MAP payload too long (%d > %d)" % (len(text), MAX_MAP_TEXT))
    try:
        obj = json.loads(text)
    except ValueError as e:
        raise ParseError("OPENACE_MAP is not valid JSON: %s" % e)
    if not isinstance(obj, list):
        raise ParseError("OPENACE_MAP must be a JSON array of [sliced, virtual] pairs")
    if len(obj) > max_pairs:
        raise ParseError("OPENACE_MAP has %d pairs; limit %d" % (len(obj), max_pairs))
    out = []  # type: List[List[int]]
    for i, pair in enumerate(obj):
        if not isinstance(pair, list) or len(pair) != 2:
            raise ParseError("OPENACE_MAP entry %d is not a [sliced, virtual] pair" % i)
        for v in pair:
            if not isinstance(v, int) or isinstance(v, bool):
                raise ParseError("OPENACE_MAP entry %d: %r is not an integer" % (i, v))
            if v < 0:
                raise ParseError("OPENACE_MAP entry %d: negative id" % i)
        out.append([pair[0], pair[1]])
    return out


@dataclass
class SlicerToolMapParams:
    reset: bool = False
    num_slicer_tools: Optional[int] = None
    initial_tool: Optional[int] = None
    total_toolchanges: Optional[int] = None
    purge_volumes: Optional[List[float]] = None
    tool: Optional[int] = None
    material: str = ""
    color: str = ""
    name: str = ""
    temp: Optional[int] = None
    used: bool = True
    automap: Optional[str] = None
    nozzle: Optional[float] = None
    first_temp: Optional[int] = None
    bed: Optional[int] = None


def _int(params, key):
    if key not in params:
        return None
    try:
        return int(params[key])
    except ValueError:
        raise ParseError("%s=%r is not an integer" % (key, params[key]))


def _float(params, key):
    if key not in params:
        return None
    try:
        value = float(params[key])
    except ValueError:
        raise ParseError("%s=%r is not a number" % (key, params[key]))
    if not math.isfinite(value):
        raise ParseError("%s=%r is not a finite number" % (key, params[key]))
    return value


def parse_slicer_tool_map(params: Dict[str, str]) -> SlicerToolMapParams:
    p = SlicerToolMapParams()
    p.reset = str(params.get("RESET", "0")).strip() in ("1", "true", "True")
    p.num_slicer_tools = _int(params, "NUM_SLICER_TOOLS")
    p.initial_tool = _int(params, "INITIAL_TOOL")
    p.total_toolchanges = _int(params, "TOTAL_TOOLCHANGES")
    if "PURGE_VOLUMES" in params:
        values = []  # type: List[float]
        for x in str(params["PURGE_VOLUMES"]).split(","):
            if x.strip() == "":
                continue
            try:
                v = float(x)
            except ValueError:
                raise ParseError("PURGE_VOLUMES must be comma-separated numbers, got %r" % x.strip())
            if not math.isfinite(v):
                raise ParseError("PURGE_VOLUMES value %r is not finite" % x.strip())
            if v < 0:
                raise ParseError("PURGE_VOLUMES value %g is negative" % v)
            values.append(v)
        p.purge_volumes = values
    p.tool = _int(params, "TOOL")
    p.material = str(params.get("MATERIAL", ""))
    p.color = str(params.get("COLOR", ""))
    p.name = str(params.get("NAME", ""))
    p.temp = _int(params, "TEMP")
    p.used = str(params.get("USED", "1")).strip() not in ("0", "false", "False")
    p.automap = params.get("AUTOMAP")
    p.nozzle = _float(params, "NOZZLE")
    p.first_temp = _int(params, "FIRST_TEMP")
    p.bed = _int(params, "BED")
    return p


def expand_purge_volumes(values: List[float], n: int) -> List[List[float]]:
    """Happy Hare's PURGE_VOLUMES shapes, returned in openACE's [from][to] orientation with a zero diagonal.
    Shapes: 1, N, N*N (HH [to][from], transposed here), 2N (from-row values then to-column values, summed).
    For N=2 the 2N and N*N shapes are the same length; the full matrix wins because that is what Orca emits.
    `n` is bounded before any matrix is allocated and every value must be finite and non-negative."""
    if not 1 <= n <= MAX_SLICER_TOOLS:
        raise ParseError("NUM_SLICER_TOOLS %d is outside 1..%d" % (n, MAX_SLICER_TOOLS))
    for v in values:
        if not math.isfinite(v):
            raise ParseError("PURGE_VOLUMES contains a non-finite value")
        if v < 0:
            raise ParseError("PURGE_VOLUMES contains a negative value (%g)" % v)
    if len(values) not in (1, n, n * n, 2 * n):
        raise ParseError("PURGE_VOLUMES has %d values; expected 1, %d, %d or %d" % (len(values), n, 2 * n, n * n))
    m = [[0.0] * n for _ in range(n)]
    if len(values) == 1:
        for f in range(n):
            for t in range(n):
                m[f][t] = 0.0 if f == t else values[0]
    elif len(values) == n:
        for f in range(n):
            for t in range(n):
                m[f][t] = 0.0 if f == t else values[t]
    elif len(values) == n * n:                   # checked before 2N: for N=2 both have 4 values and the matrix wins
        for t in range(n):                       # HH is [to][from]
            for f in range(n):
                m[f][t] = 0.0 if f == t else values[t * n + f]
    else:                                        # 2N
        for f in range(n):
            for t in range(n):
                m[f][t] = 0.0 if f == t else values[f] + values[n + t]
    return m


class SlicerExpectations:
    """Expectations plus the declared slicer tool count, which survives across MMU_SLICER_TOOL_MAP commands."""

    def __init__(self, alias_max: int) -> None:
        self.alias_max = alias_max
        self.exps = ExpectationSet()
        self.num_slicer_tools = None  # type: Optional[int]

    def clear(self) -> None:
        self.exps = ExpectationSet()
        self.num_slicer_tools = None


def apply_slicer_tool_map(state: SlicerExpectations, p: SlicerToolMapParams) -> List[str]:
    """Validate the whole update into a candidate, then replace `state`. A rejected update changes nothing."""
    candidate = copy.deepcopy(state)
    warnings = []  # type: List[str]
    if p.reset:
        candidate.exps.reset(declared=True)
        candidate.num_slicer_tools = None
    if p.num_slicer_tools is not None:
        if not 1 <= p.num_slicer_tools <= MAX_SLICER_TOOLS:
            raise ParseError("NUM_SLICER_TOOLS %d is outside 1..%d" % (p.num_slicer_tools, MAX_SLICER_TOOLS))
        candidate.num_slicer_tools = p.num_slicer_tools
    if p.tool is not None:
        limit = candidate.num_slicer_tools or candidate.alias_max
        if not 0 <= p.tool < limit:
            raise ParseError("TOOL %d is outside 0..%d" % (p.tool, limit - 1))
        candidate.exps.set(ToolExpectation(p.tool, p.material, p.color, p.temp or 0, p.name, p.used,
                                           p.nozzle, p.first_temp, p.bed))
    if p.purge_volumes is not None:
        n = candidate.num_slicer_tools
        if n is None:
            n = min(candidate.alias_max, MAX_SLICER_TOOLS)
            candidate.num_slicer_tools = n
            warnings.append("NUM_SLICER_TOOLS was not declared; assuming %d for this job" % n)
        candidate.exps.set_purge_volumes(expand_purge_volumes(p.purge_volumes, n))
    state.exps = candidate.exps
    state.num_slicer_tools = candidate.num_slicer_tools
    return warnings
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `.venv/bin/python -m pytest tests/binding/test_start_parsers.py -v`
Expected: 13 passed

- [ ] **Step 5: Commit**

```bash
git add openace/binding/start_parsers.py tests/binding/test_start_parsers.py
git commit -m "feat(binding): OPENACE_MAP and MMU_SLICER_TOOL_MAP parsers with a retained tool count and bounded purge matrix"
```

---

### Task 5: Tool-command ownership decision (pure)

**Files:**
- Create: `openace/binding/ownership.py`
- Test: `tests/binding/test_ownership.py`

**Interfaces:**
- `Ownership(own, reason, vendor_handlers: Dict[int, str], conflicts: List[str])` where `vendor_handlers` maps head index → the preserved private name (`_OPENACE_VENDOR_T<h>`).
- `VendorMacro(name, source)`; `recognize_vendor(adapter, macros, head_count, registered=None) -> (bool, reason)`. `zr_ultra` reads macro bodies: each `T<h>` must contain `_CHANGE_TOOL`. **The U1 has no macro body to read** — its `T0`..`T3` are native handlers — so it is recognised from the command **registry** instead: `SDCARD_PRINT_FILE_WITH_PARAMETERS` and at least one `SM_PRINT_*` registered, and `T0..T<head_count-1>` registered *without* a `gcode_macro` section.
- `auto_takeover_block(adapter) -> Optional[str]`: **recognising a printer is not the same as understanding its tool commands.** On the U1 the native handlers come from an unidentified vendor module, so `own_tool_commands: auto` resolves to not-owned with "native T handlers of unverified provenance"; taking them over stays an explicit `own_tool_commands: true`.
- `unrecognised_alias_macros(adapter, macros, head_count, max_tools) -> List[str]`: alias macros above the head count that a takeover would replace but openACE cannot identify. The match is **whole-body**: `normalise_macro_body` strips comments and blank lines, and what remains must `fullmatch` exactly `SWITCH_OF_EXTENDED_EXTRUDER INDEX=<n>` with the matching index. A body that switches the extruder *and does something else* — an `M118` either side of it, say — is not a plain alias, and openACE would be silently discarding that something else, so it refuses. Anything unidentifiable, on any adapter, refuses the takeover with the list.
- `preserved_tool_indices(registered, macros, max_tools) -> List[int]`: every `n` whose `T<n>` would be moved aside, and therefore every private name openACE would create.
- `names_openace_would_take(head_count, max_tools, registered, macros) -> List[str]`: every name **taking over `T<n>`** would replace or register — the public `T0..T<max_tools-1>` **and `_OPENACE_VENDOR_T<n>` for every preserved index**, which is all 32 on a U1-shaped registry, not just the heads. Happy Hare names are deliberately **not** here; see `decide_command_registration` below.
- `find_conflicts(registered, head_count, max_tools, macros) -> List[str]`: of those names, the ones already held by something openACE must not overwrite. `registered` maps an existing command name to its origin: `ORIGIN_VENDOR` (a `gcode_macro` object of that name exists), `ORIGIN_OPENACE` (a previous openACE registration in this klippy process) or `ORIGIN_OTHER`. The origin exemptions are for **public** names only: a `T<h>` at or below the head count is the printer's own tool command whatever registered it, and a macro-backed alias above it is judged by `unrecognised_alias_macros`. A **private** `_OPENACE_VENDOR_T<n>` is a conflict whatever holds it — a vendor macro sitting there is as fatal as anyone else's handler, because that is exactly where openACE is about to put the handler it is preserving, and only openACE's own earlier registration is safe to replace.
- `decide_ownership(mode, afc_present, adapter, macros, head_count, max_tools, registered=None) -> Ownership`: `mode="false"` → never own. Otherwise **the conflict scan runs first and refuses in every mode, forced included**, listing the names. Then unidentifiable alias macros refuse in every mode. Then `mode="true"` owns and fills `vendor_handlers` for **every** `T<n>` that is currently registered or backed by a macro — not just the heads — so a U1 takeover preserves all 32 originals, native handlers and alias macros alike; `mode="auto"` owns only when no AFC object is present and the vendor macros are recognised, and otherwise declines with a reason naming why.
- `decide_command_registration(candidates, registered, blocked=None) -> (to_register, {name: reason})`: the **separate** decision, taken one name at a time. A name is declined when another handler already holds it, or when `blocked` gives a reason (a Happy Hare name while an `mmu` object exists belongs to Happy Hare whether or not it is registered yet). Conflating this with `T<n>` ownership was a real bug in both directions: openACE declined `T<n>` because somebody owned `MMU_SLICER_TOOL_MAP`, and then registered that name anyway.
- `mode` defaults to `false` through `OpenACEConfig` (Task 2). Recognition never decides on substrings of the *command name*; it reads the macro body from `configfile` settings and the registration table from the dispatcher.

- [ ] **Step 1: Write the failing tests**

```python
# tests/binding/test_ownership.py
from openace.binding.ownership import (ORIGIN_OPENACE, ORIGIN_OTHER, ORIGIN_VENDOR, VendorMacro,
                                       auto_takeover_block, decide_ownership, find_conflicts,
                                       names_openace_would_take, normalise_macro_body, recognize_vendor,
                                       unrecognised_alias_macros)

ZR = {"T%d" % i: VendorMacro("T%d" % i, "{%% set t = printer.save_variables.variables.box_modify_t%d %%}\n_CHANGE_TOOL T={t}" % i) for i in range(4)}
VENDOR_REG = {"T%d" % i: ORIGIN_VENDOR for i in range(4)}

# A U1 as Moonraker actually reports it (docs/research/target-environments.md, probed 2026-09-16):
# T0..T3 are NATIVE registered handlers with no gcode_macro section; T4..T31 are alias macros.
U1_ALIASES = {"T%d" % n: VendorMacro("T%d" % n, "SWITCH_OF_EXTENDED_EXTRUDER INDEX=%d" % n) for n in range(4, 32)}
U1_REG = dict({"T%d" % i: ORIGIN_OTHER for i in range(4)},
              **{"T%d" % n: ORIGIN_VENDOR for n in range(4, 32)})
U1_REG.update({"SDCARD_PRINT_FILE_WITH_PARAMETERS": ORIGIN_OTHER,
               "SM_PRINT_EXTRUDER_PREHEAT": ORIGIN_VENDOR,
               "SM_PRINT_PREEXTRUDE": ORIGIN_VENDOR})


def test_recognizes_zr_by_macro_body():
    assert recognize_vendor("zr_ultra", ZR, 4) == (True, "recognized 4 ZR-Ultra _CHANGE_TOOL macros")
    ok, why = recognize_vendor("zr_ultra", {"T0": VendorMacro("T0", "G28")}, 4)
    assert not ok and "T0" in why


def test_recognizes_u1_by_its_command_registry():
    """The U1's T0..T3 have no macro body to read, so the fingerprint is the registry itself."""
    ok, why = recognize_vendor("u1", U1_ALIASES, 4, U1_REG)
    assert ok and "command registry" in why and "native T0..T3" in why
    without_vendor_start = {k: v for k, v in U1_REG.items() if k != "SDCARD_PRINT_FILE_WITH_PARAMETERS"}
    ok, why = recognize_vendor("u1", U1_ALIASES, 4, without_vendor_start)
    assert not ok and "SDCARD_PRINT_FILE_WITH_PARAMETERS" in why
    without_sm = {k: v for k, v in U1_REG.items() if not k.startswith("SM_PRINT_")}
    assert recognize_vendor("u1", U1_ALIASES, 4, without_sm)[0] is False
    no_t2 = {k: v for k, v in U1_REG.items() if k != "T2"}
    ok, why = recognize_vendor("u1", U1_ALIASES, 4, no_t2)
    assert not ok and "T2 is not a registered command" in why
    as_macro = dict(U1_ALIASES); as_macro["T0"] = VendorMacro("T0", "anything")
    ok, why = recognize_vendor("u1", as_macro, 4, U1_REG)
    assert not ok and "native handlers" in why


def test_auto_never_takes_over_the_u1():
    """Recognising the printer is not the same as understanding its tool commands."""
    o = decide_ownership("auto", False, "u1", U1_ALIASES, 4, 32, U1_REG)
    assert not o.own and "unverified provenance" in o.reason and "command registry" in o.reason
    assert auto_takeover_block("zr_ultra") is None


def test_forced_takeover_on_the_u1_preserves_every_replaced_handler():
    o = decide_ownership("true", False, "u1", U1_ALIASES, 4, 32, U1_REG)
    assert o.own and "forced" in o.reason
    assert o.vendor_handlers == {n: "_OPENACE_VENDOR_T%d" % n for n in range(32)}   # natives AND aliases


def test_an_unrecognised_alias_macro_refuses_takeover():
    macros = dict(U1_ALIASES)
    macros["T7"] = VendorMacro("T7", "G28 ; somebody's own macro")
    expected = ["T7 (body is not exactly SWITCH_OF_EXTENDED_EXTRUDER INDEX=7)"]
    assert unrecognised_alias_macros("u1", macros, 4, 32) == expected
    for mode in ("auto", "true"):
        o = decide_ownership(mode, False, "u1", macros, 4, 32, U1_REG)
        assert not o.own and o.conflicts == expected
    # A mismatched index is just as wrong as a different command.
    macros["T7"] = VendorMacro("T7", "SWITCH_OF_EXTENDED_EXTRUDER INDEX=9")
    assert unrecognised_alias_macros("u1", macros, 4, 32) == expected


def test_alias_recognition_is_a_whole_body_match():
    """A body that switches the extruder AND does something else is not a plain alias: openACE would be
    discarding that something else."""
    macros = dict(U1_ALIASES)
    macros["T7"] = VendorMacro("T7", "M118 changing to 7\nSWITCH_OF_EXTENDED_EXTRUDER INDEX=7\nM118 done")
    assert unrecognised_alias_macros("u1", macros, 4, 32) == \
        ["T7 (body is not exactly SWITCH_OF_EXTENDED_EXTRUDER INDEX=7)"]
    assert not decide_ownership("true", False, "u1", macros, 4, 32, U1_REG).own
    # Comments and blank lines around the one real command are still a plain alias.
    macros["T7"] = VendorMacro("T7", "; select head 7\n\n  SWITCH_OF_EXTENDED_EXTRUDER INDEX=7   ; go\n\n")
    assert unrecognised_alias_macros("u1", macros, 4, 32) == []
    assert decide_ownership("true", False, "u1", macros, 4, 32, U1_REG).own
    assert normalise_macro_body("; a\n\nG28 ; trailing\n# b\n") == "G28"


def test_an_alias_macro_on_an_adapter_with_no_known_alias_form_refuses():
    macros = dict(ZR); macros["T5"] = VendorMacro("T5", "G28")
    reg = dict(VENDOR_REG); reg["T5"] = ORIGIN_VENDOR
    o = decide_ownership("auto", False, "zr_ultra", macros, 4, 32, reg)
    assert not o.own and o.conflicts == ["T5 (an unrecognised gcode_macro)"]


def test_auto_declines_with_afc_or_unknown_macros():
    o = decide_ownership("auto", True, "zr_ultra", ZR, 4, 32, VENDOR_REG)
    assert not o.own and "AFC" in o.reason
    o = decide_ownership("auto", False, "zr_ultra", {}, 4, 32, {})
    assert not o.own and "T0" in o.reason
    o = decide_ownership("auto", False, "zr_ultra", ZR, 4, 32, VENDOR_REG)
    assert o.own and o.vendor_handlers == {i: "_OPENACE_VENDOR_T%d" % i for i in range(4)}


def test_forced_modes_preserve_vendor_handlers():
    assert not decide_ownership("false", False, "zr_ultra", ZR, 4, 32, VENDOR_REG).own
    o = decide_ownership("true", True, "zr_ultra", ZR, 4, 32, VENDOR_REG)
    assert o.own and "forced" in o.reason
    assert o.vendor_handlers == {i: "_OPENACE_VENDOR_T%d" % i for i in range(4)}   # forced still preserves


def test_alias_T_held_by_another_add_on_is_refused():
    reg = dict(VENDOR_REG); reg["T9"] = ORIGIN_OTHER
    o = decide_ownership("auto", False, "zr_ultra", ZR, 4, 32, reg)
    assert not o.own and o.conflicts == ["T9 (held by other)"] and "T9" in o.reason
    assert not decide_ownership("true", False, "zr_ultra", ZR, 4, 32, reg).own   # forced does not clobber either


def test_private_name_collision_is_refused_in_every_mode():
    reg = dict(VENDOR_REG); reg["_OPENACE_VENDOR_T2"] = ORIGIN_OTHER
    for mode in ("auto", "true"):
        o = decide_ownership(mode, False, "zr_ultra", ZR, 4, 32, reg)
        assert not o.own and len(o.conflicts) == 1
        assert o.conflicts[0].startswith("_OPENACE_VENDOR_T2 (held by other")


def test_every_private_destination_is_preflighted_not_just_the_heads():
    """openACE preserves T0..T31 on a U1, so it would create 32 private names; all of them are checked."""
    names = names_openace_would_take(4, 32, U1_REG, U1_ALIASES)
    assert [n for n in names if n.startswith("_OPENACE_VENDOR_T")] == \
        ["_OPENACE_VENDOR_T%d" % n for n in range(32)]
    # Nothing is preserved where nothing is registered, so no private name is claimed either.
    assert [n for n in names_openace_would_take(4, 32, VENDOR_REG, ZR) if n.startswith("_OPENACE_VENDOR_T")] == \
        ["_OPENACE_VENDOR_T%d" % n for n in range(4)]


def test_a_private_name_is_a_conflict_whatever_holds_it():
    """A vendor macro at a private name is just as fatal as anyone else's handler: that is exactly where
    openACE is about to put the handler it is preserving."""
    as_macro = dict(U1_REG); as_macro["_OPENACE_VENDOR_T7"] = ORIGIN_VENDOR
    conflicts = find_conflicts(as_macro, 4, 32, U1_ALIASES)
    assert conflicts == ["_OPENACE_VENDOR_T7 (held by vendor_macro; that is where openACE would preserve "
                         "the original handler)"]
    for mode in ("auto", "true"):
        assert not decide_ownership(mode, False, "u1", U1_ALIASES, 4, 32, as_macro).own
    as_native = dict(U1_REG); as_native["_OPENACE_VENDOR_T0"] = ORIGIN_OTHER
    assert find_conflicts(as_native, 4, 32, U1_ALIASES)[0].startswith("_OPENACE_VENDOR_T0 (held by other")
    assert not decide_ownership("true", False, "u1", U1_ALIASES, 4, 32, as_native).own
    # A public vendor alias is still excused; the exemption applies only to public names.
    assert find_conflicts(U1_REG, 4, 32, U1_ALIASES) == []


def test_a_happy_hare_collision_does_not_block_T_ownership():
    """Command registration is a separate decision (see below): somebody else owning
    MMU_SLICER_TOOL_MAP says nothing about whether openACE may take T<n>."""
    reg = dict(VENDOR_REG); reg["MMU_SLICER_TOOL_MAP"] = ORIGIN_OTHER
    o = decide_ownership("auto", False, "zr_ultra", ZR, 4, 32, reg)
    assert o.own and o.conflicts == []
    assert "MMU_SLICER_TOOL_MAP" not in find_conflicts(reg, 4, 32)


def test_openace_own_previous_registration_is_not_a_conflict():
    reg = dict(VENDOR_REG); reg["T9"] = ORIGIN_OPENACE; reg["_OPENACE_VENDOR_T0"] = ORIGIN_OPENACE
    assert find_conflicts(reg, 4, 32) == []
    assert decide_ownership("auto", False, "zr_ultra", ZR, 4, 32, reg).own


def test_command_registration_is_decided_per_name_and_independently_of_T_ownership():
    from openace.binding.ownership import HH_COMMANDS, decide_command_registration
    # Nothing holds the name: openACE registers it.
    to_register, declined = decide_command_registration(HH_COMMANDS, VENDOR_REG)
    assert to_register == list(HH_COMMANDS) and declined == {}
    # Somebody else holds it: openACE declines that ONE name and says why.
    reg = dict(VENDOR_REG); reg["MMU_SLICER_TOOL_MAP"] = ORIGIN_OTHER
    to_register, declined = decide_command_registration(HH_COMMANDS, reg)
    assert to_register == [] and "already registered by other" in declined["MMU_SLICER_TOOL_MAP"]
    # An mmu object blocks the name whether or not it is registered yet.
    to_register, declined = decide_command_registration(
        HH_COMMANDS, VENDOR_REG, blocked={"MMU_SLICER_TOOL_MAP": "an mmu object exists"})
    assert to_register == [] and declined["MMU_SLICER_TOOL_MAP"] == "an mmu object exists"
    # openACE's own earlier registration is not a conflict (re-entrant install).
    reg = dict(VENDOR_REG); reg["MMU_SLICER_TOOL_MAP"] = ORIGIN_OPENACE
    assert decide_command_registration(HH_COMMANDS, reg)[0] == list(HH_COMMANDS)
    # ... and it is decided independently of whether openACE owns T<n>.
    assert decide_ownership("auto", False, "zr_ultra", ZR, 4, 32, reg).own
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `.venv/bin/python -m pytest tests/binding/test_ownership.py -v`
Expected: FAIL with `ModuleNotFoundError`

- [ ] **Step 3: Write minimal implementation**

```python
# openace/binding/ownership.py
"""Decide whether openACE owns T<n> (spec section 2 'Ownership of T<n>'), and which commands it registers.

Two independent decisions live here, and conflating them was a real bug:

  * `decide_ownership` answers "does openACE take over T<n>?". It inspects every command name openACE
    would replace or register before any registration changes, and refuses if any of them is held by a
    handler that is neither the recognised vendor tool macro nor openACE's own. Forced mode still
    preserves the vendor handlers and still refuses on a private-name collision.
  * `decide_command_registration` answers "which of these command names may openACE register?", one name
    at a time. Declining to own T<n> must not make openACE register a Happy Hare command somebody else
    already owns, and declining that command must not stop openACE loading.
"""
import re
from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Mapping, Optional, Tuple

VENDOR_PREFIX = "_OPENACE_VENDOR_T"
HH_COMMANDS = ("MMU_SLICER_TOOL_MAP",)

# Origins a caller reports for an already-registered command name.
ORIGIN_VENDOR = "vendor_macro"   # a gcode_macro object of that name exists (the vendor's T<h>)
ORIGIN_OPENACE = "openace"       # registered by a previous openACE session in this klippy process
ORIGIN_OTHER = "other"           # anything else: another extra, another add-on, an unknown macro


@dataclass
class VendorMacro:
    name: str
    source: str


@dataclass
class Ownership:
    own: bool
    reason: str
    vendor_handlers: Dict[int, str] = field(default_factory=dict)
    conflicts: List[str] = field(default_factory=list)


_SIGNATURES = {
    "zr_ultra": ("_CHANGE_TOOL",),
}

# The U1's T0..T3 are registered commands with NO gcode_macro section, so there is no body to read
# (docs/research/target-environments.md: `printer/objects/query?gcode` -> gcode.commands lists T0..T3,
# M104, M109, SDCARD_PRINT_FILE_WITH_PARAMETERS and many SM_PRINT_* with `{}`). The printer is therefore
# recognised from the command REGISTRY instead.
U1_REGISTRY_MARKERS = ("SDCARD_PRINT_FILE_WITH_PARAMETERS",)
U1_MACRO_PREFIX = "SM_PRINT_"
# T4..T31 on the U1 are macros whose WHOLE body is this one command; anything else is somebody's own
# macro. Matching a line anywhere in the body is not enough: a body that switches the extruder AND does
# something else is not a plain alias, and openACE would be discarding that something else.
U1_ALIAS_BODY = re.compile(r"SWITCH_OF_EXTENDED_EXTRUDER\s+INDEX\s*=\s*(\d+)", re.I)


def normalise_macro_body(source):
    """The macro body with comments and blank lines removed, for whole-body comparison.

    Klipper G-code treats `;` and `#` as comment introducers, so both a full-line comment and a trailing
    one are dropped; what remains is the commands the macro actually runs.
    """
    lines = []
    for raw in (source or "").splitlines():
        line = re.split(r"[;#]", raw, 1)[0].strip()
        if line:
            lines.append(line)
    return "\n".join(lines)


def recognize_vendor(adapter: str, macros: Dict[str, VendorMacro], head_count: int,
                     registered: Mapping[str, str] = None) -> Tuple[bool, str]:
    """Is this the printer the adapter says it is? `registered` is the command registry, needed where the
    vendor tool commands are native handlers rather than macros."""
    registered = registered or {}
    if adapter == "u1":
        return _recognize_u1(macros, head_count, registered)
    needles = _SIGNATURES.get(adapter, ())
    for h in range(head_count):
        m = macros.get("T%d" % h)
        if m is None:
            return False, "no vendor macro T%d found" % h
        if not any(n in m.source for n in needles):
            return False, "T%d does not look like a %s vendor macro (expected one of %s)" % (h, adapter, needles)
    label = {"zr_ultra": "ZR-Ultra _CHANGE_TOOL"}.get(adapter, adapter)
    return True, "recognized %d %s macros" % (head_count, label)


def _recognize_u1(macros, head_count, registered):
    missing = [name for name in U1_REGISTRY_MARKERS if name not in registered]
    if missing:
        return False, "no %s command is registered, so this does not look like a U1" % ", ".join(missing)
    if not any(name.startswith(U1_MACRO_PREFIX) for name in registered):
        return False, "no %s* macros are registered, so this does not look like a U1" % U1_MACRO_PREFIX
    for h in range(head_count):
        name = "T%d" % h
        if name not in registered:
            return False, "%s is not a registered command" % name
        if name in macros:
            return False, ("%s is a gcode_macro; the U1's tool commands are native handlers, so this "
                           "printer does not match the U1 fingerprint" % name)
    return True, ("recognized a U1 by its command registry (%s plus %s* macros, native T0..T%d)"
                  % (", ".join(U1_REGISTRY_MARKERS), U1_MACRO_PREFIX, head_count - 1))


def auto_takeover_block(adapter: str) -> Optional[str]:
    """Why automatic takeover is refused even on a recognised printer.

    The U1's T0..T3 are registered by an unidentified vendor module - `gcode.commands` shows the names
    with no help text and there is no macro body to read, so which module owns them is unknown until the
    printer can be inspected over SSH. Recognising the printer is not the same as understanding what its
    tool commands do, and openACE will not take those over by itself.
    """
    if adapter == "u1":
        return ("declined: this printer's native T handlers are of unverified provenance (no gcode_macro "
                "body to read); set own_tool_commands: true to take them over deliberately")
    return None


def unrecognised_alias_macros(adapter: str, macros: Dict[str, VendorMacro], head_count: int,
                              max_tools: int) -> List[str]:
    """Alias macros above the head count that taking over T<n> would replace but openACE cannot identify.

    On the U1, T4..T31 are macros whose body is `SWITCH_OF_EXTENDED_EXTRUDER INDEX=<n>`; that exact form is
    recognised and preserved. Anything else at those names belongs to somebody else.
    """
    out = []  # type: List[str]
    for n in range(head_count, max_tools):
        macro = macros.get("T%d" % n)
        if macro is None:
            continue
        if adapter == "u1":
            body = normalise_macro_body(macro.source)
            m = U1_ALIAS_BODY.fullmatch(body)
            if m is not None and int(m.group(1)) == n:
                continue
            out.append("T%d (body is not exactly SWITCH_OF_EXTENDED_EXTRUDER INDEX=%d)" % (n, n))
        else:
            out.append("T%d (an unrecognised gcode_macro)" % n)
    return out


def preserved_tool_indices(registered: Mapping[str, str], macros: Mapping[str, VendorMacro],
                           max_tools: int) -> List[int]:
    """Every n whose `T<n>` openACE would move aside, and therefore every private name it would create."""
    return [n for n in range(max_tools) if ("T%d" % n) in registered or ("T%d" % n) in macros]


def names_openace_would_take(head_count: int, max_tools: int, registered: Mapping[str, str] = None,
                             macros: Mapping[str, VendorMacro] = None) -> List[str]:
    """Names taking over T<n> would replace or register: the public `T<n>` aliases, and the private
    `_OPENACE_VENDOR_T<n>` DESTINATION for every handler that would be preserved - which on a U1-shaped
    registry is all 32, not just the heads. Happy Hare command names are NOT here: whether openACE
    registers those is `decide_command_registration`'s decision, one name at a time."""
    return (["T%d" % n for n in range(max_tools)]
            + [VENDOR_PREFIX + str(n)
               for n in preserved_tool_indices(registered or {}, macros or {}, max_tools)])


def find_conflicts(registered: Mapping[str, str], head_count: int, max_tools: int,
                   macros: Mapping[str, VendorMacro] = None) -> List[str]:
    """Names openACE would replace or register that are held by something else. `registered` maps an
    existing command name to one of ORIGIN_VENDOR / ORIGIN_OPENACE / ORIGIN_OTHER.

    `T0..T<head_count-1>` are the printer's own tool commands whatever their origin - a gcode_macro on the
    ZR-Ultra, a native handler registered by a vendor module on the U1 - so they are preserved, not
    refused; whether they look right at all is `recognize_vendor`'s decision. A public alias ABOVE the head
    count backed by a gcode_macro is judged by `unrecognised_alias_macros`, which can identify the vendor
    forms.

    A PRIVATE name is different: `_OPENACE_VENDOR_T<n>` is where openACE puts the handler it is preserving,
    so anything already sitting there would be destroyed by the very act of preserving. Origin buys no
    exemption at those names - a vendor macro called `_OPENACE_VENDOR_T7` is just as fatal as anyone
    else's handler - and only openACE's own earlier registration is safe to replace.
    """
    vendor_tools = set("T%d" % h for h in range(head_count))
    conflicts = []  # type: List[str]
    for name in names_openace_would_take(head_count, max_tools, registered, macros):
        origin = registered.get(name)
        if origin is None or origin == ORIGIN_OPENACE:
            continue
        if name.startswith(VENDOR_PREFIX):
            conflicts.append("%s (held by %s; that is where openACE would preserve the original handler)"
                             % (name, origin))
            continue
        if name in vendor_tools:
            continue                          # the vendor's own tool command, preserved on purpose
        if origin == ORIGIN_VENDOR:
            continue                          # a macro alias: unrecognised_alias_macros decides
        conflicts.append("%s (held by %s)" % (name, origin))
    return conflicts


def decide_command_registration(candidates: Iterable[str], registered: Mapping[str, str],
                                blocked: Mapping[str, str] = None) -> Tuple[List[str], Dict[str, str]]:
    """Split `candidates` into the names openACE may register and the ones it must leave alone.

    A name is declined when another handler already holds it (anything but openACE's own earlier
    registration), or when `blocked` gives a reason for it — e.g. a Happy Hare name while an `mmu` object
    exists, where the command belongs to Happy Hare whether or not it is registered yet. Returns
    (to_register, {name: reason}); the reasons are shown in status so a decline is visible, not silent.
    """
    blocked = blocked or {}
    to_register = []  # type: List[str]
    declined = {}     # type: Dict[str, str]
    for name in candidates:
        if name in blocked:
            declined[name] = blocked[name]
            continue
        origin = registered.get(name)
        if origin is not None and origin != ORIGIN_OPENACE:
            declined[name] = "already registered by %s; openACE will not replace it" % origin
            continue
        to_register.append(name)
    return to_register, declined


def decide_ownership(mode: str, afc_present: bool, adapter: str, macros: Dict[str, VendorMacro],
                     head_count: int, max_tools: int, registered: Mapping[str, str] = None) -> Ownership:
    registered = registered or {}
    recognized, why = recognize_vendor(adapter, macros, head_count, registered)
    # EVERY name openACE would replace is preserved, not just the ones backed by a macro: on the U1 the
    # tool commands are native handlers and T4..T31 are alias macros, and all 32 must survive a takeover.
    handlers = {n: VENDOR_PREFIX + str(n) for n in range(max_tools)
                if "T%d" % n in registered or "T%d" % n in macros}
    if mode == "false":
        return Ownership(False, "own_tool_commands: false")
    conflicts = find_conflicts(registered, head_count, max_tools, macros)
    if conflicts:
        return Ownership(False, "declined: these commands are already registered by something else and openACE "
                                "would overwrite them: %s" % ", ".join(conflicts), conflicts=conflicts)
    unknown = unrecognised_alias_macros(adapter, macros, head_count, max_tools)
    if unknown:
        return Ownership(False, "declined: openACE would replace tool aliases it cannot identify: %s"
                                % ", ".join(unknown), conflicts=unknown)
    if mode == "true":
        return Ownership(True, "forced by own_tool_commands: true (%s)" % why, handlers)
    if afc_present:
        return Ownership(False, "declined: an AFC object is present; use OPENACE_SELECT or set own_tool_commands explicitly")
    if not recognized:
        return Ownership(False, "declined: %s; set own_tool_commands: true to force" % why)
    blocked = auto_takeover_block(adapter)
    if blocked:
        return Ownership(False, "%s (%s)" % (blocked, why))
    return Ownership(True, why, handlers)
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `.venv/bin/python -m pytest tests/binding/test_ownership.py -v`
Expected: 16 passed

- [ ] **Step 5: Commit**

```bash
git add openace/binding/ownership.py tests/binding/test_ownership.py
git commit -m "feat(binding): ownership decision refuses before it would clobber any registered command"
```

---

### Task 6: lane_data publisher (pure, injectable transport)

**Files:**
- Create: `openace/binding/publisher.py`
- Test: `tests/binding/test_publisher.py`

**Interfaces:**
- `Transport`: `get_namespace(ns) -> Dict[str, dict]`, `post_item(ns, key, value)`, `delete_item(ns, key)`, raising `TransportError`. `UrllibTransport(base_url, timeout_s=3.0)` implements it against Moonraker's `/server/database/item`.
- `PublishResult(revision, ok, error, foreign_keys, declined, retry_after, generation)`.
- `LaneDataPublisher(transport, run_in_thread, on_result, afc_present=False, generation=0)`:
  - `request(rows, revision)` coalesces: only the newest snapshot is ever sent, and a request arriving while a send is in flight replaces the pending one. One worker at a time, one pending snapshot.
  - **Worker order is read → decide → write.** It reads the namespace, computes the foreign keys, evaluates `check_conflict(foreign_keys, afc_present)` and, if the namespace belongs to someone else, returns a `declined` result **having written and deleted nothing**. Only after the ownership decision does it post changed rows and delete stale `openace_tool_*` keys; keys without that prefix are never touched.
  - **Threading (Global Constraint 3).** The worker touches only the transport. It creates no timer and calls nothing on the reactor or the printer. A failure returns `retry_after` (2 s, 4 s, 6 s, then `None`); the binding arms that timer in the reactor thread and calls `retry()` from it.
  - **Cancellation is checked between network operations, not only at the start.** `stop()` can land while a request is in flight, so the worker re-checks before each write: a stop during the namespace GET yields zero mutations, and a stop between writes lets the in-flight request finish but begins no further one. A stopped publisher never writes another row.
  - **Generation and stop.** Every result carries the publisher's `generation`; the binding drops results from a superseded instance. `stop(reason)` (decline, `klippy:disconnect`, `klippy:shutdown`) makes `request()` and `retry()` no-ops, so nothing is queued or retried after the publisher is finished, and a decline stops the publisher from inside the worker.
- `check_conflict(foreign_keys, afc_present) -> Optional[str]`: the decline reason when foreign rows exist and an AFC object is present.
- **Revision guard (applied by the binding, Task 9).** A result marks publication `current` only when its revision equals the newest revision requested; an older result that lands late never marks newer pending inventory current.

- [ ] **Step 1: Write the failing tests**

```python
# tests/binding/test_publisher.py
from openace.binding.publisher import LaneDataPublisher, TransportError, check_conflict


class MemTransport:
    def __init__(self, fail_times=0):
        self.ns = {"lane_data": {}}
        self.fail_times = fail_times
        self.log = []

    def get_namespace(self, ns):
        if self.fail_times > 0:
            self.fail_times -= 1
            raise TransportError("boom")
        return dict(self.ns.get(ns, {}))

    def post_item(self, ns, key, value):
        self.ns.setdefault(ns, {})[key] = value
        self.log.append(("post", key))

    def delete_item(self, ns, key):
        self.ns.get(ns, {}).pop(key, None)
        self.log.append(("delete", key))


def make(transport, afc=False, generation=1):
    threads, results = [], []
    pub = LaneDataPublisher(transport, run_in_thread=lambda fn: threads.append(fn),
                            on_result=results.append, afc_present=afc, generation=generation)
    return pub, threads, results


def run_all(threads):
    while threads:
        threads.pop(0)()


def test_publish_writes_deletes_and_preserves_foreign_keys():
    t = MemTransport()
    t.ns["lane_data"] = {"openace_tool_5": {"lane": "5"}, "lane1": {"lane": "0", "material": "AFC"}}
    pub, threads, results = make(t)
    pub.request({"openace_tool_0": {"lane": "0", "material": "PLA"}}, revision=1)
    run_all(threads)
    assert ("post", "openace_tool_0") in t.log and ("delete", "openace_tool_5") in t.log
    assert "lane1" in t.ns["lane_data"] and results[-1].ok and results[-1].foreign_keys == ["lane1"]


def test_coalesces_to_latest_revision():
    t = MemTransport()
    pub, threads, results = make(t)
    pub.request({"openace_tool_0": {"lane": "0", "material": "A"}}, 1)
    pub.request({"openace_tool_0": {"lane": "0", "material": "B"}}, 2)
    pub.request({"openace_tool_0": {"lane": "0", "material": "C"}}, 3)
    run_all(threads)
    assert t.ns["lane_data"]["openace_tool_0"]["material"] == "C"
    assert results[-1].revision == 3 and len(threads) == 0


def test_unchanged_rows_are_not_rewritten():
    t = MemTransport()
    pub, threads, results = make(t)
    pub.request({"openace_tool_0": {"lane": "0"}}, 1)
    run_all(threads)
    n = len(t.log)
    pub.request({"openace_tool_0": {"lane": "0"}}, 2)
    run_all(threads)
    assert len(t.log) == n


def test_decline_happens_before_any_write_and_stops_the_publisher():
    t = MemTransport()
    t.ns["lane_data"] = {"lane1": {"lane": "0", "material": "AFC"}}
    pub, threads, results = make(t, afc=True)
    pub.request({"openace_tool_0": {"lane": "0"}}, 1)
    run_all(threads)
    assert t.log == []                                   # nothing written or deleted before the decision
    assert t.ns["lane_data"] == {"lane1": {"lane": "0", "material": "AFC"}}
    assert results[-1].declined and "AFC" in results[-1].declined and pub.stopped
    pub.request({"openace_tool_0": {"lane": "0"}}, 2)    # further requests are ignored once stopped
    pub.retry()
    assert threads == [] and t.log == []


def test_failures_ask_for_a_retry_and_give_up_after_three():
    t = MemTransport(fail_times=99)
    pub, threads, results = make(t)
    pub.request({"openace_tool_0": {"lane": "0"}}, 1)
    delays = []
    for _ in range(5):
        run_all(threads)
        delays.append(results[-1].retry_after)
        pub.retry()
    assert delays[:4] == [2.0, 4.0, 6.0, None]
    assert all(not r.ok for r in results) and "boom" in results[-1].error


def test_stopped_publisher_arms_no_more_work():
    t = MemTransport(fail_times=99)
    pub, threads, results = make(t)
    pub.request({"openace_tool_0": {"lane": "0"}}, 1)
    run_all(threads)
    pub.stop("klippy:disconnect")
    pub.retry()
    pub.request({"openace_tool_0": {"lane": "0"}}, 2)
    assert threads == []


def test_results_carry_the_publisher_generation():
    t = MemTransport()
    pub, threads, results = make(t, generation=7)
    pub.request({"openace_tool_0": {"lane": "0"}}, 1)
    run_all(threads)
    assert results[-1].generation == 7


def test_conflict_rule():
    assert check_conflict([], afc_present=True) is None
    assert check_conflict(["lane1"], afc_present=False) is None
    assert "AFC" in check_conflict(["lane1"], afc_present=True)


def test_a_stop_during_the_namespace_read_writes_nothing():
    """stop() can land while the GET is in flight; no mutation may begin afterwards."""
    t = MemTransport()
    t.ns["lane_data"] = {"openace_tool_9": {"lane": "9"}}
    holder = {}

    class StopDuringGet(MemTransport):
        def get_namespace(self, ns):
            out = MemTransport.get_namespace(self, ns)
            holder["pub"].stop("klippy:disconnect")
            return out

    t = StopDuringGet()
    t.ns["lane_data"] = {"openace_tool_9": {"lane": "9"}}
    pub, threads, results = make(t)
    holder["pub"] = pub
    pub.request({"openace_tool_0": {"lane": "0"}}, 1)
    run_all(threads)
    assert t.log == []                                   # no POST and no DELETE were issued
    assert t.ns["lane_data"] == {"openace_tool_9": {"lane": "9"}}
    assert results == [] and threads == []


def test_a_stop_between_writes_stops_the_rest():
    class StopAfterFirstPost(MemTransport):
        def __init__(self, holder):
            MemTransport.__init__(self)
            self.holder = holder

        def post_item(self, ns, key, value):
            MemTransport.post_item(self, ns, key, value)
            self.holder["pub"].stop("klippy:shutdown")

    holder = {}
    t = StopAfterFirstPost(holder)
    t.ns["lane_data"] = {"openace_tool_9": {"lane": "9"}}
    pub, threads, results = make(t)
    holder["pub"] = pub
    pub.request({"openace_tool_0": {"lane": "0"}, "openace_tool_1": {"lane": "1"}}, 1)
    run_all(threads)
    assert t.log == [("post", "openace_tool_0")]         # the in-flight write finished, nothing more began
    assert "openace_tool_9" in t.ns["lane_data"]         # the stale row was never deleted
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `.venv/bin/python -m pytest tests/binding/test_publisher.py -v`
Expected: FAIL with `ModuleNotFoundError`

- [ ] **Step 3: Write minimal implementation**

```python
# openace/binding/publisher.py
"""Coalescing lane_data publisher (spec section 3).

Threading contract (roadmap phase-2 "publishing ... without blocking the reactor"): the worker runs off
the reactor thread and touches NOTHING but the injected transport. It never creates a timer and never
calls into Klipper. Every outcome leaves through `on_result`, which the binding immediately marshals onto
the reactor thread with `reactor.register_async_callback`; retry timers are armed there and call back into
`retry()`. One worker at a time, one pending snapshot (latest wins).

Cancellation is checked between network operations, not only at the start: `stop()` can land while a
request is in flight, so the worker re-checks before each write. A request already issued may finish, but
no further mutation begins — a stopped publisher never writes another row.
"""
import json
import threading
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional
from urllib import request as urlrequest
from urllib.error import URLError
from urllib.parse import urlencode

OUR_PREFIX = "openace_tool_"
NAMESPACE = "lane_data"
MAX_RETRIES = 3
RETRY_BASE_S = 2.0


class TransportError(Exception):
    pass


@dataclass
class PublishResult:
    revision: int
    ok: bool
    error: str = ""
    foreign_keys: List[str] = field(default_factory=list)
    declined: str = ""
    retry_after: Optional[float] = None
    generation: int = 0


class UrllibTransport:
    def __init__(self, base_url: str, timeout_s: float = 3.0) -> None:
        self.base = base_url.rstrip("/")
        self.timeout = timeout_s

    def _call(self, method: str, query: str = "", body: Optional[dict] = None):
        url = "%s/server/database/item%s" % (self.base, ("?" + query) if query else "")
        data = json.dumps(body).encode("utf-8") if body is not None else None
        req = urlrequest.Request(url, data=data, method=method, headers={"Content-Type": "application/json"})
        try:
            resp = urlrequest.urlopen(req, timeout=self.timeout)
            try:
                return json.loads(resp.read().decode("utf-8") or "{}")
            finally:
                resp.close()
        except (URLError, OSError, ValueError) as e:
            raise TransportError("%s %s: %s" % (method, url, e))

    def get_namespace(self, ns: str) -> Dict[str, dict]:
        try:
            r = self._call("GET", urlencode({"namespace": ns}))
        except TransportError as e:
            if "404" in str(e):
                return {}
            raise
        return dict((r.get("result") or {}).get("value") or {})

    def post_item(self, ns: str, key: str, value: dict) -> None:
        self._call("POST", body={"namespace": ns, "key": key, "value": value})

    def delete_item(self, ns: str, key: str) -> None:
        self._call("DELETE", urlencode({"namespace": ns, "key": key}))


def check_conflict(foreign_keys: List[str], afc_present: bool) -> Optional[str]:
    if foreign_keys and afc_present:
        return ("lane_data already has %d row(s) from another publisher (e.g. %s) and an AFC object is present; "
                "openACE inventory publication declined (set inventory_publication: off to silence)"
                % (len(foreign_keys), foreign_keys[0]))
    return None


class LaneDataPublisher:
    def __init__(self, transport, run_in_thread: Callable[[Callable[[], None]], None],
                 on_result: Callable[[PublishResult], None], afc_present: bool = False,
                 generation: int = 0) -> None:
        self.transport = transport
        self.generation = generation
        self._run = run_in_thread
        self._on_result = on_result
        self._afc_present = afc_present
        self._lock = threading.Lock()
        self._pending = None  # type: Optional[tuple]
        self._in_flight = False
        self._attempt = 0
        self._stopped = False
        self._stop_reason = ""

    # ----- reactor-thread API -----
    @property
    def stopped(self) -> bool:
        return self._stopped

    def stop(self, reason: str) -> None:
        with self._lock:
            self._stopped = True
            self._stop_reason = reason
            self._pending = None

    def request(self, rows: Dict[str, dict], revision: int) -> None:
        with self._lock:
            if self._stopped:
                return
            self._pending = (dict(rows), revision)
            if self._in_flight:
                return
            self._in_flight = True
        self._run(self._work)

    def retry(self) -> None:
        """Called from the reactor thread by the timer the binding armed for a failed attempt."""
        with self._lock:
            if self._stopped or self._pending is None or self._in_flight:
                return
            self._in_flight = True
        self._run(self._work)

    # ----- worker thread -----
    def _cancelled(self) -> bool:
        with self._lock:
            return self._stopped

    def _work(self) -> None:
        with self._lock:
            if self._stopped or self._pending is None:
                self._in_flight = False
                return
            rows, revision = self._pending
            self._pending = None
        try:
            # Read, then DECIDE, then write: ownership of the namespace is settled before any mutation.
            existing = self.transport.get_namespace(NAMESPACE)
            if self._cancelled():
                with self._lock:
                    self._in_flight = False
                return                                    # stopped during the GET: write nothing at all
            foreign = sorted(k for k in existing if not k.startswith(OUR_PREFIX))
            conflict = check_conflict(foreign, self._afc_present)
            if conflict:
                with self._lock:
                    self._stopped = True
                    self._stop_reason = conflict
                    self._in_flight = False
                self._on_result(PublishResult(revision, False, "", foreign, declined=conflict,
                                              generation=self.generation))
                return
            for key, value in sorted(rows.items()):
                if self._cancelled():
                    with self._lock:
                        self._in_flight = False
                    return
                if existing.get(key) != value:
                    self.transport.post_item(NAMESPACE, key, value)
            for key in sorted(existing):
                if self._cancelled():
                    with self._lock:
                        self._in_flight = False
                    return
                if key.startswith(OUR_PREFIX) and key not in rows:
                    self.transport.delete_item(NAMESPACE, key)
        except TransportError as e:
            with self._lock:
                self._attempt += 1
                attempt = self._attempt
                if self._pending is None:
                    self._pending = (rows, revision)
                self._in_flight = False
            retry_after = RETRY_BASE_S * attempt if attempt <= MAX_RETRIES else None
            self._on_result(PublishResult(revision, False, str(e), [], retry_after=retry_after,
                                          generation=self.generation))
            return
        with self._lock:
            self._attempt = 0
            more = self._pending is not None
            self._in_flight = more
        self._on_result(PublishResult(revision, True, "", foreign, generation=self.generation))
        if more:
            self._run(self._work)
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `.venv/bin/python -m pytest tests/binding/test_publisher.py -v`
Expected: 10 passed

- [ ] **Step 5: Commit**

```bash
git add openace/binding/publisher.py tests/binding/test_publisher.py
git commit -m "feat(binding): lane_data publisher decides ownership before writing and never touches the reactor"
```

---

### Task 7: Status builder (pure)

**Files:**
- Create: `openace/binding/status.py`
- Test: `tests/binding/test_status.py`

**Interfaces:**
- `build_status(store, config, ownership, session_id, state_revision, job, operation, last_error, inventory_publication, drivers_loaded, persistence, heater_routing, heater_routing_reason, pending_temps, expectations_declared, adapter_verified) -> dict` producing exactly the spec section 3 field set plus the phase-2 degradation fields, all JSON-serializable (Moonraker serializes status):
  - `api_version` (1), `software_version`, `session_id`, `config_revision`, `state_revision`, `layout`.
  - `capabilities`: `job_map`, `preheat`, `owns_tool_commands`, `native_select`, `max_virtual_tools`, `max_map_pairs`, `inventory_publication`, `drivers_loaded`, `adapter_verified`.
  - `heads`, `units` (with the persisted display `name`), `destinations`, `default_tool_map`, `inventory`, `loaded`.
  - `job` (with `state`: `none` | `established` | `unestablished`; `restored_from`: `none` | `OPENACE_JOB_MAP`; and `staged`: `none` | `pending` | `blocked` with `staged_reason`), `operation`, `last_error`, `inventory_publication`, `expectations_declared`, `pending_temps`.
  - `persistence`: `"ok"`, `"corrupt"` (the stored document could not be read and was left in place) or `"unconfigured"` (no `[save_variables]`; editing is refused).
  - `heater_routing`: `"routed"` or `"unavailable"`. `heater_routing_reason` names why, and when routing is unavailable it also states the consequence in words: M104/M109 are left untouched, `T` in those commands keeps its vendor meaning (a physical extruder index), and openACE virtual tool aliases are not temperature-routed. Task 9 composes it from the adapter's reason plus that fixed sentence.
  - `ownership_reason` and `ownership_conflicts`, so a refusal to take `T<n>` is visible without reading the log.
  - `vendor_handlers`: head index → the private name each vendor `T<h>` handler was preserved under, empty when openACE does not own `T<n>`. This is how the non-moving acceptance check confirms the stock handlers are intact **without executing one** (Task 12).
  - `declined_commands`: names openACE decided not to register, each with its reason, so a decline is visible rather than silent.

- [ ] **Step 1: Write the failing test**

```python
# tests/binding/test_status.py
import json
from openace.binding.commands import Editor
from openace.binding.config_model import OpenACEConfig
from openace.binding.ownership import Ownership
from openace.binding.status import build_status
from tests.binding.test_state_store import make_store


def build(store, **kw):
    args = dict(config=OpenACEConfig("zr_ultra"), ownership=Ownership(True, "ok", {0: "_OPENACE_VENDOR_T0"}),
                session_id=3, state_revision=7, job=None, operation=None, last_error=None,
                inventory_publication="current", drivers_loaded=False, persistence="ok",
                heater_routing="routed", heater_routing_reason="", pending_temps={},
                expectations_declared=False, adapter_verified=True)
    args.update(kw)
    return build_status(store, **args)


def test_status_shape_is_json_and_matches_spec():
    s = make_store()
    e = Editor(s, lambda: [], lambda: False)
    e.wire("h0", "ace0", [0]); e.map_default()
    e.set_filament("h0", "ace0", 0, "PLA", "#FF0000", 210, 60, "", None, False, False)
    e.rename_unit("ace0", "Left")
    st = build(s)
    json.dumps(st)
    assert st["api_version"] == 1 and st["session_id"] == 3 and st["config_revision"] == 4
    assert st["capabilities"]["owns_tool_commands"] is True and st["capabilities"]["drivers_loaded"] is False
    assert st["capabilities"]["adapter_verified"] is True
    assert st["heads"][0] == {"id": "h0", "extruder": "extruder", "extruder_index": 0, "feed": "ace",
                              "toolhead_sensor": None}
    assert st["units"][0]["name"] == "Left" and st["units"][0]["slots"] == 4
    assert st["default_tool_map"]["0"] == {"head": "h0", "unit": "ace0", "slot": 0}
    assert st["default_tool_map"]["1"] == {"head": "h1", "unit": None, "slot": None}
    assert st["inventory"]["ace0:0"]["material"] == "PLA"
    assert st["loaded"]["h0"] == {"state": "unknown", "destination": None, "identity": None,
                                  "evidence": "none", "verified": False}
    assert st["inventory_publication"] == "current" and st["layout"] == "head_major"
    assert st["persistence"] == "ok" and st["heater_routing"] == "routed"
    assert st["pending_temps"] == {} and st["expectations_declared"] is False


def test_status_reports_degraded_modes():
    s = make_store()
    st = build(s, persistence="corrupt", heater_routing="unavailable",
               heater_routing_reason=("no rename_existing target for M104 was found; vendor M104/M109 "
                                      "untouched; T<n> on those commands keeps the vendor's physical-head "
                                      "meaning; logical tool aliases are not temperature-routed"),
               ownership=Ownership(False, "declined: T9 held by other", conflicts=["T9 (held by other)"]),
               pending_temps={"h0": 230.0}, expectations_declared=True)
    json.dumps(st)
    assert st["persistence"] == "corrupt"
    assert st["heater_routing"] == "unavailable" and "rename_existing" in st["heater_routing_reason"]
    assert "logical tool aliases are not temperature-routed" in st["heater_routing_reason"]
    assert st["ownership_conflicts"] == ["T9 (held by other)"]
    assert st["pending_temps"] == {"h0": 230.0} and st["expectations_declared"] is True
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/bin/python -m pytest tests/binding/test_status.py -v`
Expected: FAIL with `ModuleNotFoundError`

- [ ] **Step 3: Write minimal implementation**

```python
# openace/binding/status.py
"""printer.openace status document (spec section 3 'Discovery and authoritative status')."""
from typing import Dict, Optional

from .. import __version__
from ..model.loaded import FilamentIdentity, HeadLoad
from ..model.topology import Destination
from .config_model import OpenACEConfig
from .ownership import Ownership
from .state_store import StateStore

API_VERSION = 1


def _dest(d: Optional[Destination]):
    return None if d is None else {"head": d.head, "unit": d.unit, "slot": d.slot}


def _ident(i: Optional[FilamentIdentity]):
    if i is None:
        return None
    return {"material": i.material, "color": i.color, "nozzle_temp": i.nozzle_temp, "bed_temp": i.bed_temp,
            "name": i.name, "spool_id": i.spool_id, "weight": i.weight, "source": i.source}


def _load(l: HeadLoad):
    return {"state": l.state, "destination": _dest(l.destination), "identity": _ident(l.identity),
            "evidence": l.evidence.value, "verified": l.verified}


def build_status(store: StateStore, config: OpenACEConfig, ownership: Ownership, session_id: int,
                 state_revision: int, job: Optional[dict], operation: Optional[str], last_error: Optional[str],
                 inventory_publication: str, drivers_loaded: bool, persistence: str, heater_routing: str,
                 heater_routing_reason: str, pending_temps: Dict[str, float], expectations_declared: bool,
                 adapter_verified: bool, declined_commands: Dict[str, str] = None) -> dict:
    topo = store.topology
    return {
        "api_version": API_VERSION,
        "software_version": __version__,
        "session_id": session_id,
        "config_revision": store.config_revision,
        "state_revision": state_revision,
        "capabilities": {
            "job_map": 1, "preheat": 1,
            "owns_tool_commands": bool(ownership.own),
            "native_select": True,
            "max_virtual_tools": store.default_map.max_tools,
            "max_map_pairs": 256,
            "inventory_publication": config.inventory_publication != "off",
            "drivers_loaded": bool(drivers_loaded),
            "adapter_verified": bool(adapter_verified),
        },
        "heads": [{"id": h.id, "extruder": h.extruder, "extruder_index": h.extruder_index, "feed": h.feed,
                   "toolhead_sensor": h.toolhead_sensor} for h in topo.heads.values()],
        "units": [{"id": u.id, "generation": u.generation, "binding": u.binding, "slots": u.slots,
                   "name": store.unit_names.get(u.id, u.id)} for u in topo.units.values()],
        "destinations": [_dest(d) for d in topo.destinations()],
        "default_tool_map": {str(t): _dest(d) for t, d in sorted(store.default_map.assigned().items())},
        "inventory": {k: _ident(v) for k, v in store.identities.items()},
        "loaded": {h: _load(l) for h, l in store.loaded.all().items()},
        "job": job,
        "operation": operation,
        "last_error": last_error,
        "inventory_publication": inventory_publication,
        "persistence": persistence,
        "heater_routing": heater_routing,
        "heater_routing_reason": heater_routing_reason,
        "pending_temps": dict(pending_temps),
        "expectations_declared": bool(expectations_declared),
        "layout": store.layout,
        "ownership_reason": ownership.reason,
        "ownership_conflicts": list(ownership.conflicts),
        # Head index -> the private name the vendor's T<h> handler was preserved under. Empty when openACE
        # does not own T<n>, which is how the non-moving acceptance check confirms the stock handlers are
        # still in place without executing one.
        "vendor_handlers": {str(h): name for h, name in sorted(ownership.vendor_handlers.items())},
        # Command names openACE decided NOT to register, with the reason, so a decline is visible.
        "declined_commands": dict(declined_commands or {}),
    }
```

- [ ] **Step 4: Run test to verify it passes**

Run: `.venv/bin/python -m pytest tests/binding -v`
Expected: 79 passed (15 gcode_params + 9 config + 4 state store + 10 commands + 13 start parsers + 16 ownership + 10 publisher + 2 status)

- [ ] **Step 5: Commit**

```bash
git add openace/binding/status.py tests/binding/test_status.py
git commit -m "feat(binding): printer.openace status with persistence, heater-routing and ownership-conflict reporting"
```

---

### Task 8: The Klipper module — load, transactional persistence, status, editing commands

> **Execution-order ruling (pre-flight scan):** `OpenACE._job_active()`, `_on_disconnect` and the editing commands in this task call `_reconcile_print_state()`, `_mark_unestablished()`, `_require_established()`, `_stop_lifecycle_poll()` and `_arm_poll()`, which the plan prints under Task 10 (plan lines 5710–5774). The implementer of THIS task copies that block verbatim into `klipper/extras/openace.py` (together with the job-state fields it reads: `job_active`, `_job_state`, `_unestablished_reason`, `_start_in_progress`, `_poll_timer`) so this task's tests run; Task 10 then treats those methods as already present and adds only the wrappers, the M24/M23 staging and `OPENACE_JOB_MAP`. Task 8's expected test count is unchanged (the counts were produced against the complete file).

**Files:**
- Create: `klipper/extras/openace.py`, `klipper/extras/openace_adapter_zr_ultra.py`, `klipper/extras/openace_adapter_u1.py`, `tests/klipper/loader.py`
- Test: `tests/klipper/test_openace_load.py`, `tests/klipper/test_commands.py`

**Interfaces:**
- `load_config(config)` → `OpenACE(config)`. `__init__` reads `[openace]`, `[openace_head *]`, `[openace_unit *]` into plain dicts through the config API listed in Global Constraints, calls `parse_config`/`build_topology` (a `ConfigError` becomes `config.error(...)`), creates the `StateStore` and the `Editor` **with `persist=self._persist_candidate`**, registers commands, and registers `klippy:ready`, `klippy:disconnect` and `klippy:shutdown`.
- `_on_ready`: sets `session_id`; if `[save_variables]` is missing, sets `editor.read_only_reason = NO_PERSISTENCE`, `status.persistence = "unconfigured"` and `last_error`, so every editing command is refused by name; otherwise loads `openace_state` and, if the stored document could not be read, sets `persistence = "corrupt"` **and** `editor.read_only_reason = CORRUPT_STATE`, so nothing is edited on top of state openACE could not understand. Then clears the job context and hands over to Task 9 (ownership, heater wrappers, publication) and Task 10 (lifecycle hooks).
- `_persist_candidate(literal, revision)` is what the Editor calls **before** applying a candidate: it builds a `SAVE_VARIABLE` gcmd and calls `save_variables.cmd_SAVE_VARIABLE`, which raises on any failure. The module bumps `state_revision` and publishes only after `EditResult.ok`.
- `get_status(eventtime)` delegates to `build_status`.
- `OPENACE_RESET_STATE FORCE=1` is the way out of `persistence = "corrupt"` and also a deliberate "start over"; the response says which one happened. It is a **real reset**, not a status flip: it builds a fresh candidate from the topology `printer.cfg` declares, so wiring, the default map, filament identities, unit names and loaded state all return to their defaults. It follows the same commit protocol as every edit — persist the candidate first, swap only on success — so a failed write leaves the live configuration untouched. It writes **only** the `openace_state` variable through `SAVE_VARIABLE`, which rebuilds the file from `save_variables`' own copy of every variable, so vendor keys sharing the file (`box_modify_t0..3`, `current_extruder`, … on the ZR-Ultra) are preserved. It refuses while a job is active or unestablished (resetting under a running print would move where its tools resolve) and while any operation is in flight, and without `FORCE=1`, because it discards configuration irreversibly.
- Commands: `OPENACE_WIRE`, `OPENACE_UNWIRE`, `OPENACE_MAP_TOOL`, `OPENACE_UNMAP_TOOL`, `OPENACE_MAP_DEFAULT`, `OPENACE_SET_FILAMENT`, `OPENACE_RENAME_UNIT`, `OPENACE_STATUS`, `OPENACE_RESET_STATE`, plus the native `OPENACE_SELECT`, `OPENACE_PREHEAT`, `OPENACE_RECOVER`, `OPENACE_JOB_CLEAR` whose bodies arrive in Tasks 9 and 10. Every registration goes through `_register`, which records the name in `self._openace_registered` so the Task 5 conflict scan can tell openACE's own registrations from a foreign one.
- Adapters (phase-2 subset): `ZrUltraAdapter` / `U1Adapter` with `NAME`, `ADAPTER_VERIFIED`, `VENDOR_START_COMMANDS`, `head_sensor_default(head_index)`, `vendor_macro_names(head_count, max_tools)` — **every** `T<n>` a takeover might replace, not just the heads — and `heater_primitive(printer, gcode, settings) -> (primitive | None, reason)` (Task 9). `U1Adapter.heater_primitive` always returns `None` with "M104/M109 handler provenance unverified on this printer": those commands are not macros there, so there is no `rename_existing` target to verify and openACE will not route heat through a handler whose behaviour it has not established. Its `head_sensor_default` names a `filament_motion_sensor`, which reports motion and never presence.
- `tests/klipper/loader.py` loads the extra by path under the module name `openace_extra`, so the `openace` **package** stays the package while the extra keeps the file name Klipper requires. It **compiles the source on every call** instead of going through `SourceFileLoader`: bytecode caching keys on the source's size and mtime, and an edit that changes neither — reordering lines, which is exactly what a wrapper bug fix often is — can leave a stale `__pycache__` entry running the old code while the file on disk shows the new. That happened while this plan was being written and cost real time; a suite that can silently exercise code the file no longer contains is worse than no suite.

- [ ] **Step 1: Write the failing tests**

```python
# tests/klipper/loader.py
"""Load a `klipper/extras/*.py` module for testing, always from its current source.

The extra is loaded under a distinct module name (`openace_extra`) so the `openace` PACKAGE stays the
package, and the source is compiled on every call rather than through `SourceFileLoader`. Bytecode caching
keys on the source's size and mtime, and an edit that changes neither - reordering lines, which is exactly
what a bug fix in a wrapper often is - can leave a stale `__pycache__` entry that runs the OLD code while
the file on disk shows the new. A test suite that can silently exercise code the file no longer contains is
worse than no test suite, so this pays a millisecond per load to make that impossible.
"""
import importlib.util
import os

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def load_extra(name="openace"):
    path = os.path.join(ROOT, "klipper", "extras", name + ".py")
    spec = importlib.util.spec_from_file_location(name + "_extra", path)
    mod = importlib.util.module_from_spec(spec)
    with open(path) as f:
        source = f.read()
    exec(compile(source, path, "exec"), mod.__dict__)
    return mod
```

```python
# tests/klipper/test_openace_load.py
import pytest
from tests.binding.test_publisher import MemTransport
from tests.klipper.fake_klippy import FakeCommandError, FakeConfigError, make_printer
from tests.klipper.loader import load_extra

CFG = """
[save_variables]
filename: {sv}

[gcode_macro T0]
gcode:
    _CHANGE_TOOL T=0
[gcode_macro T1]
gcode:
    _CHANGE_TOOL T=1

# The ZR-Ultra's real names (docs/research/target-environments.md, re-probed 2026-09-16):
# macros.cfg lines 693/664 carry rename_existing = M99104 / M99109.
[gcode_macro M104]
rename_existing: M99104
gcode:
    M99104 {{{{ rawparams }}}}
[gcode_macro M109]
rename_existing: M99109
gcode:
    M99109 {{{{ rawparams }}}}

[openace]
printer_adapter: zr_ultra
max_virtual_tools: 8
own_tool_commands: auto

[openace_head h0]
extruder: extruder
feed: ace
toolhead_sensor: filament_switch_sensor filament0

[openace_head h1]
extruder: extruder1
feed: direct

[openace_unit ace0]
generation: ace2
usb_serial: ABC123
"""


def boot(tmp_path, cfg=CFG, transport=None, objects=(), extended_parser="v0.12", setup=None):
    """Load the extra against the fake printer. Publication always uses an in-memory transport and a
    synchronous runner, so no test ever opens a socket or starts a thread. `setup(printer)` runs before
    the extra loads, for tests that need vendor commands registered natively (as on the U1)."""
    printer, config = make_printer(cfg.format(sv=tmp_path / "vars.cfg"), extended_parser=extended_parser,
                                   extruders=("extruder", "extruder1"))
    for name, obj in objects:
        printer.add_object(name, obj)
    if setup is not None:
        setup(printer)
    mod = load_extra()
    t = transport if transport is not None else MemTransport()
    mod.OpenACE._make_transport = lambda self: t
    mod.OpenACE._make_runner = lambda self: (lambda fn: fn())
    obj = mod.load_config(config)
    printer.add_object("openace", obj)
    printer.send_event("klippy:ready")
    printer.get_reactor().advance(0.01)
    return printer, obj


def test_load_builds_topology_and_status(tmp_path):
    printer, obj = boot(tmp_path)
    st = obj.get_status(0.0)
    assert st["api_version"] == 1 and [h["id"] for h in st["heads"]] == ["h0", "h1"]
    assert st["heads"][0]["toolhead_sensor"] == "filament_switch_sensor filament0"
    assert st["units"][0]["binding"] == "usb_serial:ABC123"
    assert st["capabilities"]["drivers_loaded"] is False and st["capabilities"]["adapter_verified"] is True
    assert st["persistence"] == "ok"


def test_config_error_surfaces_as_config_error(tmp_path):
    bad = CFG.replace("printer_adapter: zr_ultra", "printer_adapter: prusa")
    printer, config = make_printer(bad.format(sv=tmp_path / "vars.cfg"))
    with pytest.raises(FakeConfigError, match="printer_adapter"):
        load_extra().load_config(config)


def test_state_persists_across_restart_including_unit_names(tmp_path):
    printer, obj = boot(tmp_path)
    gcode = printer.lookup_object("gcode")
    gcode.run("OPENACE_WIRE HEAD=h0 UNIT=ace0 SLOTS=0,1")
    gcode.run("OPENACE_MAP_DEFAULT")
    gcode.run('OPENACE_RENAME_UNIT UNIT=ace0 NAME="Left ACE"')
    sv = printer.lookup_object("save_variables")
    assert "openace_state" in sv.allVariables
    printer2, obj2 = boot(tmp_path)
    st = obj2.get_status(0.0)
    assert st["default_tool_map"]["0"] == {"head": "h0", "unit": "ace0", "slot": 0}
    assert st["units"][0]["name"] == "Left ACE"
    assert st["loaded"]["h0"]["evidence"] in ("none", "persisted") and st["loaded"]["h0"]["verified"] is False


def test_missing_save_variables_makes_editing_read_only(tmp_path):
    cfg = CFG.replace("[save_variables]\nfilename: {sv}\n", "")
    printer, obj = boot(tmp_path, cfg)
    st = obj.get_status(0.0)
    assert st["persistence"] == "unconfigured" and "save_variables" in st["last_error"]
    with pytest.raises(FakeCommandError, match="save_variables"):
        printer.lookup_object("gcode").run("OPENACE_WIRE HEAD=h0 UNIT=ace0 SLOTS=0")
    assert obj.get_status(0.0)["config_revision"] == 0


def test_corrupt_document_is_reported_and_left_in_place(tmp_path):
    vars_file = tmp_path / "vars.cfg"
    vars_file.write_text("[Variables]\nopenace_state = {'schema': 1, 'wiring': 'garbage'}\n")
    printer, obj = boot(tmp_path)
    st = obj.get_status(0.0)
    assert st["persistence"] == "corrupt" and "unreadable" in st["last_error"]
    assert "garbage" in vars_file.read_text()           # evidence not overwritten at load


def test_a_corrupt_document_makes_editing_read_only_until_it_is_discarded(tmp_path):
    vars_file = tmp_path / "vars.cfg"
    vars_file.write_text("[Variables]\n"
                         "box_modify_t0 = 0\n"
                         "current_extruder = 'extruder'\n"
                         "openace_state = {'schema': 1, 'wiring': 'garbage'}\n")
    printer, obj = boot(tmp_path)
    gcode = printer.lookup_object("gcode")
    assert obj.get_status(0.0)["persistence"] == "corrupt"
    with pytest.raises(FakeCommandError, match="OPENACE_RESET_STATE FORCE=1"):
        gcode.run("OPENACE_WIRE HEAD=h0 UNIT=ace0 SLOTS=0")
    with pytest.raises(FakeCommandError, match="repeat it with FORCE=1"):
        gcode.run("OPENACE_RESET_STATE")                 # the unforced form never discards anything
    assert obj.get_status(0.0)["persistence"] == "corrupt"
    gcode.run("OPENACE_RESET_STATE FORCE=1")
    assert obj.get_status(0.0)["persistence"] == "ok"
    assert "unreadable stored state discarded" in "\n".join(gcode.responses)
    revision = obj.get_status(0.0)["config_revision"]     # the reset is itself a revision
    gcode.run("OPENACE_WIRE HEAD=h0 UNIT=ace0 SLOTS=0")   # editable again
    assert obj.get_status(0.0)["config_revision"] == revision + 1


def test_reset_state_rewrites_only_the_openace_key(tmp_path):
    """The ZR-Ultra shares the file with vendor state, so a reset must not take anything else with it."""
    vars_file = tmp_path / "vars.cfg"
    vars_file.write_text("[Variables]\n"
                         "box_modify_t0 = 2\n"
                         "box_modify_t1 = 3\n"
                         "current_extruder = 'extruder1'\n"
                         "probe_tool = 0\n"
                         "openace_state = {'schema': 1, 'wiring': 'garbage'}\n")
    printer, obj = boot(tmp_path)
    printer.lookup_object("gcode").run("OPENACE_RESET_STATE FORCE=1")
    sv = printer.lookup_object("save_variables")
    assert sv.allVariables["box_modify_t0"] == 2 and sv.allVariables["box_modify_t1"] == 3
    assert sv.allVariables["current_extruder"] == "extruder1" and sv.allVariables["probe_tool"] == 0
    assert sv.allVariables["openace_state"]["wiring"] == []
    reread = type(sv)(sv.path); reread.load()
    assert reread.allVariables["current_extruder"] == "extruder1"


def test_reset_state_really_resets_the_configuration(tmp_path):
    """A reset builds a fresh candidate from the CONFIGURED topology; it is not a flag flip."""
    printer, obj = boot(tmp_path)
    gcode = printer.lookup_object("gcode")
    gcode.run("OPENACE_WIRE HEAD=h0 UNIT=ace0 SLOTS=0,1")
    gcode.run("OPENACE_MAP_DEFAULT")
    gcode.run("OPENACE_SET_FILAMENT HEAD=h0 UNIT=ace0 SLOT=0 MATERIAL=PLA COLOR=ff0000 TEMP=210 BED=60")
    gcode.run('OPENACE_RENAME_UNIT UNIT=ace0 NAME="Left ACE"')
    before = obj.get_status(0.0)
    assert before["default_tool_map"] and before["inventory"] and before["units"][0]["name"] == "Left ACE"
    gcode.run("OPENACE_RESET_STATE FORCE=1")
    st = obj.get_status(0.0)
    assert st["default_tool_map"] == {} and st["inventory"] == {}
    assert st["destinations"] == [{"head": "h1", "unit": None, "slot": None}]   # only the direct head left
    assert st["units"][0]["name"] == "ace0"                                     # display name gone
    assert obj.store.topology.wiring == {}
    assert st["config_revision"] == before["config_revision"] + 1
    assert "stored state reset" in "\n".join(gcode.responses)
    printer2, obj2 = boot(tmp_path)                                             # and it survives a restart
    assert obj2.get_status(0.0)["default_tool_map"] == {} and obj2.store.topology.wiring == {}


def test_a_failed_reset_leaves_the_live_configuration_untouched(tmp_path):
    printer, obj = boot(tmp_path)
    gcode = printer.lookup_object("gcode")
    gcode.run("OPENACE_WIRE HEAD=h0 UNIT=ace0 SLOTS=0,1")
    gcode.run("OPENACE_MAP_DEFAULT")
    before = obj.get_status(0.0)
    printer.lookup_object("save_variables").fail_next = "No space left on device"
    with pytest.raises(FakeCommandError, match="reset failed, so nothing was changed"):
        gcode.run("OPENACE_RESET_STATE FORCE=1")
    after = obj.get_status(0.0)
    assert after["default_tool_map"] == before["default_tool_map"] != {}
    assert after["config_revision"] == before["config_revision"]
    assert obj.store.topology.wiring == {("ace0", 0): "h0", ("ace0", 1): "h0"}


def test_reset_state_is_refused_while_a_job_is_active(tmp_path):
    printer, obj = boot(tmp_path)
    gcode = printer.lookup_object("gcode")
    gcode.run("OPENACE_WIRE HEAD=h0 UNIT=ace0 SLOTS=0,1")
    gcode.run("OPENACE_MAP_DEFAULT")
    printer.lookup_object("print_stats").note_start()      # a print openACE did not start ...
    gcode.run("OPENACE_JOB_MAP DEFAULT=1")                 # ... established by hand
    with pytest.raises(FakeCommandError, match="a job is active"):
        gcode.run("OPENACE_RESET_STATE FORCE=1")
    assert obj.get_status(0.0)["default_tool_map"] != {}
    printer.lookup_object("print_stats").note_complete()
    gcode.run("OPENACE_JOB_CLEAR FORCE=1")                 # nothing is printing, so FORCE is enough
    gcode.run("OPENACE_RESET_STATE FORCE=1")
    assert obj.get_status(0.0)["default_tool_map"] == {}


def test_reset_state_is_refused_while_a_job_is_unestablished(tmp_path):
    printer, obj = boot(tmp_path)
    gcode = printer.lookup_object("gcode")
    gcode.run("OPENACE_WIRE HEAD=h0 UNIT=ace0 SLOTS=0")
    gcode.run("OPENACE_MAP_DEFAULT")
    printer.lookup_object("print_stats").note_start()      # a resume openACE did not start
    printer.get_reactor().advance(3.0)
    assert obj.get_status(0.0)["job"]["state"] == "unestablished"
    with pytest.raises(FakeCommandError, match="a job is active \\(unestablished\\)"):
        gcode.run("OPENACE_RESET_STATE FORCE=1")
    assert obj.get_status(0.0)["default_tool_map"] != {}


def test_reset_state_is_refused_while_an_operation_is_in_flight(tmp_path):
    printer, obj = boot(tmp_path)
    obj.operation = "loading h0 from ace0:0"
    with pytest.raises(FakeCommandError, match="is in progress"):
        printer.lookup_object("gcode").run("OPENACE_RESET_STATE FORCE=1")
```

```python
# tests/klipper/test_commands.py
import pytest
from tests.klipper.fake_klippy import FakeCommandError
from tests.klipper.test_openace_load import boot


def test_wire_map_and_status_dump(tmp_path):
    printer, obj = boot(tmp_path)
    gcode = printer.lookup_object("gcode")
    gcode.run("OPENACE_WIRE HEAD=h0 UNIT=ace0 SLOTS=0,1")
    gcode.run("OPENACE_MAP_DEFAULT LAYOUT=head_major")
    gcode.run("OPENACE_SET_FILAMENT HEAD=h0 UNIT=ace0 SLOT=0 MATERIAL=PLA COLOR=ff0000 TEMP=210 BED=60")
    gcode.run("OPENACE_STATUS")
    dump = "\n".join(gcode.responses)
    assert "ace0:0" in dump and "persistence: ok" in dump
    st = obj.get_status(0.0)
    assert st["inventory"]["ace0:0"]["color"] == "#FF0000" and st["config_revision"] == 3


def test_errors_name_the_invariant(tmp_path):
    printer, obj = boot(tmp_path)
    gcode = printer.lookup_object("gcode")
    with pytest.raises(FakeCommandError, match="out of range"):
        gcode.run("OPENACE_WIRE HEAD=h0 UNIT=ace0 SLOTS=9")
    with pytest.raises(FakeCommandError, match="not wired"):
        gcode.run("OPENACE_MAP_TOOL TOOL=0 HEAD=h0 UNIT=ace0 SLOT=0")
    with pytest.raises(FakeCommandError, match="SLOTS"):
        gcode.run("OPENACE_WIRE HEAD=h0 UNIT=ace0 SLOTS=a,b")
    assert obj.get_status(0.0)["config_revision"] == 0


def test_a_failed_save_leaves_state_and_revision_untouched(tmp_path):
    printer, obj = boot(tmp_path)
    gcode = printer.lookup_object("gcode")
    gcode.run("OPENACE_WIRE HEAD=h0 UNIT=ace0 SLOTS=0")
    before = obj.get_status(0.0)
    printer.lookup_object("save_variables").fail_next = "No space left on device"
    with pytest.raises(FakeCommandError, match="persist failed"):
        gcode.run("OPENACE_MAP_DEFAULT")
    after = obj.get_status(0.0)
    assert after["config_revision"] == before["config_revision"]
    assert after["default_tool_map"] == before["default_tool_map"] == {}
    gcode.run("OPENACE_MAP_DEFAULT")                     # the same edit succeeds once the cause is gone
    assert obj.get_status(0.0)["config_revision"] == before["config_revision"] + 1


def test_rename_and_unwire_guard(tmp_path):
    printer, obj = boot(tmp_path)
    gcode = printer.lookup_object("gcode")
    gcode.run("OPENACE_WIRE HEAD=h0 UNIT=ace0 SLOTS=0")
    gcode.run("OPENACE_MAP_DEFAULT")
    gcode.run('OPENACE_RENAME_UNIT UNIT=ace0 NAME="Left ACE"')
    assert obj.get_status(0.0)["units"][0]["name"] == "Left ACE"
    with pytest.raises(FakeCommandError, match="UNMAP"):
        gcode.run("OPENACE_UNWIRE HEAD=h0")
    gcode.run("OPENACE_UNMAP_TOOL TOOL=0")
    gcode.run("OPENACE_UNMAP_TOOL TOOL=1")
    gcode.run("OPENACE_UNWIRE HEAD=h0")
    assert obj.get_status(0.0)["destinations"] == [{"head": "h1", "unit": None, "slot": None}]
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `.venv/bin/python -m pytest tests/klipper/test_openace_load.py tests/klipper/test_commands.py -v`
Expected: FAIL with `FileNotFoundError` / `ModuleNotFoundError` for `klipper/extras/openace.py`

- [ ] **Step 3: Write minimal implementation**

```python
# klipper/extras/openace_adapter_zr_ultra.py
"""Wondermaker ZR-Ultra adapter, phase-2 subset (identification, vendor entry points, heater primitive)."""


class RenamedHeaterPrimitive:
    """The physical heater command a vendor `[gcode_macro M104] rename_existing: ...` preserved.

    klippy/extras/gcode_macro.py re-registers the PREVIOUS handler under `rename_existing` at
    klippy:connect, so the rename target is upstream `extruder.cmd_M104`/`cmd_M109` itself: it takes
    `S` (float, default 0.) and `T` (int, the physical extruder index) and calls
    heaters.set_temperature(heater, temp, wait). Calling it applies no vendor tool mapping.

    On the ZR-Ultra the targets are `M99104` and `M99109` (macros.cfg lines 693 and 664, re-probed
    2026-09-16; see docs/research/target-environments.md). The vendor M104/M109 bodies map `T` through
    `save_variables.box_modify_t<T>` before heating, which is precisely the second mapping openACE must
    not trigger. The names are read from `configfile` settings at runtime, never hard-coded.
    """

    def __init__(self, gcode, set_name, wait_name):
        self.gcode = gcode
        self.set_name = set_name
        self.wait_name = wait_name

    def describe(self):
        return "preserved vendor handlers %s / %s" % (self.set_name, self.wait_name)

    def heat_physical(self, head_index, temp, wait):
        name = self.wait_name if wait else self.set_name
        self.gcode.run_script_from_command("%s S%g T%d" % (name, float(temp), int(head_index)))


class ZrUltraAdapter:
    NAME = "zr_ultra"
    ADAPTER_VERIFIED = True          # docs/research/target-environments.md, probed 2026-09-16
    VENDOR_START_COMMANDS = ["SDCARD_PRINT_FILE"]

    def head_sensor_default(self, head_index):
        return "filament_switch_sensor filament%d" % head_index

    def vendor_macro_names(self, head_count, max_tools):
        """Every T<n> openACE might replace. The ZR-Ultra only defines T0..T3, but an alias macro above
        the head count would still be clobbered by a takeover, so ownership gets to see it."""
        return ["T%d" % n for n in range(max(head_count, max_tools))]

    def heater_primitive(self, printer, gcode, settings):
        """Return (primitive, reason).

        A registered `rename_existing` target is not on its own proof that it is the physical primitive:
        another add-on can have renamed or re-wrapped the chain, and calling it blind could re-enter a
        mapping macro. So the target is verified to BE upstream `extruder.cmd_M104`/`cmd_M109` before it is
        used; any other chain leaves heater routing unavailable. There is no synthesised fallback, because
        an unverified substitute would be a motion-adjacent guess.
        """
        extruder = printer.lookup_object("extruder", None)
        if extruder is None:
            return None, "no 'extruder' object is configured, so there is no upstream heater handler to verify"
        commands = gcode.get_status(0.0).get("commands", {})
        names = {}
        for alias, method in (("m104", "cmd_M104"), ("m109", "cmd_M109")):
            section = settings.get("gcode_macro %s" % alias)
            if section is None:
                return None, ("no [gcode_macro %s] is configured, so no preserved physical handler exists"
                              % alias.upper())
            target = (section.get("rename_existing") or "").strip().upper()
            if not target:
                return None, ("[gcode_macro %s] has no rename_existing target, so the physical handler was "
                              "replaced, not preserved" % alias.upper())
            if target not in commands:
                return None, ("[gcode_macro %s] names rename_existing: %s, but no such command is registered"
                              % (alias.upper(), target))
            if not self._is_upstream_handler(gcode, target, extruder, method):
                return None, ("rename target %s is not the upstream extruder handler (%s.%s); openACE will "
                              "not call an unverified command chain"
                              % (target, type(extruder).__name__, method))
            names[alias] = target
        return (RenamedHeaterPrimitive(gcode, names["m104"], names["m109"]),
                "verified %s / %s as the upstream extruder handlers" % (names["m104"], names["m109"]))

    @staticmethod
    def _is_upstream_handler(gcode, name, extruder, method_name):
        """Is the handler registered for `name` upstream's bound `extruder.<method_name>`?

        `register_command(name, None)` is the only way to SEE a registered handler, so the command is
        removed and put straight back in `finally`. That round-trip is identity-preserving here because a
        `rename_existing` target is always the same kind as its alias (gcode_macro enforces that), and
        `M104`/`M109` are traditional G-code, which `register_command` does not wrap in
        `_get_extended_params`.

        Bound methods compare unequal under `is` on every fresh lookup, so this compares the two halves:
        the instance (`__self__`) and the underlying function (`__func__`).
        """
        handler = gcode.register_command(name, None)
        try:
            if handler is None:
                return False
            return (getattr(handler, "__self__", None) is extruder
                    and getattr(handler, "__func__", None) is getattr(type(extruder), method_name, None))
        finally:
            if handler is not None:
                gcode.register_command(name, handler, desc="Renamed builtin of '%s'" % name)


def load_adapter():
    return ZrUltraAdapter()
```

```python
# klipper/extras/openace_adapter_u1.py
"""Snapmaker U1 adapter, phase-2 subset.

Probed 2026-09-16 through Moonraker only (SSH is off on this unit); see
docs/research/target-environments.md. What that evidence does and does not establish shapes this file:

  * `T0`..`T3` are REGISTERED COMMANDS with no help text and no `gcode_macro` section, so there is no
    macro body to recognise and no way to tell which vendor module owns them without SSH. `T4`..`T31`
    are macros whose body is `SWITCH_OF_EXTENDED_EXTRUDER INDEX=<n>`.
  * `M104`/`M109` are not macros either, so there is no `rename_existing` target to verify.
  * The configured filament sensors are `filament_motion_sensor e0_filament`..`e3_filament` - motion, not
    presence. The vendor also exposes `filament_detect` and `filament_entangle_detect` objects whose
    behaviour is unverified, so neither is treated as a presence signal here.

Nothing here is verified on hardware beyond the command registry: installation on a U1 stays unverified.
"""


class U1Adapter:
    NAME = "u1"
    ADAPTER_VERIFIED = False
    VENDOR_START_COMMANDS = ["SDCARD_PRINT_FILE", "SDCARD_PRINT_FILE_WITH_PARAMETERS"]

    def head_sensor_default(self, head_index):
        """A MOTION sensor, which is a different capability from the ZR-Ultra's switch: it reports that
        filament moved, never that filament is present. Phase 2 only records the name; the load-completion
        strategy that may use it is unresolved until the vendor behaviour is verified (phase 4)."""
        return "filament_motion_sensor e%d_filament" % head_index

    def vendor_macro_names(self, head_count, max_tools):
        """Every T<n> openACE might replace, not just the physical heads: on the U1 the aliases above the
        head count are real vendor macros that a forced takeover has to preserve."""
        return ["T%d" % n for n in range(max(head_count, max_tools))]

    def heater_primitive(self, printer, gcode, settings):
        """No verified physical primitive exists on the U1.

        `M104`/`M109` are registered commands with no `gcode_macro` section, so they are either the
        upstream extruder handlers or vendor-module replacements - and which one cannot be determined
        without SSH. openACE will not route heat through a handler whose behaviour it has not established.
        """
        return None, ("M104/M109 handler provenance unverified on this printer (they are not macros, so "
                      "there is no rename_existing target to verify)")


def load_adapter():
    return U1Adapter()
```

The module itself. Tasks 9 and 10 add the `ownership`, `native commands`, `heater routing`, `print lifecycle` and `publication` sections in place of the marker below; everything else is final here.

```python
# klipper/extras/openace.py
"""openACE Klipper extra: binds the pure-Python openace core into klippy (spec sections 2-4).

This file is the only place that touches Klipper objects. Everything it decides is decided by a pure
function in openace/binding/ or openace/model/; this module translates, registers and marshals threads.
"""
import importlib
import importlib.util
import logging
import os
import sys
import threading

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.abspath(os.path.join(_HERE, "..", ".."))
if os.path.isdir(os.path.join(_ROOT, "openace")) and _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

core = importlib.import_module("openace")
if getattr(core, "__file__", "").replace("\\", "/").endswith("extras/openace.py"):
    raise ImportError("openace core package not found on sys.path; run install/install.sh")

from openace.binding.commands import CORRUPT_STATE, NO_PERSISTENCE, Editor            # noqa: E402
from openace.binding.config_model import ConfigError, build_topology, parse_config   # noqa: E402
from openace.binding.gcode_params import ParamError, serialize_extended_params, strip_openace_tokens  # noqa: E402
from openace.binding.ownership import (HH_COMMANDS, ORIGIN_OPENACE, ORIGIN_OTHER,     # noqa: E402
                                       ORIGIN_VENDOR, Ownership, VendorMacro,
                                       decide_command_registration, decide_ownership)
from openace.binding.publisher import LaneDataPublisher, UrllibTransport             # noqa: E402
from openace.binding.start_parsers import (ParseError, SlicerExpectations,           # noqa: E402
                                           apply_slicer_tool_map, parse_openace_map,
                                           parse_slicer_tool_map)
from openace.binding.state_store import StateStore                                   # noqa: E402
from openace.binding.status import build_status                                      # noqa: E402
from openace.coordinator.temp_policy import route_temp_command                       # noqa: E402
from openace.model.lane_data import project_lane_data                                # noqa: E402
from openace.model.maps import JobMap, MapError, resolve                             # noqa: E402

STATE_KEY = "openace_state"
# Said in status whenever heater routing is unavailable, so nobody has to infer what "unavailable" means.
UNROUTED_NOTE = ("vendor M104/M109 untouched; T<n> on those commands keeps the vendor's physical-head "
                 "meaning; logical tool aliases are not temperature-routed")
TERMINAL = ("complete", "cancelled", "error")
BUSY = ("printing", "paused")
UNESTABLISHED = ("openace: job mapping not established after restart/resume: run OPENACE_JOB_MAP MAP=... "
                 "or OPENACE_JOB_MAP DEFAULT=1")
MAIN_KEYS = ("printer_adapter", "max_virtual_tools", "own_tool_commands", "stock_temp_policy",
             "temp_tolerance", "inventory_publication", "moonraker_url", "ready_band_c", "job_poll_interval")
HEAD_KEYS = ("extruder", "feed", "toolhead_sensor", "nozzle")
UNIT_KEYS = ("generation", "usb_serial", "usb_path", "slots")


def _load_adapter(name):
    path = os.path.join(_HERE, "openace_adapter_%s.py" % name)
    spec = importlib.util.spec_from_file_location("openace_adapter_%s" % name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.load_adapter()


class _StagedJob:
    """A validated but not yet activated job.

    `pairs` and `config_revision` are kept so an M23-staged job can be RE-resolved at M24 time: the
    configuration can change between selecting a file and starting it, and a stale destination must never
    be used. `file` is the path virtual_sdcard reported after the selection succeeded, so a different file
    started later cannot inherit this stage.
    """

    def __init__(self, job_map, job, pairs=None, file=None, config_revision=None):
        self.job_map = job_map
        self.job = job
        self.pairs = pairs
        self.file = file
        self.config_revision = config_revision
        # Set when re-validation refused this stage. A blocked stage is NOT discarded: dropping it would
        # turn a refused M24 into an ordinary start on the next attempt, which is the silent fallback the
        # refusal exists to prevent. It keeps refusing until the configuration is corrected, a new file is
        # selected, or the job context is deliberately cleared.
        self.blocked_reason = None


class OpenACE:
    def __init__(self, config):
        self.printer = config.get_printer()
        self.reactor = self.printer.get_reactor()
        self.gcode = self.printer.lookup_object("gcode")
        main = {k: config.get(k) for k in MAIN_KEYS if config.get(k, None) is not None}
        heads = {}
        for sec in config.get_prefix_sections("openace_head "):
            hid = sec.get_name().split(" ", 1)[1]
            heads[hid] = {k: sec.get(k) for k in HEAD_KEYS if sec.get(k, None) is not None}
        units = {}
        for sec in config.get_prefix_sections("openace_unit "):
            uid = sec.get_name().split(" ", 1)[1]
            units[uid] = {k: sec.get(k) for k in UNIT_KEYS if sec.get(k, None) is not None}
        try:
            self.config, head_cfgs, unit_cfgs = parse_config(main, heads, units)
        except ConfigError as e:
            raise config.error("openace: %s" % e)
        self.adapter = _load_adapter(self.config.printer_adapter)
        # Kept so OPENACE_RESET_STATE can rebuild exactly what the config file declares.
        self._head_cfgs, self._unit_cfgs = head_cfgs, unit_cfgs
        self.store = StateStore(build_topology(head_cfgs, unit_cfgs), self.config.max_virtual_tools)
        self.editor = Editor(self.store, busy_heads=self._busy_heads, job_active=self._job_active,
                             persist=self._persist_candidate, read_only_reason=None)
        self.ownership = Ownership(False, "not decided until klippy:ready")
        self.session_id = 0
        self.state_revision = 0
        self.last_error = None
        self.persistence = "unknown"
        self.inventory_publication = "off" if self.config.inventory_publication == "off" else "pending"
        self.operation = None
        self.drivers_loaded = False
        self.heater_routing = "unavailable"
        self.heater_routing_reason = "not decided until klippy:ready"
        self.heater_primitive = None
        self.expectations = SlicerExpectations(self.config.max_virtual_tools)
        self._current_tool = None
        self._pending_temp = {}
        self._job_map = None
        self._job_depth = 0
        self._start_in_progress = False
        self._staged = None
        self.job_active = False
        self._job_established = True
        self.declined_commands = {}
        self.job = self._default_job()
        self._openace_registered = set()
        self.publisher = None
        self._publisher_generation = 0
        self._requested_revision = 0
        self._poll_timer = None          # owned by the print lifecycle
        self._retry_timer = None         # owned by publication
        self._register_commands()
        self.printer.register_event_handler("klippy:ready", self._on_ready)
        self.printer.register_event_handler("klippy:disconnect", self._on_disconnect)
        self.printer.register_event_handler("klippy:shutdown", self._on_shutdown)

    # ----------------------------------------------------------------- lifecycle
    def _on_ready(self):
        self.session_id = int(self.reactor.monotonic())
        sv = self.printer.lookup_object("save_variables", None)
        if sv is None:
            self.editor.read_only_reason = NO_PERSISTENCE
            self.persistence = "unconfigured"
            self.last_error = NO_PERSISTENCE
            logging.warning("openace: %s", NO_PERSISTENCE)
        else:
            for w in self.store.load_document(sv.allVariables.get(STATE_KEY)):
                logging.warning("openace: %s", w)
                self.last_error = w
            if self.store.document_status == "corrupt":
                self.persistence = "corrupt"
                self.editor.read_only_reason = CORRUPT_STATE
            else:
                self.persistence = "ok"
        self._clear_job("klippy:ready")
        self._decide_ownership()
        self._install_heater_wrappers()
        self._install_lifecycle_hooks()
        self._start_publication()
        self._publish()

    def _on_disconnect(self):
        self._shut_down_background("klippy:disconnect")

    def _on_shutdown(self):
        self._shut_down_background("klippy:shutdown")

    def _shut_down_background(self, reason):
        """Each timer is disarmed through its own owner: publication must never silence the lifecycle poll."""
        self._stop_publication(reason)
        self._stop_lifecycle_poll(reason)

    def _busy_heads(self):
        return []

    def _job_active(self):
        """The Editor's guard. It reconciles FIRST: the poll is background detection, never the safety
        boundary. Otherwise an edit landing inside a poll interval is checked against a job state that is
        already stale - a print can have started or finished a millisecond ago."""
        self._reconcile_print_state()
        return self.job_active

    # ----------------------------------------------------------------- persistence
    def _persist_candidate(self, literal, revision):
        """Called by the Editor BEFORE it swaps the candidate in. Raising aborts the edit."""
        sv = self.printer.lookup_object("save_variables", None)
        if sv is None:
            raise RuntimeError(NO_PERSISTENCE)
        gcmd = self.gcode.create_gcode_command("SAVE_VARIABLE", "SAVE_VARIABLE",
                                               {"VARIABLE": STATE_KEY, "VALUE": literal})
        sv.cmd_SAVE_VARIABLE(gcmd)

    # ----------------------------------------------------------------- status
    def _job_status(self):
        """The job dict plus the state of any staged-but-not-started map, so a blocked stage is visible."""
        job = dict(self.job)
        if self._staged is None:
            job["staged"], job["staged_reason"] = "none", ""
        elif self._staged.blocked_reason:
            job["staged"], job["staged_reason"] = "blocked", self._staged.blocked_reason
        else:
            job["staged"], job["staged_reason"] = "pending", ""
        return job

    def get_status(self, eventtime):
        return build_status(self.store, self.config, self.ownership, self.session_id, self.state_revision,
                            self._job_status(), self.operation, self.last_error, self.inventory_publication,
                            self.drivers_loaded, self.persistence, self.heater_routing,
                            self.heater_routing_reason, self._pending_temp, self.expectations.exps.declared,
                            self.adapter.ADAPTER_VERIFIED, self.declined_commands)

    # ----------------------------------------------------------------- command registration
    def _register(self, name, func, desc=None):
        self.gcode.register_command(name, func, desc=desc)
        self._openace_registered.add(name)

    def _register_commands(self):
        self._register("OPENACE_WIRE", self.cmd_WIRE, "Declare which ACE slots feed a head")
        self._register("OPENACE_UNWIRE", self.cmd_UNWIRE, "Remove wiring for a head")
        self._register("OPENACE_MAP_TOOL", self.cmd_MAP_TOOL, "Assign a virtual tool to a destination")
        self._register("OPENACE_UNMAP_TOOL", self.cmd_UNMAP_TOOL, "Unassign a virtual tool")
        self._register("OPENACE_MAP_DEFAULT", self.cmd_MAP_DEFAULT, "Regenerate the default tool map")
        self._register("OPENACE_SET_FILAMENT", self.cmd_SET_FILAMENT, "Set filament identity for a slot or direct head")
        self._register("OPENACE_RENAME_UNIT", self.cmd_RENAME_UNIT, "Set a unit display name")
        self._register("OPENACE_STATUS", self.cmd_STATUS, "Print openACE topology, maps, and loaded state")
        self._register("OPENACE_SELECT", self.cmd_SELECT, "Select a virtual tool")
        self._register("OPENACE_PREHEAT", self.cmd_PREHEAT, "Speculatively heat the head a virtual tool resolves to")
        self._register("OPENACE_RECOVER", self.cmd_RECOVER, "Record observed loaded state after a failure")
        self._register("OPENACE_JOB_CLEAR", self.cmd_JOB_CLEAR, "Drop the frozen job map")
        self._register("OPENACE_RESET_STATE", self.cmd_RESET_STATE,
                       "Discard an unreadable stored openace_state and start from defaults")
        self._register("OPENACE_JOB_MAP", self.cmd_JOB_MAP,
                       "Establish the job map for a print openACE did not start (after a resume or restart)")

    def _apply(self, gcmd, result):
        if not result.ok:
            raise gcmd.error("openace: %s" % result.message)
        self.state_revision += 1
        self._publish()
        gcmd.respond_info("openace: %s" % result.message)

    @staticmethod
    def _slots(gcmd):
        raw = gcmd.get("SLOTS")
        try:
            return [int(x) for x in str(raw).split(",") if x.strip() != ""]
        except ValueError:
            raise gcmd.error("openace: SLOTS must be comma-separated integers, got %r" % raw)

    def cmd_WIRE(self, gcmd):
        self._apply(gcmd, self.editor.wire(gcmd.get("HEAD"), gcmd.get("UNIT"), self._slots(gcmd)))

    def cmd_UNWIRE(self, gcmd):
        self._apply(gcmd, self.editor.unwire(gcmd.get("HEAD"), gcmd.get("UNIT", None)))

    def cmd_MAP_TOOL(self, gcmd):
        unit = gcmd.get("UNIT", None)
        slot = gcmd.get_int("SLOT", None) if unit else None
        self._apply(gcmd, self.editor.map_tool(gcmd.get_int("TOOL"), gcmd.get("HEAD"), unit, slot))

    def cmd_UNMAP_TOOL(self, gcmd):
        self._apply(gcmd, self.editor.unmap_tool(gcmd.get_int("TOOL")))

    def cmd_MAP_DEFAULT(self, gcmd):
        self._apply(gcmd, self.editor.map_default(gcmd.get("LAYOUT", "head_major")))

    def cmd_SET_FILAMENT(self, gcmd):
        unit = gcmd.get("UNIT", None)
        slot = gcmd.get_int("SLOT", None) if unit else None
        self._apply(gcmd, self.editor.set_filament(gcmd.get("HEAD"), unit, slot, gcmd.get("MATERIAL"),
                                                   gcmd.get("COLOR", ""), gcmd.get_int("TEMP"),
                                                   gcmd.get_int("BED", 0), gcmd.get("NAME", ""),
                                                   gcmd.get_int("SPOOL_ID", None),
                                                   override=bool(gcmd.get_int("OVERRIDE", 0)), rfid_present=False))

    def cmd_RENAME_UNIT(self, gcmd):
        self._apply(gcmd, self.editor.rename_unit(gcmd.get("UNIT"), gcmd.get("NAME")))

    def cmd_STATUS(self, gcmd):
        st = self.get_status(0.0)
        lines = ["openACE %s api %d session %d config_rev %d" % (st["software_version"], st["api_version"],
                                                                 st["session_id"], st["config_revision"]),
                 "ownership: %s (%s)" % ("openACE owns T<n>" if st["capabilities"]["owns_tool_commands"]
                                         else "vendor owns T<n>", st["ownership_reason"]),
                 "persistence: %s; heater routing: %s%s" % (st["persistence"], st["heater_routing"],
                                                            (" (%s)" % st["heater_routing_reason"])
                                                            if st["heater_routing_reason"] else ""),
                 "publication: %s; drivers: %s" % (st["inventory_publication"],
                                                   "loaded" if st["capabilities"]["drivers_loaded"]
                                                   else "not loaded (phase 3)"),
                 "job: %s%s" % (st["job"]["source"], " ACTIVE" if self.job_active else "")]
        for (u, s), h in sorted(self.store.topology.wiring.items()):
            lines.append("wiring: %s <- %s:%d" % (h, u, s))
        for t, d in sorted(st["default_tool_map"].items(), key=lambda kv: int(kv[0])):
            lines.append("T%s -> %s%s" % (t, d["head"], "" if d["unit"] is None else " %s:%d" % (d["unit"], d["slot"])))
        for k, i in sorted(st["inventory"].items()):
            lines.append("filament %s: %s %s %dC" % (k, i["material"] or "-", i["color"] or "-", i["nozzle_temp"]))
        for h, l in sorted(st["loaded"].items()):
            lines.append("loaded %s: %s %s (%s)" % (h, l["state"], l["destination"] or "", l["evidence"]))
        if st["ownership_conflicts"]:
            lines.append("ownership conflicts: %s" % ", ".join(st["ownership_conflicts"]))
        if st["last_error"]:
            lines.append("last_error: %s" % st["last_error"])
        gcmd.respond_info("\n".join(lines))

    # ----- Task 9 adds: ownership, native commands, heater routing, publication -----
    # ----- Task 10 adds: print lifecycle -----

def load_config(config):
    return OpenACE(config)
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `.venv/bin/python -m pytest tests/klipper -v`
Expected: 31 passed (15 harness + 12 load + 4 command tests)

- [ ] **Step 5: Commit**

```bash
git add klipper/extras tests/klipper
git commit -m "feat(klipper): openace extra with config, transactional persistence, status, and editing commands"
```

---

### Task 9: Ownership, T<n> registration, native command stubs, heater routing, and publication

**Files:**
- Modify: `klipper/extras/openace.py`, `klipper/extras/openace_adapter_zr_ultra.py`
- Test: `tests/klipper/test_ownership.py`, `tests/klipper/test_temp_wrapper.py`, `tests/klipper/test_publisher.py`, `tests/klipper/test_u1_profile.py`

**Interfaces:**

*Ownership.* `_vendor_macros()` reads each `T<h>` body from `configfile` settings (`gcode_macro t<h>`, lower-cased) but only for heads whose `gcode_macro T<h>` object exists. `_registered_origins()` classifies **every** currently registered command from `gcode.get_status(eventtime)["commands"]` as `ORIGIN_OPENACE` (openACE registered it this session), `ORIGIN_VENDOR` (a `gcode_macro` object of that name exists) or `ORIGIN_OTHER`. `_decide_ownership()` passes both to `decide_ownership`, which refuses — in auto **and** forced mode — if any `T<n>` or `_OPENACE_VENDOR_T<h>` name belongs to something else, and records the list in `status.ownership_conflicts`. It says nothing about Happy Hare command names: those are `_register_hh_commands`' decision in Task 10, and conflating the two meant a pre-registered `MMU_SLICER_TOOL_MAP` blocked `T<n>` ownership and then got overwritten anyway. When it does own: for each head, `prev = register_command("T<h>", None)` then `register_command("_OPENACE_VENDOR_T<h>", prev)`; then `T0..T<max-1>` are registered to `self.cmd_T`. When it does not own, **nothing is registered or unregistered**, so a stock printer keeps working exactly as before — which is the default, because `own_tool_commands` defaults to `false`.

*Heater routing (adapter-supplied physical primitive).* The wrapper resolves a logical tool to a physical head **once** through `route_temp_command`, then calls `adapter`'s physical primitive; it never re-enters the vendor macro, so no vendor map is applied a second time.
- **Order matters for a T-addressed command: reconcile, guard, then resolve.** `_require_established` runs *before* `route_temp_command`, never after. Resolving first reads `self._job_map` as it stood before reconciliation, so a finished print's override still applies and the command heats the head that job used instead of the one it means now — with an override of `[[0,2]]`, `M104 S210 T0` after the print completes would heat `extruder1` rather than T0's current destination `extruder`. A command with no `T` is passed through untouched and never reaches any of this.
- `ZrUltraAdapter.heater_primitive(printer, gcode, settings)` returns `RenamedHeaterPrimitive` built from the vendor macros' `rename_existing` targets, read from `configfile` settings for `gcode_macro m104` / `gcode_macro m109`. On the ZR-Ultra those are `M99104` and `M99109` (`macros.cfg` 693/664, re-probed 2026-09-16); the names are read at runtime and never hard-coded.
- **The target is verified, not assumed.** A registered `rename_existing` target only proves *some* handler answers to that name — another add-on can have taken over the chain, and calling it blind could re-enter a mapping macro. `_is_upstream_handler` therefore confirms the handler **is** upstream's bound `extruder.cmd_M104` / `cmd_M109`: it removes the command (the only way to see a registered handler), compares `__self__` against `printer.lookup_object("extruder")` and `__func__` against `type(extruder).cmd_M104` — bound methods are never `is`-identical on a fresh lookup, so the two halves are compared — and re-registers it in `finally`. The round trip is identity-preserving because `gcode_macro` forces a rename target to be the same kind as its alias, and `M104`/`M109` are traditional G-code, which `register_command` does not wrap. Any other chain gives `heater_routing: "unavailable"` with the reason `rename target M99104 is not the upstream extruder handler (...)`.
- **There is no synthesised fallback.** If no `[gcode_macro M104]`/`[gcode_macro M109]` exists, if either lacks `rename_existing`, or if the named target is not a registered command, the adapter returns `(None, reason)`, openACE **does not wrap M104/M109 at all**, `status.heater_routing` is `"unavailable"`, and `OPENACE_PREHEAT` refuses with the reason. `heater_routing_reason` is then the adapter's reason followed by the module-level `UNROUTED_NOTE`, so status says outright that M104/M109 are untouched and `T` there keeps its **vendor** meaning — a physical extruder index — with openACE's virtual tool aliases not temperature-routed. The same note is appended when openACE simply does not own `T<n>` (the phase-2 default). `tests/klipper/test_temp_wrapper.py::test_without_a_preserved_primitive_heater_commands_are_left_alone` asserts both the sentence and the behaviour it promises: with `T1` mapped to `h0` slot 1, an unrouted `M104 S200 T1` reaches `extruder1`, the vendor/physical head, not `extruder`. `U1Adapter.heater_primitive` returns `None` in phase 2: no U1 vendor macro set has been read from hardware.
- The wrapper is verified in the harness against `FakeExtruderStub`, which reproduces upstream `extruder.cmd_M104`/`cmd_M109` exactly, covering `S0` shutdown, heating, cooling, `M109` waiting and a non-identity map. `M104 S200` with no `T` passes through to the previous handler untouched.

*Native commands (phase-2 behaviour).* `OPENACE_SELECT` and a `T<n>` alias resolve through the maps and then refuse with "no ACE driver loaded (phase 3); tool T<n> resolves to <destination>"; an unassigned tool reports "T<n> is unassigned; run OPENACE_MAP_TOOL". `OPENACE_PREHEAT` resolves, then refuses if heater routing is unavailable and otherwise reports that preheat needs the phase-3 driver. `OPENACE_RECOVER` refuses. `OPENACE_JOB_CLEAR` is covered in Task 10.

*Publication (threading and timer ownership).* `_start_publication()` builds a `LaneDataPublisher` with a real thread runner, the AFC presence captured once, and an incrementing generation id. `_on_publish_result` runs on the **worker** thread and does nothing but `reactor.register_async_callback(...)`. `_apply_publish_result` runs on the reactor thread: it drops results from a superseded generation, handles a decline by stopping publication, marks `current` **only when the result's revision equals the newest requested revision**, and otherwise marks `stale` and arms `_retry_timer` through `_arm_retry` — the only place a timer is ever created for publication, and the only one `_stop_publication` cancels. It must not touch `_poll_timer`: that belongs to the print lifecycle, and disarming it here once left a finished print marked active forever. `klippy:disconnect` and `klippy:shutdown` go through `_shut_down_background`, which stops each timer via its own owner.

- [ ] **Step 1: Write the failing tests**

```python
# tests/klipper/test_ownership.py
import pytest
from tests.klipper.fake_klippy import FakeCommandError
from tests.klipper.test_openace_load import CFG, boot


def test_default_config_leaves_stock_tool_commands_alone(tmp_path):
    """Roadmap phase 2: initial installation must not disable working stock tool changes."""
    cfg = CFG.replace("own_tool_commands: auto\n", "")
    printer, obj = boot(tmp_path, cfg)
    gcode = printer.lookup_object("gcode")
    st = obj.get_status(0.0)
    assert st["capabilities"]["owns_tool_commands"] is False and "own_tool_commands: false" in st["ownership_reason"]
    assert "_OPENACE_VENDOR_T0" not in gcode.registered_commands()
    gcode.run("T0")
    assert printer.lookup_object("gcode_macro T0").calls          # the vendor macro still runs
    assert st["heater_routing"] == "unavailable"
    reason = st["heater_routing_reason"]
    assert "vendor M104/M109 untouched" in reason
    assert "keeps the vendor's physical-head meaning" in reason
    assert "logical tool aliases are not temperature-routed" in reason


def test_auto_ownership_wraps_vendor_macros_and_registers_aliases(tmp_path):
    printer, obj = boot(tmp_path)
    gcode = printer.lookup_object("gcode")
    st = obj.get_status(0.0)
    assert st["capabilities"]["owns_tool_commands"] is True and "recognized" in st["ownership_reason"]
    names = gcode.registered_commands()
    assert "_OPENACE_VENDOR_T0" in names and "T7" in names and "T8" not in names
    gcode.run("OPENACE_WIRE HEAD=h0 UNIT=ace0 SLOTS=0")
    gcode.run("OPENACE_MAP_DEFAULT")
    with pytest.raises(FakeCommandError, match="no ACE driver loaded.*h0"):
        gcode.run("T0")
    with pytest.raises(FakeCommandError, match="T5 is unassigned"):
        gcode.run("T5")
    gcode.run("_OPENACE_VENDOR_T0")
    assert printer.lookup_object("gcode_macro T0").calls


def test_auto_declines_with_afc_present(tmp_path):
    printer, obj = boot(tmp_path, objects=[("AFC", object())])
    gcode = printer.lookup_object("gcode")
    assert obj.get_status(0.0)["capabilities"]["owns_tool_commands"] is False
    assert "T7" not in gcode.registered_commands() and "_OPENACE_VENDOR_T0" not in gcode.registered_commands()
    assert "OPENACE_SELECT" in gcode.registered_commands()


def test_forced_false_and_unrecognized(tmp_path):
    cfg = CFG.replace("own_tool_commands: auto", "own_tool_commands: false")
    printer, obj = boot(tmp_path, cfg)
    assert obj.get_status(0.0)["capabilities"]["owns_tool_commands"] is False
    cfg2 = CFG.replace("_CHANGE_TOOL T=0", "G28")
    printer2, obj2 = boot(tmp_path, cfg2)
    st = obj2.get_status(0.0)
    assert st["capabilities"]["owns_tool_commands"] is False and "T0" in st["ownership_reason"]


def test_an_alias_owned_by_another_add_on_refuses_ownership(tmp_path):
    """T5 already belongs to somebody else: openACE must refuse rather than overwrite it."""
    printer, config = None, None
    from tests.klipper.fake_klippy import make_printer
    from tests.klipper.loader import load_extra
    printer, config = make_printer(CFG.format(sv=tmp_path / "vars.cfg"),
                                   extruders=("extruder", "extruder1"))
    gcode = printer.lookup_object("gcode")
    marker = []
    gcode.register_command("T5", lambda g: marker.append("other"))
    mod = load_extra()
    from tests.binding.test_publisher import MemTransport
    t = MemTransport()
    mod.OpenACE._make_transport = lambda self: t
    mod.OpenACE._make_runner = lambda self: (lambda fn: fn())
    obj = mod.load_config(config)
    printer.add_object("openace", obj)
    printer.send_event("klippy:ready")
    st = obj.get_status(0.0)
    assert st["capabilities"]["owns_tool_commands"] is False
    assert st["ownership_conflicts"] == ["T5 (held by other)"] and "T5" in st["ownership_reason"]
    gcode.run("T5")
    assert marker == ["other"]                       # the other add-on's handler is intact
    gcode.run("T0")
    assert printer.lookup_object("gcode_macro T0").calls
```

```python
# tests/klipper/test_temp_wrapper.py
"""Heater routing: a logical tool is resolved to a physical head ONCE, then a physical primitive runs.

The ZR-Ultra's vendor `[gcode_macro M104] rename_existing: M104.1` preserves the upstream handler under
M104.1; the harness's FakeExtruderStub reproduces `extruder.cmd_M104`/`cmd_M109` exactly, so these tests
check the real semantics: S0 shutdown, heating, cooling, M109 waiting, and no double mapping.
"""
import pytest
from tests.klipper.fake_klippy import FakeCommandError
from tests.klipper.test_openace_load import CFG, boot


class FakeExtruder:
    def __init__(self, name):
        self._n = name

    def get_name(self):
        return self._n


class FakeToolhead:
    def __init__(self, name):
        self.ext = FakeExtruder(name)

    def get_extruder(self):
        return self.ext


def boot_with_heaters(tmp_path, policy="standard", cfg=CFG):
    cfg = cfg.replace("own_tool_commands: auto", "own_tool_commands: auto\nstock_temp_policy: %s" % policy)
    printer, obj = boot(tmp_path, cfg, objects=[("toolhead", FakeToolhead("extruder"))])
    gcode = printer.lookup_object("gcode")
    gcode.run("OPENACE_WIRE HEAD=h0 UNIT=ace0 SLOTS=0,1")
    gcode.run("OPENACE_MAP_DEFAULT")
    return printer, obj, gcode, printer.lookup_object("heaters")


def test_heater_routing_uses_the_preserved_physical_handler(tmp_path):
    printer, obj, gcode, heaters = boot_with_heaters(tmp_path)
    st = obj.get_status(0.0)
    assert st["heater_routing"] == "routed" and "M99104" in st["heater_routing_reason"]
    vendor = printer.lookup_object("gcode_macro M104")
    gcode.run("M109 S210 T1")                      # T1 -> h0 (extruder index 0), waits
    assert heaters.calls[-1] == ("extruder", 210.0, True)
    gcode.run("M104 S250 T2")                      # T2 -> h1 direct (extruder1 -> index 1)
    assert heaters.calls[-1] == ("extruder1", 250.0, False)
    gcode.run("M104 S0 T2")                        # cooling / shutdown reaches the same physical heater
    assert heaters.calls[-1] == ("extruder1", 0.0, False)
    assert vendor.calls == []                      # the vendor macro is never re-entered: no second mapping
    with pytest.raises(FakeCommandError, match="T6 is unassigned"):
        gcode.run("M104 S200 T6")


def test_a_nonidentity_vendor_map_is_applied_exactly_once(tmp_path):
    """T1 is the second ACE slot on h0, not 'physical head 1'. The physical handler must get head 0."""
    printer, obj, gcode, heaters = boot_with_heaters(tmp_path)
    assert obj.get_status(0.0)["default_tool_map"]["1"] == {"head": "h0", "unit": "ace0", "slot": 1}
    gcode.run("M104 S215 T1")
    assert heaters.calls[-1] == ("extruder", 215.0, False)
    gcode.run("M109 S215 T0")
    assert heaters.calls[-1] == ("extruder", 215.0, True)


def test_m104_without_T_passes_through_to_the_previous_handler(tmp_path):
    printer, obj, gcode, heaters = boot_with_heaters(tmp_path)
    vendor = printer.lookup_object("gcode_macro M104")
    gcode.run("M104 S200")
    assert vendor.calls and vendor.calls[-1]["S"] == "200"
    assert heaters.calls == []                     # openACE routed nothing: the vendor kept its behaviour


def test_without_a_preserved_primitive_heater_commands_are_left_alone(tmp_path):
    """No vendor heater macro at all: there is nothing verified to route to, so openACE routes nothing."""
    cfg = CFG.replace("""[gcode_macro M104]
rename_existing: M99104
gcode:
    M99104 {{{{ rawparams }}}}
[gcode_macro M109]
rename_existing: M99109
gcode:
    M99109 {{{{ rawparams }}}}
""", "")
    printer, obj, gcode, heaters = boot_with_heaters(tmp_path, cfg=cfg)
    st = obj.get_status(0.0)
    reason = st["heater_routing_reason"]
    assert st["heater_routing"] == "unavailable" and "gcode_macro M104" in reason
    # The status must SAY what unavailable means, not leave it to be inferred.
    assert "vendor M104/M109 untouched" in reason
    assert "keeps the vendor's physical-head meaning" in reason
    assert "logical tool aliases are not temperature-routed" in reason
    # And it must be true: T1 is the second ACE slot on h0, but unrouted M104 keeps the vendor/physical
    # meaning of T, so T1 reaches extruder1 -- openACE's virtual alias is not applied.
    assert obj.get_status(0.0)["default_tool_map"]["1"] == {"head": "h0", "unit": "ace0", "slot": 1}
    gcode.run("M104 S200 T1")
    assert heaters.calls[-1] == ("extruder1", 200.0, False)    # straight to upstream, unrouted and unwrapped
    with pytest.raises(FakeCommandError, match="preheat is unavailable"):
        gcode.run("OPENACE_PREHEAT TOOL=1")


def test_a_rename_target_that_is_not_registered_is_refused(tmp_path):
    """A vendor macro can name a rename target that never got registered; openACE must not call it blind."""
    from tests.klipper.loader import load_extra
    printer, obj, gcode, heaters = boot_with_heaters(tmp_path)
    adapter = load_extra("openace_adapter_zr_ultra").load_adapter()
    primitive, reason = adapter.heater_primitive(printer, gcode, {"gcode_macro m104": {"rename_existing": "M99904"},
                                                                  "gcode_macro m109": {"rename_existing": "M99909"}})
    assert primitive is None and "M99904" in reason and "no such command" in reason
    primitive, reason = adapter.heater_primitive(printer, gcode, {"gcode_macro m104": {"gcode": "x"},
                                                                  "gcode_macro m109": {"gcode": "x"}})
    assert primitive is None and "rename_existing" in reason


def test_defer_policy_holds_same_head_alias(tmp_path):
    printer, obj, gcode, heaters = boot_with_heaters(tmp_path, "defer_same_head")
    obj._current_tool = 0
    n = len(heaters.calls)
    gcode.run("M104 S230 T1")
    assert len(heaters.calls) == n and obj.get_status(0.0)["pending_temps"] == {"h0": 230.0}
    gcode.run("M104 S230 T0")
    assert len(heaters.calls) == n + 1


def test_a_rename_target_that_is_not_the_upstream_handler_is_refused(tmp_path):
    """A registered rename target is not proof on its own: another add-on can have taken over the chain.
    openACE verifies the handler IS upstream's extruder method before calling it."""
    printer, obj, gcode, heaters = boot_with_heaters(tmp_path)
    assert obj.get_status(0.0)["heater_routing"] == "routed"
    from tests.klipper.loader import load_extra
    adapter = load_extra("openace_adapter_zr_ultra").load_adapter()
    settings = printer.lookup_object("configfile").get_status(0.0)["settings"]
    # Somebody re-registers M99104 with their own handler, exactly as an add-on chain would.
    interloper = []
    gcode.register_command("M99104", None)
    gcode.register_command("M99104", lambda g: interloper.append(g.get_commandline()))
    primitive, reason = adapter.heater_primitive(printer, gcode, settings)
    assert primitive is None
    assert "M99104 is not the upstream extruder handler" in reason
    # The inspection must put the handler back exactly as it found it.
    gcode.run("M99104 S1 T0")
    assert len(interloper) == 1


def test_the_identity_check_restores_a_genuine_handler(tmp_path):
    printer, obj, gcode, heaters = boot_with_heaters(tmp_path)
    from tests.klipper.loader import load_extra
    adapter = load_extra("openace_adapter_zr_ultra").load_adapter()
    settings = printer.lookup_object("configfile").get_status(0.0)["settings"]
    for _ in range(3):
        primitive, reason = adapter.heater_primitive(printer, gcode, settings)
        assert primitive is not None and "verified M99104 / M99109" in reason
    n = len(heaters.calls)
    gcode.run("M99104 S123 T1")                          # still registered and still the real handler
    assert heaters.calls[n:] == [("extruder1", 123.0, False)]


def test_routed_heating_waits_for_readiness_through_the_physical_primitive(tmp_path):
    printer, obj, gcode, heaters = boot_with_heaters(tmp_path)
    gcode.run("M109 S215 T1")                            # logical T1 -> h0 -> extruder
    assert heaters.calls[-1] == ("extruder", 215.0, True)
    name, waited, still_busy = heaters.waits[-1]
    assert name == "extruder" and waited > 0 and still_busy is False
    gcode.run("M109 S60 T1")                             # cooling waits the same way
    assert heaters.waits[-1][1] > 0 and abs(heaters.heater("extruder").current - 60.0) <= 1.0
    before = printer.get_reactor().monotonic()
    gcode.run("M109 S0 T1")                              # S0 never waits
    assert printer.get_reactor().monotonic() == before and heaters.heater("extruder").target == 0.0


def test_a_shutdown_cancels_a_routed_wait(tmp_path):
    printer, obj, gcode, heaters = boot_with_heaters(tmp_path)
    heaters.ramp_c_per_s = 1.0
    ticks = []
    heaters.on_tick = lambda h: (ticks.append(1), printer.invoke_shutdown("test") if len(ticks) == 2 else None)
    gcode.run("M109 S280 T1")
    assert heaters.waits[-1][2] is True and printer.is_shutdown()


def test_a_T_addressed_heater_command_is_refused_while_the_job_is_unestablished(tmp_path):
    """A T-addressed M104/M109 would heat whichever head the map says, so it is a routed operation."""
    printer, obj, gcode, heaters = boot_with_heaters(tmp_path)
    ps = printer.lookup_object("print_stats")
    obj._install_lifecycle_hooks()
    ps.note_start()                                      # a resume openACE did not start
    printer.get_reactor().advance(3.0)
    assert obj.get_status(0.0)["job"]["state"] == "unestablished"
    n = len(heaters.calls)
    with pytest.raises(FakeCommandError, match="job mapping not established"):
        gcode.run("M104 S200 T1")
    with pytest.raises(FakeCommandError, match="job mapping not established"):
        gcode.run("M109 S200 T1")
    assert len(heaters.calls) == n
    gcode.run("M104 S200")                               # no T: untouched pass-through is unaffected
    assert printer.lookup_object("gcode_macro M104").calls
    gcode.run("OPENACE_JOB_MAP DEFAULT=1")
    gcode.run("M104 S200 T1")
    assert heaters.calls[-1] == ("extruder", 200.0, False)


def test_a_routed_heater_command_is_refused_in_the_polling_window(tmp_path):
    """Codex's case: note_start() followed immediately by a T-addressed M104, with no clock advance."""
    printer, obj, gcode, heaters = boot_with_heaters(tmp_path)
    obj._install_lifecycle_hooks()
    printer.lookup_object("print_stats").note_start()
    n = len(heaters.calls)
    with pytest.raises(FakeCommandError, match="job mapping not established"):
        gcode.run("M104 S210 T0")
    with pytest.raises(FakeCommandError, match="job mapping not established"):
        gcode.run("M109 S210 T1")
    assert len(heaters.calls) == n
    assert obj.get_status(0.0)["job"]["state"] == "unestablished"


# ------------------------------------------- round-6: resolve AFTER the guard, never before

def _finished_override_print(tmp_path):
    """Codex's sequence: an override that sends T0 to h1, then the print finishes with no poll tick.
    The job map is still in memory but no longer applies; the next command must use the default map."""
    printer, obj, gcode, heaters = boot_with_heaters(tmp_path)
    ps = printer.lookup_object("print_stats")
    started = []
    for name, fn in (("SDCARD_PRINT_FILE", lambda g: (started.append(g.get("FILENAME")),
                                                      ps.set_current_file(g.get("FILENAME")), ps.note_start())),
                     ("M23", lambda g: None), ("M24", lambda g: None), ("CANCEL_PRINT", lambda g: None)):
        gcode.register_command(name, None)
        gcode.register_command(name, fn)
    obj._install_lifecycle_hooks()
    gcode.run('SDCARD_PRINT_FILE FILENAME="m.gcode" OPENACE_MAP="[[0,2]]"')
    from openace.model.topology import Destination
    assert obj._job_map.resolve(0) == Destination("h1")        # the override sends T0 to the direct head
    ps.note_complete()                                          # finished; no poll tick has run
    assert obj.job_active is True                               # nothing has reconciled yet
    return printer, obj, gcode, heaters


def test_m104_uses_the_current_map_not_a_finished_jobs_override(tmp_path):
    printer, obj, gcode, heaters = _finished_override_print(tmp_path)
    gcode.run("M104 S210 T0")
    assert heaters.calls[-1] == ("extruder", 210.0, False)      # T0's DEFAULT destination, not extruder1
    assert obj.job_active is False                              # the guard reconciled on the way through


def test_m109_uses_the_current_map_not_a_finished_jobs_override(tmp_path):
    printer, obj, gcode, heaters = _finished_override_print(tmp_path)
    gcode.run("M109 S210 T0")
    assert heaters.calls[-1] == ("extruder", 210.0, True)
    assert obj.job_active is False


def test_a_no_T_command_still_passes_through_untouched(tmp_path):
    printer, obj, gcode, heaters = _finished_override_print(tmp_path)
    vendor = printer.lookup_object("gcode_macro M104")
    n = len(heaters.calls)
    gcode.run("M104 S200")
    assert vendor.calls and vendor.calls[-1]["S"] == "200"
    assert len(heaters.calls) == n                              # openACE routed nothing
```

```python
# tests/klipper/test_u1_profile.py
"""The Snapmaker U1, as Moonraker actually reports it.

Evidence (docs/research/target-environments.md, probed 2026-09-16 through Moonraker; SSH is off):
`printer/objects/query?gcode` -> `gcode.commands` lists `T0`..`T3`, `M104`, `M109`, `M23`, `M24` and
`SDCARD_PRINT_FILE_WITH_PARAMETERS` with `{}` and no help text, and there is no `gcode_macro t0..t3`
section; `T4`..`T31` are macros whose body is `SWITCH_OF_EXTENDED_EXTRUDER INDEX=<n>`. Which vendor module
registers the native handlers is unknown until SSH, so nothing here claims a verified U1 installation.
"""
import pytest
from tests.klipper.fake_klippy import FakeCommandError
from tests.klipper.test_openace_load import boot

U1_CFG = """
[save_variables]
filename: {sv}

[gcode_macro T4]
gcode:
    SWITCH_OF_EXTENDED_EXTRUDER INDEX=4
[gcode_macro T5]
gcode:
    SWITCH_OF_EXTENDED_EXTRUDER INDEX=5
[gcode_macro T6]
gcode:
    SWITCH_OF_EXTENDED_EXTRUDER INDEX=6
[gcode_macro T7]
gcode:
    SWITCH_OF_EXTENDED_EXTRUDER INDEX=7

[openace]
printer_adapter: u1
max_virtual_tools: 8
own_tool_commands: auto

[openace_head h0]
extruder: extruder
feed: ace
toolhead_sensor: filament_motion_sensor e0_filament

[openace_head h1]
extruder: extruder1
feed: ace
toolhead_sensor: filament_motion_sensor e1_filament

[openace_unit ace0]
generation: ace2
usb_serial: U1SERIAL
"""


def u1_registry(vendor_tool_bodies=None):
    """Register the U1's NATIVE tool commands and vendor markers, with no gcode_macro object behind them."""
    def setup(printer):
        gcode = printer.lookup_object("gcode")
        calls = printer.u1_calls = {}
        for head in range(2):
            name = "T%d" % head
            gcode.register_command(name, (lambda n: lambda g: calls.setdefault(n, []).append(1))(name))
        gcode.register_command("SDCARD_PRINT_FILE_WITH_PARAMETERS", lambda g: None)
        gcode.register_command("SM_PRINT_EXTRUDER_PREHEAT", lambda g: None)
        gcode.register_command("SM_PRINT_PREEXTRUDE", lambda g: None)
    return setup


def test_auto_never_takes_over_the_u1_tool_commands(tmp_path):
    printer, obj = boot(tmp_path, U1_CFG, setup=u1_registry())
    st = obj.get_status(0.0)
    assert st["capabilities"]["owns_tool_commands"] is False
    assert "unverified provenance" in st["ownership_reason"]
    assert "command registry" in st["ownership_reason"]
    assert st["vendor_handlers"] == {}
    gcode = printer.lookup_object("gcode")
    gcode.run("T0")
    assert printer.u1_calls.get("T0") == [1]                 # the vendor handler still runs, untouched
    gcode.run("T5")
    assert printer.lookup_object("gcode_macro T5").calls     # and so does the alias macro


def test_forced_takeover_preserves_every_native_handler_and_alias(tmp_path):
    cfg = U1_CFG.replace("own_tool_commands: auto", "own_tool_commands: true")
    printer, obj = boot(tmp_path, cfg, setup=u1_registry())
    gcode = printer.lookup_object("gcode")
    st = obj.get_status(0.0)
    assert st["capabilities"]["owns_tool_commands"] is True
    # T0..T1 are native handlers and T4..T7 are macros; all six registered names must survive.
    assert set(st["vendor_handlers"]) == {"0", "1", "4", "5", "6", "7"}
    names = gcode.registered_commands()
    for n in (0, 1, 4, 5, 6, 7):
        assert "_OPENACE_VENDOR_T%d" % n in names
    gcode.run("_OPENACE_VENDOR_T0")
    assert printer.u1_calls.get("T0") == [1]                 # the preserved native handler still works
    gcode.run("_OPENACE_VENDOR_T5")
    assert printer.lookup_object("gcode_macro T5").calls
    gcode.run("OPENACE_WIRE HEAD=h0 UNIT=ace0 SLOTS=0")
    gcode.run("OPENACE_MAP_DEFAULT")
    with pytest.raises(FakeCommandError, match="no ACE driver loaded"):
        gcode.run("T0")                                       # openACE answers T<n> now


def test_an_unrecognised_alias_macro_refuses_takeover_on_the_u1(tmp_path):
    cfg = U1_CFG.replace("own_tool_commands: auto", "own_tool_commands: true").replace(
        "SWITCH_OF_EXTENDED_EXTRUDER INDEX=6", "G28 ; somebody's own macro")
    printer, obj = boot(tmp_path, cfg, setup=u1_registry())
    st = obj.get_status(0.0)
    assert st["capabilities"]["owns_tool_commands"] is False
    assert st["ownership_conflicts"] == ["T6 (body is not exactly SWITCH_OF_EXTENDED_EXTRUDER INDEX=6)"]
    assert "cannot identify" in st["ownership_reason"]
    printer.lookup_object("gcode").run("T6")
    assert printer.lookup_object("gcode_macro T6").calls      # left exactly where it was


def test_u1_heater_routing_is_unavailable_with_the_reason(tmp_path):
    cfg = U1_CFG.replace("own_tool_commands: auto", "own_tool_commands: true")
    printer, obj = boot(tmp_path, cfg, setup=u1_registry())
    st = obj.get_status(0.0)
    assert st["heater_routing"] == "unavailable"
    assert "handler provenance unverified" in st["heater_routing_reason"]
    assert "vendor M104/M109 untouched" in st["heater_routing_reason"]
    gcode, heaters = printer.lookup_object("gcode"), printer.lookup_object("heaters")
    gcode.run("OPENACE_WIRE HEAD=h0 UNIT=ace0 SLOTS=0,1")
    gcode.run("OPENACE_MAP_DEFAULT")
    # openACE's logical T1 is h0 slot 1 -> the `extruder` heater; the unrouted vendor command instead
    # treats T1 as the PHYSICAL index and heats `extruder1`. That difference is what status now spells out.
    assert obj.get_status(0.0)["default_tool_map"]["1"] == {"head": "h0", "unit": "ace0", "slot": 1}
    gcode.run("M104 S200 T1")
    assert heaters.calls[-1] == ("extruder1", 200.0, False)
    with pytest.raises(FakeCommandError, match="preheat is unavailable"):
        gcode.run("OPENACE_PREHEAT TOOL=1")


def test_the_u1_adapter_is_marked_unverified(tmp_path):
    printer, obj = boot(tmp_path, U1_CFG, setup=u1_registry())
    assert obj.get_status(0.0)["capabilities"]["adapter_verified"] is False
    assert [h["toolhead_sensor"] for h in obj.get_status(0.0)["heads"]] == [
        "filament_motion_sensor e0_filament", "filament_motion_sensor e1_filament"]
```

```python
# tests/klipper/test_publisher.py
from tests.binding.test_publisher import MemTransport
from tests.klipper.test_openace_load import CFG, boot


def boot_with_transport(tmp_path, cfg=CFG, afc=False):
    t = MemTransport()
    objects = [("AFC", object())] if afc else []
    printer, obj = boot(tmp_path, cfg, transport=t, objects=objects)
    return printer, obj, t


def test_publishes_default_map_rows_and_reports_current(tmp_path):
    printer, obj, t = boot_with_transport(tmp_path)
    gcode = printer.lookup_object("gcode")
    gcode.run("OPENACE_WIRE HEAD=h0 UNIT=ace0 SLOTS=0")
    gcode.run("OPENACE_MAP_DEFAULT")
    gcode.run("OPENACE_SET_FILAMENT HEAD=h0 UNIT=ace0 SLOT=0 MATERIAL=PLA COLOR=ff0000 TEMP=210 BED=60")
    printer.get_reactor().advance(0.1)
    rows = t.ns["lane_data"]
    assert rows["openace_tool_0"] == {"lane": "0", "extruder_index": 0, "material": "PLA", "color": "#FF0000",
                                      "bed_temp": 60, "nozzle_temp": 210, "spool_id": None, "weight": None}
    assert rows["openace_tool_1"]["extruder_index"] == 1 and rows["openace_tool_1"]["material"] == ""
    assert obj.get_status(0.0)["inventory_publication"] == "current"


def test_failure_marks_stale_never_raises_and_retries_from_the_reactor(tmp_path):
    printer, obj, t = boot_with_transport(tmp_path)
    t.fail_times = 10
    gcode = printer.lookup_object("gcode")
    gcode.run("OPENACE_WIRE HEAD=h0 UNIT=ace0 SLOTS=0")        # must not raise even though publishing fails
    printer.get_reactor().advance(30)
    st = obj.get_status(0.0)
    assert st["inventory_publication"] == "stale" and "boom" in st["last_error"]
    assert st["config_revision"] == 1                          # configuration succeeded regardless


def test_declines_before_writing_when_foreign_rows_and_afc(tmp_path):
    printer, obj, t = boot_with_transport(tmp_path, afc=True)
    t.ns["lane_data"] = {"lane1": {"lane": "0", "material": "AFC"}}
    gcode = printer.lookup_object("gcode")
    gcode.run("OPENACE_WIRE HEAD=h0 UNIT=ace0 SLOTS=0")
    printer.get_reactor().advance(0.1)
    assert obj.get_status(0.0)["inventory_publication"] == "declined"
    assert t.ns["lane_data"] == {"lane1": {"lane": "0", "material": "AFC"}}   # namespace untouched
    assert t.log == []
    gcode.run("OPENACE_MAP_DEFAULT")                           # no further attempts after the decline
    printer.get_reactor().advance(10)
    assert t.log == [] and obj.get_status(0.0)["inventory_publication"] == "declined"


def test_off_never_publishes(tmp_path):
    cfg = CFG.replace("max_virtual_tools: 8", "max_virtual_tools: 8\ninventory_publication: off")
    printer, obj, t = boot_with_transport(tmp_path, cfg)
    printer.lookup_object("gcode").run("OPENACE_WIRE HEAD=h0 UNIT=ace0 SLOTS=0")
    printer.get_reactor().advance(0.1)
    assert t.ns["lane_data"] == {} and obj.get_status(0.0)["inventory_publication"] == "off"


def test_disconnect_stops_the_publisher(tmp_path):
    printer, obj, t = boot_with_transport(tmp_path)
    printer.send_event("klippy:disconnect")
    printer.lookup_object("gcode").run("OPENACE_WIRE HEAD=h0 UNIT=ace0 SLOTS=0")
    n = len(t.log)
    printer.get_reactor().advance(10)
    assert len(t.log) == n and obj.publisher is None


def test_a_stale_result_does_not_mark_newer_inventory_current(tmp_path):
    printer, obj, t = boot_with_transport(tmp_path)
    from openace.binding.publisher import PublishResult
    obj.inventory_publication = "stale"
    obj._requested_revision = 5
    obj._apply_publish_result(PublishResult(4, True, generation=obj.publisher.generation))
    assert obj.get_status(0.0)["inventory_publication"] == "stale"
    obj._apply_publish_result(PublishResult(5, True, generation=obj.publisher.generation))
    assert obj.get_status(0.0)["inventory_publication"] == "current"
    obj._apply_publish_result(PublishResult(5, False, error="late", generation=obj.publisher.generation + 99))
    assert obj.get_status(0.0)["inventory_publication"] == "current"   # superseded generation dropped
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `.venv/bin/python -m pytest tests/klipper/test_ownership.py tests/klipper/test_temp_wrapper.py tests/klipper/test_publisher.py -v`
Expected: FAIL (ownership never decided; no T handlers; no heater primitive; no publisher)

- [ ] **Step 3: Write minimal implementation**

Add `heater_primitive` and `RenamedHeaterPrimitive` to `klipper/extras/openace_adapter_zr_ultra.py` and the `None` variant to `klipper/extras/openace_adapter_u1.py` (both shown in Task 8), then add these sections to `klipper/extras/openace.py` where Task 8 left the marker:

```python
    # ----------------------------------------------------------------- ownership
    def _vendor_macros(self):
        out = {}
        cf = self.printer.lookup_object("configfile", None)
        settings = cf.get_status(self.reactor.monotonic()).get("settings", {}) if cf is not None else {}
        for name in self.adapter.vendor_macro_names(len(self.store.topology.heads),
                                                    self.config.max_virtual_tools):
            if self.printer.lookup_object("gcode_macro %s" % name, None) is None:
                continue
            src = settings.get("gcode_macro %s" % name.lower(), {}).get("gcode", "") or ""
            out[name] = VendorMacro(name, src)
        return out

    def _registered_origins(self):
        """Classify every currently registered command so the ownership scan can refuse before it clobbers."""
        commands = self.gcode.get_status(self.reactor.monotonic()).get("commands", {})
        origins = {}
        for name in commands:
            if name in self._openace_registered:
                origins[name] = ORIGIN_OPENACE
            elif self.printer.lookup_object("gcode_macro %s" % name, None) is not None:
                origins[name] = ORIGIN_VENDOR
            else:
                origins[name] = ORIGIN_OTHER
        return origins

    def _decide_ownership(self):
        afc = self.printer.lookup_object("AFC", None) is not None
        self.ownership = decide_ownership(self.config.own_tool_commands, afc, self.config.printer_adapter,
                                          self._vendor_macros(), len(self.store.topology.heads),
                                          self.config.max_virtual_tools, self._registered_origins())
        logging.info("openace: ownership: %s", self.ownership.reason)
        if not self.ownership.own:
            return
        for h, private in sorted(self.ownership.vendor_handlers.items()):
            prev = self.gcode.register_command("T%d" % h, None)
            if prev is not None:
                self.gcode.register_command(private, prev, desc="Preserved vendor T%d handler" % h)
                self._openace_registered.add(private)
        for n in range(self.config.max_virtual_tools):
            self.gcode.register_command("T%d" % n, None)
            self._register("T%d" % n, self._make_T(n), "openACE virtual tool T%d" % n)

    def _make_T(self, n):
        def handler(gcmd):
            self._select(gcmd, n)
        return handler

    # ----------------------------------------------------------------- native commands
    def _resolve_or_error(self, gcmd, tool):
        self._require_established(gcmd)
        d = resolve(tool, self._job_map, self.store.default_map)
        if d is None:
            raise gcmd.error("openace: T%d is unassigned; run OPENACE_MAP_TOOL" % tool)
        return d

    def _select(self, gcmd, tool):
        d = self._resolve_or_error(gcmd, tool)
        raise gcmd.error("openace: no ACE driver loaded (phase 3); tool T%d resolves to %s" % (tool, d))

    def cmd_SELECT(self, gcmd):
        self._select(gcmd, gcmd.get_int("TOOL"))

    def cmd_PREHEAT(self, gcmd):
        tool = gcmd.get_int("TOOL")
        d = self._resolve_or_error(gcmd, tool)
        if self.heater_primitive is None:
            raise gcmd.error("openace: preheat is unavailable: %s" % self.heater_routing_reason)
        gcmd.respond_info("openace: preheat skipped: no ACE driver loaded (phase 3); T%d -> %s" % (tool, d))

    def cmd_RECOVER(self, gcmd):
        raise gcmd.error("openace: recovery requires the ACE driver (phase 3)")

    def cmd_RESET_STATE(self, gcmd):
        """Discard everything openACE has stored and start again from what printer.cfg declares.

        This is a real reset, not a flag flip: wiring, the default map, filament identities, unit names and
        loaded state all go back to the configured topology's defaults. It serves both corrupt-state
        recovery and a deliberate "start over", and the response says which one happened.

        The same commit protocol as every edit: build the candidate, PERSIST it, and only then swap. A
        failed write leaves the live configuration exactly as it was. Only the `openace_state` variable is
        written - SAVE_VARIABLE rebuilds the file from save_variables' own copy of every variable, so the
        vendor keys sharing it (box_modify_t0..3, current_extruder, ... on the ZR-Ultra) survive.
        """
        if not gcmd.get_int("FORCE", 0):
            raise gcmd.error("openace: OPENACE_RESET_STATE discards the stored configuration and cannot be "
                             "undone; repeat it with FORCE=1 if that is what you want")
        if self.printer.lookup_object("save_variables", None) is None:
            raise gcmd.error("openace: %s" % NO_PERSISTENCE)
        self._reconcile_print_state()
        if self.job_active:
            raise gcmd.error("openace: a job is active (%s); resetting the configuration under a running "
                             "print would change where its tools resolve. Finish or cancel the print first."
                             % self.job.get("state", "established"))
        if self.operation is not None:
            raise gcmd.error("openace: %s is in progress; wait for it to finish before resetting" % self.operation)
        was_corrupt = self.persistence == "corrupt"
        fresh = StateStore(build_topology(self._head_cfgs, self._unit_cfgs), self.config.max_virtual_tools)
        revision = self.store.config_revision + 1
        try:
            self._persist_candidate(fresh.to_literal(), revision)
        except Exception as e:
            raise gcmd.error("openace: reset failed, so nothing was changed: %s. The in-memory "
                             "configuration is unchanged; the state file's contents are unknown" % e)
        self.store.apply(fresh.topology, fresh.default_map, fresh.identities, fresh.unit_names,
                         fresh.layout, revision)
        self.store.loaded = fresh.loaded
        self.persistence = "ok"
        self.editor.read_only_reason = None
        self.last_error = None
        self.state_revision += 1
        self._publish()
        gcmd.respond_info("openace: %s; wiring, tool maps, filament identities and unit names are back to "
                          "the defaults for the configured topology (other saved variables were not touched)"
                          % ("unreadable stored state discarded" if was_corrupt else "stored state reset"))

    def cmd_JOB_MAP(self, gcmd):
        """Establish a job map for a print openACE did not start.

        Its whole scope is the `unestablished` state: a print observed running with no map behind it. It
        is not a way to set a map before starting (use OPENACE_MAP on the start command) and not a way to
        change one mid-print (a job map is frozen for the print's duration), so it refuses when the
        printer is idle and when the job is already established.
        """
        params = gcmd.get_command_parameters()
        has_map = "MAP" in params
        has_default = "DEFAULT" in params
        if has_default and str(params["DEFAULT"]).strip() != "1":
            raise gcmd.error("openace: DEFAULT takes only the literal value 1 (DEFAULT=1); got %r"
                             % params["DEFAULT"])
        if has_map == has_default:
            raise gcmd.error("openace: give exactly one of MAP=\"[[sliced,virtual],...]\" or DEFAULT=1")
        self._reconcile_print_state()
        if not self.job_active:
            raise gcmd.error("openace: no active print to establish a map for; a start command's "
                             "OPENACE_MAP sets the map for a print openACE starts")
        if self._job_established:
            raise gcmd.error("openace: this job's map is already established and is frozen for the print's "
                             "duration; use OPENACE_JOB_CLEAR after the print if you need to change it")
        if has_default:
            staged = self._frozen_default_job(self._print_file())
        else:
            try:
                pairs = parse_openace_map(gcmd.get("MAP"))
            except ParseError as e:
                raise gcmd.error("openace: MAP rejected: %s" % e)
            job_map = self._resolve_pairs(gcmd, pairs, what="MAP")
            staged = _StagedJob(job_map, {"source": "override", "file": self._print_file(),
                                          "config_revision": self.store.config_revision, "pairs": pairs,
                                          "active": True},
                                pairs=pairs, file=self._print_file(),
                                config_revision=self.store.config_revision)
        self._activate(staged)
        self.job["restored_from"] = "OPENACE_JOB_MAP"
        self.last_error = None
        gcmd.respond_info("openace: job map established from %s" % ("the current default map" if has_default
                                                                    else "the supplied map"))

    def _print_file(self):
        vsd = self.printer.lookup_object("virtual_sdcard", None)
        if vsd is None:
            return None
        return vsd.get_status(self.reactor.monotonic()).get("file_path")

    def cmd_JOB_CLEAR(self, gcmd):
        self._reconcile_print_state()
        if self.job_active:
            printing = self._print_state() in BUSY
            if not gcmd.get_int("FORCE", 0) or printing:
                raise gcmd.error("openace: a job map is active%s; finish or cancel the print, or repeat with "
                                 "FORCE=1 once the printer reports it is not printing"
                                 % (" and the printer reports %s" % self._print_state() if printing else ""))
        self._clear_job("OPENACE_JOB_CLEAR")
        gcmd.respond_info("openace: job map cleared")

    # ----------------------------------------------------------------- heater routing
    def _active_head(self):
        th = self.printer.lookup_object("toolhead", None)
        if th is None:
            return None
        name = th.get_extruder().get_name()
        for h in self.store.topology.heads.values():
            if h.extruder == name:
                return h.id
        return None

    def _install_heater_wrappers(self):
        if not self.ownership.own:
            self.heater_routing = "unavailable"
            self.heater_routing_reason = "openACE does not own T<n>; %s" % UNROUTED_NOTE
            return
        cf = self.printer.lookup_object("configfile", None)
        settings = cf.get_status(self.reactor.monotonic()).get("settings", {}) if cf is not None else {}
        primitive, reason = self.adapter.heater_primitive(self.printer, self.gcode, settings)
        self.heater_primitive = primitive
        if primitive is None:
            self.heater_routing = "unavailable"
            self.heater_routing_reason = "%s; %s" % (reason, UNROUTED_NOTE)
            logging.warning("openace: heater routing unavailable: %s", self.heater_routing_reason)
            return
        self.heater_routing_reason = reason
        self.heater_routing = "routed"
        for cmd in ("M104", "M109"):
            prev = self.gcode.register_command(cmd, None)
            if prev is None:
                continue
            self.gcode.register_command(cmd, self._make_heater_wrapper(cmd, prev), desc="openACE-routed %s" % cmd)

    def _make_heater_wrapper(self, cmd, prev):
        wait = cmd == "M109"

        def handler(gcmd):
            params = gcmd.get_command_parameters()
            if "T" not in params:
                return prev(gcmd)                       # no T: the vendor handler keeps its own behaviour
            # A T-addressed M104/M109 is a routed operation, so the order matters and is: reconcile the
            # print state, apply the guard, and only THEN resolve the destination. Resolving first would
            # read `self._job_map` as it was before reconciliation - the finished print's override - and
            # heat the head that job used rather than the one this command means now.
            try:
                tool = int(params["T"])
                target = float(params.get("S", 0.0))
            except ValueError:
                raise gcmd.error("openace: %s takes numeric T and S values; got T=%r S=%r"
                                 % (cmd, params.get("T"), params.get("S")))
            self._require_established(gcmd)
            try:
                action = route_temp_command(tool, target, wait, self._current_tool, self._active_head(),
                                            self._job_map, self.store.default_map, self.config.stock_temp_policy)
            except ValueError as e:
                raise gcmd.error("openace: %s" % e)
            if action.kind == "passthrough":
                return prev(gcmd)
            if action.kind == "defer":
                self._pending_temp[action.head] = action.target
                gcmd.respond_info("openace: deferred %.0fC for T%d until it is selected (head %s busy)"
                                  % (action.target, tool, action.head))
                return None
            head = self.store.topology.heads[action.head]
            # The logical tool was resolved exactly once, here. The primitive is a PHYSICAL handler, so the
            # vendor's own tool mapping is not applied a second time.
            self.heater_primitive.heat_physical(head.extruder_index, action.target, action.wait)
            return None
        return handler
```

```python
    # ----------------------------------------------------------------- publication
    def _make_transport(self):
        return UrllibTransport(self.config.moonraker_url)

    def _make_runner(self):
        return lambda fn: threading.Thread(target=fn, daemon=True).start()

    def _start_publication(self):
        if self.config.inventory_publication == "off":
            self.publisher = None
            self.inventory_publication = "off"
            return
        transport = self._make_transport()
        if transport is None:
            self.publisher = None
            return
        self._publisher_generation += 1
        self.publisher = LaneDataPublisher(transport, self._make_runner(), self._on_publish_result,
                                           afc_present=self.printer.lookup_object("AFC", None) is not None,
                                           generation=self._publisher_generation)

    def _stop_publication(self, reason):
        """Stop publishing. This touches only publication's own timer: `_poll_timer` belongs to the print
        lifecycle, and disarming it here once left a finished print marked active forever."""
        if self.publisher is not None:
            self.publisher.stop(reason)
            self.publisher = None
        if self._retry_timer is not None:
            self.reactor.update_timer(self._retry_timer, self.reactor.NEVER)
        logging.info("openace: lane_data publication stopped (%s)", reason)

    def _on_publish_result(self, res):
        """Called on the worker thread: hop to the reactor before touching anything else."""
        self.reactor.register_async_callback(lambda et: self._apply_publish_result(res))

    def _apply_publish_result(self, res):
        if self.publisher is None or res.generation != self.publisher.generation:
            return                                        # a superseded publisher's result
        if res.declined:
            self.inventory_publication = "declined"
            self.last_error = res.declined
            self._stop_publication("publication declined")
            logging.warning("openace: %s", res.declined)
            return
        if res.ok:
            if res.revision == self._requested_revision:
                self.inventory_publication = "current"
            return
        self.inventory_publication = "stale"
        self.last_error = "lane_data publish failed: %s" % res.error
        if res.retry_after is not None:
            self._arm_retry(res.retry_after)

    def _arm_retry(self, delay):
        """One retry timer, kept so `_stop_publication` can cancel it. Armed on the reactor thread only."""
        if self._retry_timer is None:
            self._retry_timer = self.reactor.register_timer(self._fire_retry, self.reactor.NEVER)
        self.reactor.update_timer(self._retry_timer, self.reactor.monotonic() + delay)

    def _fire_retry(self, eventtime):
        publisher = self.publisher
        if publisher is not None and not publisher.stopped:
            publisher.retry()
        return self.reactor.NEVER

    def _publish(self):
        if self.publisher is None:
            return
        rows = project_lane_data(self.store.default_map, self.store.topology, self.store.identities)
        self._requested_revision = self.store.config_revision
        self.publisher.request(rows, self.store.config_revision)
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `.venv/bin/python -m pytest tests/klipper -v`
Expected: 62 passed (31 from Task 8 plus 5 ownership + 15 heater + 6 publication + 5 U1 profile)

- [ ] **Step 5: Commit**

```bash
git add klipper/extras tests/klipper
git commit -m "feat(klipper): non-clobbering T ownership, single-resolution heater routing, reactor-safe publication"
```

---

### Task 10: Print lifecycle — start staging, nested wrappers, M23/M24, cancel, terminal-state reconciliation

> **Execution-order ruling (pre-flight scan):** the lifecycle-state primitives (`_reconcile_print_state`, `_mark_unestablished`, `_require_established`, `_stop_lifecycle_poll`, `_arm_poll` and their fields) were already added to `klipper/extras/openace.py` by Task 8 under the same ruling. Verify they match this task's text byte-for-byte rather than adding them again; this task adds the wrappers, staging and `OPENACE_JOB_MAP`.

**Files:**
- Modify: `klipper/extras/openace.py`
- Test: `tests/klipper/test_lifecycle.py`

**Interfaces:**

*What can be hooked.* `print_stats` emits no events and `virtual_sdcard` publishes no start/finish event (see the verified facts). The only hooks are the commands openACE wraps and klippy's own events. Every hook below names where it is registered.

- `_install_lifecycle_hooks()` (called from `_on_ready`) wraps, each by `prev = register_command(name, None)` and skipping a name that is not registered: every command in `adapter.VENDOR_START_COMMANDS` (`SDCARD_PRINT_FILE` for ZR-Ultra; plus `SDCARD_PRINT_FILE_WITH_PARAMETERS` for U1, registered by `virtual_sdcard` / the vendor), `M23` and `M24` (`virtual_sdcard`), and `CANCEL_PRINT` (`pause_resume`, or Fluidd's macro that renamed it). It then calls `_register_hh_commands()` and arms one reconciliation timer.
- `_register_hh_commands()` runs `decide_command_registration` over the Happy Hare names, blocking them all when an `mmu` object exists and declining individually any name another handler already holds. Declines go into `status.declined_commands` and the log; openACE still loads. This is independent of `T<n>` ownership in both directions.
- **The start transaction.** A depth-0 wrapper reconciles **once**, before staging, then sets `_start_in_progress` for the whole transaction and clears it in `finally`. While it is set, `_reconcile_print_state()` returns immediately — for inner wrappers and for poll ticks landing in a reactor yield alike. Without it, `print_stats` still reporting the previous job's terminal state clears the job the outer wrapper just activated, and the printer ends up printing with `job_active` false.
- **Transactional start.** A start wrapper parses and validates into a `_StagedJob` *before* touching live state. Only when staging succeeds does `_activate` clear the previous job and install the new one with `job_active = True`. An invalid map, an unforwardable filename or a busy printer raises and leaves the existing job exactly as it was. If the preserved handler raises, the staged job is cleared and the error re-raised.
- **Nested wrappers.** `_job_depth` counts wrapper entries. Only a depth-0 entry stages or replaces the job; an inner wrapper (a vendor start command that calls `SDCARD_PRINT_FILE` itself) passes straight through, so a `U1 → standard` chain initialises once and the outer override is not overwritten.
- **Explicit `job_active`.** `_job_active()` — the callable the Editor uses — reads this flag, not the presence of a map. It is set by the outermost wrapper on a successful handoff and cleared by a terminal `print_stats` state, by the `CANCEL_PRINT` wrapper and by `klippy:ready`.
- **Ordinary starts freeze the default map.** A start with no `OPENACE_MAP` builds `_frozen_default_job`: an identity `sliced → virtual` `JobMap` over the currently assigned default map. The print therefore uses the snapshot it started with, and wiring or map edits are refused for its whole duration — the same rule as a mapped print.
- **`M23` / `M24`.** `M23`'s filename is the raw remainder (`virtual_sdcard.cmd_M23`), so the wrapper strips only the `OPENACE_*` tokens from `gcmd.get_raw_command_parameters()` and forwards the rest byte-for-byte. It **validates the proposed map before forwarding** — a rejected map raises and the selected file is left alone — and **stages only after the selection succeeds**, binding the stage to the path `virtual_sdcard` reports and to the current configuration revision. `M24` is `do_resume()` upstream for both cases, so the wrapper decides: `job_active` → pass through as a resume; otherwise, if a file is selected, `_staged_for` turns the stage into a job for *this* start and it is activated.
- **A stage is revalidated, never trusted.** Between selecting a file and starting it, both the selection and the configuration can change. `_staged_for` discards a stage whose file is not the one now selected (with a warning, falling back to an ordinary start) and re-resolves the staged pairs against the **current** default map, refusing the start if they no longer resolve. Silently printing with the destinations that were valid at `M23` time is exactly the failure this prevents.
- **A refused start stays refused.** A stage that fails re-validation is **kept**, marked with its reason (`status.job.staged` is `blocked`, with `staged_reason`), and every further `M24` refuses the same way. Dropping it on the first refusal would turn the second attempt into an ordinary start on the default map — silently, with the destinations the operator was just told were wrong. The stage clears only on a successful start with it, a new `M23` or start-command selection, `OPENACE_JOB_CLEAR`, or `CANCEL_PRINT`. `status.job.staged` is `none` / `pending` / `blocked`.
- **Terminal-state reconciliation.** `_reconcile_print_state()` re-reads `print_stats.get_status()["state"]` and clears the job on `complete`/`cancelled`/`error`, except during a start transaction. It runs at the entry of every wrapper, inside every guard, and from `_poll_print_state` — a timer that runs **continuously** at `job_poll_interval` (default 2 s) from `klippy:ready` until shutdown or disconnect. `_clear_job` does not disarm it. A job shorter than one poll interval is therefore still reconciled by the next wrapper entry or guard, so an immediate reprint never inherits the previous job.
- **Timer ownership.** `_poll_timer` belongs here and is disarmed by `_stop_lifecycle_poll`, which `klippy:shutdown` and `klippy:disconnect` call alongside `_stop_publication`. Publication never touches it. It is armed from `klippy:ready` and stays armed, because a print that resumed without openACE has to be noticed even when no job is active.
- **A print openACE did not start fails closed, and the guards check synchronously.** `_require_established` and the Editor's `_job_active` both call `_reconcile_print_state()` before deciding, so a resume is caught in the same command rather than up to `job_poll_interval` later; the poll is background detection, never the boundary. The U1 configures `power_loss_check: True`, and a Klipper restart drops the job map in any case, so a vendor resume can put the printer back into `printing` with no openACE job behind it. `_mark_unestablished` then sets `job.state = "unestablished"`, `restored_from: "none"`, keeps `job_active` true (so configuration stays frozen for the running print) and leaves `_job_map` empty. `_require_established` refuses every routed operation — `OPENACE_SELECT`, an owned `T<n>`, `OPENACE_PREHEAT`, and a T-addressed `M104`/`M109` while routing is active — with one message naming the way out. Untouched heater pass-through never reaches that check.
- **`OPENACE_JOB_MAP MAP="[[s,v],...]" | DEFAULT=1`** is that way out, and its whole scope is the `unestablished` state. Exactly one of the two parameters (both or neither is an error), and `DEFAULT` takes only the literal `1`. It reconciles first and then requires an unestablished job: it refuses when the printer is idle ("no active print to establish a map for" — a start command's `OPENACE_MAP` is how you set the map for a print openACE starts) and when the job is already established ("already established and frozen for the print's duration"). It validates against the *current* configuration, so an invalid map leaves the job unestablished rather than half-applying. On success `restored_from` becomes `OPENACE_JOB_MAP`. Carrying job context across a restart is a later-phase item; phase 2 refuses rather than guesses.
- **`OPENACE_JOB_CLEAR`** reconciles first, then refuses while `job_active` unless `FORCE=1` **and** `print_stats` reports the printer is not printing or paused. It never bypasses the active-print restriction.
- `_clear_job(reason)` drops the job map, the `job_active` flag, the expectations (`SlicerExpectations.clear()`), the pending temperatures and the staged job, and disarms the poll timer.
- `MMU_SLICER_TOOL_MAP` parses, refuses `AUTOMAP`, and applies through `apply_slicer_tool_map`, which validates the whole update before replacing anything; a `ParseError` becomes a command error and changes nothing. `RESET=1` never touches routing.

- [ ] **Step 1: Write the failing tests**

```python
# tests/klipper/test_lifecycle.py
"""Print-lifecycle regression cases from the roadmap phase-2 exit checks:
start failure, EOF, cancel, restart, immediate reprint, pause/resume, nested wrappers, files too short
for timer-only start detection, and "a failed new start cannot erase an unrelated active job".
"""
import pytest
from tests.klipper.fake_klippy import FakeCommandError
from tests.klipper.test_openace_load import CFG, boot


def boot_print(tmp_path, cfg=CFG, extended_parser="v0.12"):
    printer, obj = boot(tmp_path, cfg, extended_parser=extended_parser)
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
    gcode.run("OPENACE_WIRE HEAD=h0 UNIT=ace0 SLOTS=0,1")
    gcode.run("OPENACE_MAP_DEFAULT")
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


def test_slicer_tool_map_and_automap(tmp_path):
    printer, obj, gcode, started, ps = boot_print(tmp_path)
    gcode.run("MMU_SLICER_TOOL_MAP RESET=1 NUM_SLICER_TOOLS=2 PURGE_VOLUMES=0,5,7,0")
    gcode.run('MMU_SLICER_TOOL_MAP TOOL=0 MATERIAL=PLA COLOR=ff0000 TEMP=210 NAME="PLA Red" NOZZLE=0.4')
    exps = obj.expectations.exps
    assert exps.declared and exps.get(0).temp == 210 and exps.purge_volume(1, 0) == 5.0
    assert obj.expectations.num_slicer_tools == 2
    with pytest.raises(FakeCommandError, match="AUTOMAP"):
        gcode.run("MMU_SLICER_TOOL_MAP TOOL=1 AUTOMAP=material")
    before = obj.get_status(0.0)["default_tool_map"]
    gcode.run("MMU_SLICER_TOOL_MAP RESET=1")             # RESET never changes routing
    assert obj.get_status(0.0)["default_tool_map"] == before
    gcode.run('SDCARD_PRINT_FILE FILENAME="m.gcode"')
    ps.note_cancel()
    printer.get_reactor().advance(3.0)
    assert obj.expectations.exps.declared is False


def test_mmu_present_skips_registration(tmp_path):
    printer, obj = boot(tmp_path, objects=[("mmu", object())])
    assert "MMU_SLICER_TOOL_MAP" not in printer.lookup_object("gcode").registered_commands()


# ---------------------------------------------------------------- round-2 regressions

def test_a_nested_start_does_not_inherit_the_previous_terminal_state(tmp_path):
    """Reproduces the nested-start erase: print_stats still reports the PREVIOUS job's terminal state
    while the outer wrapper is mid-transaction, so an inner wrapper that reconciles clears the job that
    was just activated."""
    printer, obj, gcode, started, ps = boot_print(tmp_path)
    gcode.run('SDCARD_PRINT_FILE FILENAME="first.gcode" OPENACE_MAP="[[0,1]]"')
    ps.note_complete()                                   # previous job finished, not yet reconciled
    inner = gcode.register_command("SDCARD_PRINT_FILE", None)

    def vendor_start(g):
        name = g.get("FILENAME")
        return inner(gcode.create_gcode_command("SDCARD_PRINT_FILE",
                                                'SDCARD_PRINT_FILE FILENAME="%s"' % name, {"FILENAME": name}))

    gcode.register_command("SDCARD_PRINT_FILE", vendor_start)
    obj._install_lifecycle_hooks()
    gcode.run('SDCARD_PRINT_FILE FILENAME="second.gcode" OPENACE_MAP="[[1,0]]"')
    assert ps.get_status(0.0)["state"] == "printing"
    assert obj.job_active is True                        # the inner pass must not have cleared it
    job = obj.get_status(0.0)["job"]
    assert job["file"] == "second.gcode" and job["pairs"] == [[1, 0]]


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
        ps.note_complete()
        printer.get_reactor().advance(30.0)
        assert obj.job_active is True                    # polling really is disarmed after the event


def test_a_preregistered_happy_hare_command_is_declined_not_overwritten(tmp_path):
    """Declining T<n> ownership must not make openACE register a command somebody else already owns,
    and declining that command must not stop openACE loading."""
    from tests.klipper.fake_klippy import make_printer
    from tests.klipper.loader import load_extra
    from tests.binding.test_publisher import MemTransport
    printer, config = make_printer(CFG.format(sv=tmp_path / "vars.cfg"), extruders=("extruder", "extruder1"))
    gcode = printer.lookup_object("gcode")
    seen = []
    gcode.register_command("MMU_SLICER_TOOL_MAP", lambda g: seen.append("happy hare"))
    mod = load_extra()
    mod.OpenACE._make_transport = lambda self: MemTransport()
    mod.OpenACE._make_runner = lambda self: (lambda fn: fn())
    obj = mod.load_config(config)
    printer.add_object("openace", obj)
    printer.send_event("klippy:ready")
    st = obj.get_status(0.0)
    assert "MMU_SLICER_TOOL_MAP" in st["declined_commands"]
    assert "already registered by other" in st["declined_commands"]["MMU_SLICER_TOOL_MAP"]
    gcode.run("MMU_SLICER_TOOL_MAP RESET=1")
    assert seen == ["happy hare"]                        # the other add-on's handler still runs
    assert st["capabilities"]["owns_tool_commands"] is True     # T ownership was decided separately


# ------------------------------------------- round-3: a resume openACE did not start fails closed

def test_a_print_openace_did_not_start_leaves_the_job_unestablished(tmp_path):
    """A vendor power-loss resume or a resume after a Klipper restart: the job map from before is gone,
    and guessing is how the wrong filament reaches the wrong head. Fail closed instead."""
    printer, obj, gcode, started, ps = boot_print(tmp_path)
    gcode.run("OPENACE_MAP_TOOL TOOL=0 HEAD=h1")
    ps.note_start()                                      # the vendor resumed a print behind openACE's back
    printer.get_reactor().advance(3.0)                   # the poll notices, with no job of its own
    st = obj.get_status(0.0)
    assert st["job"]["state"] == "unestablished" and st["job"]["restored_from"] == "none"
    assert obj.job_active is True and obj._job_map is None
    for cmd in ("OPENACE_SELECT TOOL=0", "T0", "OPENACE_PREHEAT TOOL=0"):
        with pytest.raises(FakeCommandError, match="job mapping not established"):
            gcode.run(cmd)
    with pytest.raises(FakeCommandError, match="job map is active"):
        gcode.run("OPENACE_UNMAP_TOOL TOOL=0")           # and configuration stays frozen during the print


def test_job_map_default_establishes_the_map_and_unblocks_routing(tmp_path):
    printer, obj, gcode, started, ps = boot_print(tmp_path)
    ps.note_start()
    printer.get_reactor().advance(3.0)
    gcode.run("OPENACE_JOB_MAP DEFAULT=1")
    st = obj.get_status(0.0)
    assert st["job"]["state"] == "established" and st["job"]["restored_from"] == "OPENACE_JOB_MAP"
    assert st["job"]["source"] == "default_frozen"
    with pytest.raises(FakeCommandError, match="no ACE driver loaded"):
        gcode.run("OPENACE_SELECT TOOL=0")               # routed again: it gets as far as phase 3's refusal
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
    with pytest.raises(FakeCommandError, match="no ACE driver loaded"):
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
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `.venv/bin/python -m pytest tests/klipper/test_lifecycle.py -v`
Expected: FAIL (`_install_lifecycle_hooks` missing)

- [ ] **Step 3: Write minimal implementation**

Add this section to `klipper/extras/openace.py`:

```python
    # ----------------------------------------------------------------- print lifecycle
    def _default_job(self):
        return {"source": "default", "file": None, "config_revision": 0, "pairs": [], "active": False,
                "state": "none", "restored_from": "none"}

    def _print_state(self):
        ps = self.printer.lookup_object("print_stats", None)
        if ps is None:
            return None
        return ps.get_status(self.reactor.monotonic()).get("state")

    def _reconcile_print_state(self):
        """print_stats emits no events, so every wrapper entry and every poll re-reads the state.

        Never during a start transaction: between the depth-0 wrapper activating the new job and the
        underlying command actually starting the print, print_stats still reports the PREVIOUS job's
        terminal state. Reconciling there - from an inner wrapper, or from a poll tick landing in a
        reactor yield - would clear the job that was just installed.
        """
        if self._start_in_progress:
            return
        state = self._print_state()
        if self.job_active:
            if state in TERMINAL:
                self._clear_job("print %s" % state)
            return
        if state in BUSY:
            # A print is running that no openACE start wrapper established: a vendor power-loss resume
            # (the U1 configures `power_loss_check: True`), a resume after a Klipper restart, or a start
            # path openACE does not wrap. The job map from before the restart is gone, and guessing is
            # how the wrong filament ends up in the wrong head. Fail closed instead.
            self._mark_unestablished(state)

    def _poll_print_state(self, eventtime):
        """Runs continuously from klippy:ready until shutdown or disconnect, whether or not a job is
        active: a print that resumed without openACE has to be noticed too, and no event announces it.
        Nothing else disarms this timer - in particular `_clear_job` does not, because a cleared job is
        exactly the state in which the next unannounced print must still be seen."""
        self._reconcile_print_state()
        return eventtime + self.config.job_poll_interval

    def _mark_unestablished(self, print_state):
        self._job_map = None
        self._staged = None
        self.job_active = True
        self._job_established = False
        self.job = {"source": "unestablished", "file": None, "config_revision": self.store.config_revision,
                    "pairs": [], "active": True, "state": "unestablished", "restored_from": "none"}
        self.last_error = UNESTABLISHED
        logging.warning("openace: a print is %s but no openACE start established a job map; any OPENACE_MAP "
                        "from before the restart is gone. Routed operations are refused until "
                        "OPENACE_JOB_MAP establishes one.", print_state)

    def _require_established(self, gcmd):
        """Refuse a routed operation whose mapping nobody established.

        Reconciles synchronously first, for the same reason `_job_active` does: a resume that began since
        the last poll tick is exactly the case this guard exists for, and waiting up to `job_poll_interval`
        to notice it would leave a window where routed motion is allowed on a map openACE never validated.
        """
        self._reconcile_print_state()
        if self.job_active and not self._job_established:
            raise gcmd.error(UNESTABLISHED)

    def _stop_lifecycle_poll(self, reason):
        """Disarm the lifecycle poll. Only the lifecycle owns this timer; publication must not touch it."""
        if self._poll_timer is not None:
            self.reactor.update_timer(self._poll_timer, self.reactor.NEVER)
        logging.info("openace: lifecycle polling stopped (%s)", reason)

    def _arm_poll(self):
        """Start the continuous poll. Called once at klippy:ready; only shutdown or disconnect stops it."""
        if self._poll_timer is None:
            return
        self.reactor.update_timer(self._poll_timer, self.reactor.monotonic() + self.config.job_poll_interval)

    def _clear_job(self, reason):
        self._job_map = None
        self.job_active = False
        self._job_established = True
        self.job = self._default_job()
        self.job["config_revision"] = self.store.config_revision
        self.expectations.clear()
        self._pending_temp = {}
        self._staged = None
        logging.info("openace: job context reset (%s)", reason)

    def _frozen_default_job(self, filename):
        """An ordinary start freezes the CURRENT default map, so edits are refused for the whole print and
        the print uses the snapshot it started with."""
        pairs = [[t, t] for t in sorted(self.store.default_map.assigned())]
        job_map = JobMap.from_pairs(pairs, self.store.default_map, max_sliced=self.config.max_virtual_tools)
        return _StagedJob(job_map, {"source": "default_frozen", "file": filename,
                                    "config_revision": self.store.config_revision, "pairs": pairs,
                                    "active": True},
                          pairs=None, file=filename, config_revision=self.store.config_revision)

    def _resolve_pairs(self, gcmd, pairs, what="OPENACE_MAP"):
        try:
            return JobMap.from_pairs(pairs, self.store.default_map, max_sliced=self.config.max_virtual_tools)
        except (ParseError, MapError) as e:
            raise gcmd.error("openace: %s rejected: %s" % (what, e))

    def _stage(self, gcmd, map_text, filename):
        """Parse and validate into a staged job. Raises before anything in the live state is touched."""
        if map_text is None:
            return self._frozen_default_job(filename)
        try:
            pairs = parse_openace_map(map_text)
        except ParseError as e:
            raise gcmd.error("openace: OPENACE_MAP rejected: %s" % e)
        job_map = self._resolve_pairs(gcmd, pairs)
        return _StagedJob(job_map, {"source": "override", "file": filename,
                                    "config_revision": self.store.config_revision, "pairs": pairs,
                                    "active": True},
                          pairs=pairs, file=filename, config_revision=self.store.config_revision)

    def _refuse_if_busy(self, gcmd):
        if self.job_active and self._print_state() in BUSY:
            raise gcmd.error("openace: a job is already active (printer reports %s); openACE will not replace "
                             "the active job map. Cancel the print or run OPENACE_JOB_CLEAR FORCE=1 when idle."
                             % self._print_state())

    def _activate(self, staged):
        self._clear_job("new start")
        self._job_map = staged.job_map
        self.job = dict(staged.job)
        self.job.setdefault("state", "established")
        self.job.setdefault("restored_from", "none")
        self.job_active = True
        self._job_established = True

    def _install_lifecycle_hooks(self):
        for name in self.adapter.VENDOR_START_COMMANDS:
            prev = self.gcode.register_command(name, None)
            if prev is None:
                logging.info("openace: %s is not registered; no start wrapper installed for it", name)
                continue
            self.gcode.register_command(name, self._make_start_wrapper(name, prev),
                                        desc="openACE-wrapped %s" % name)
        prev_m23 = self.gcode.register_command("M23", None)
        if prev_m23 is not None:
            self.gcode.register_command("M23", self._make_m23_wrapper(prev_m23), desc="openACE-wrapped M23")
        prev_m24 = self.gcode.register_command("M24", None)
        if prev_m24 is not None:
            self.gcode.register_command("M24", self._make_m24_wrapper(prev_m24), desc="openACE-wrapped M24")
        prev_cancel = self.gcode.register_command("CANCEL_PRINT", None)
        if prev_cancel is not None:
            def cancel(gcmd, _prev=prev_cancel):
                self._clear_job("CANCEL_PRINT")
                return _prev(gcmd)
            self.gcode.register_command("CANCEL_PRINT", cancel, desc="openACE-wrapped CANCEL_PRINT")
        self._register_hh_commands()
        if self._poll_timer is None:
            self._poll_timer = self.reactor.register_timer(self._poll_print_state, self.reactor.NEVER)
        self._arm_poll()

    def _register_hh_commands(self):
        """Registering a Happy Hare command is its own decision, independent of T<n> ownership.

        Declining to own T<n> must not make openACE register a command somebody else already holds, and
        declining that command must not stop openACE loading: it is dropped, listed in status and logged.
        """
        blocked = {}
        if self.printer.lookup_object("mmu", None) is not None:
            blocked = {name: "an mmu object exists; the command belongs to Happy Hare" for name in HH_COMMANDS}
        to_register, declined = decide_command_registration(HH_COMMANDS, self._registered_origins(), blocked)
        self.declined_commands.update(declined)
        for name, reason in sorted(declined.items()):
            logging.info("openace: not registering %s: %s", name, reason)
        for name in to_register:
            if name in self._openace_registered:
                continue
            self._register(name, self.cmd_SLICER_TOOL_MAP,
                           "Per-tool slicer expectations (Happy Hare vocabulary)")

    def _make_start_wrapper(self, name, prev):
        def handler(gcmd):
            depth = self._job_depth
            if depth == 0:
                # Reconcile ONCE, before anything is staged, then suppress reconciliation for the whole
                # transaction (inner wrappers and poll ticks alike) until the outermost wrapper returns.
                self._reconcile_print_state()
            self._job_depth += 1
            try:
                if depth > 0:
                    return prev(gcmd)                   # a nested wrapper never re-stages the job
                self._start_in_progress = True
                self._refuse_if_busy(gcmd)
                params = dict(gcmd.get_command_parameters())
                map_text = params.pop("OPENACE_MAP", None)
                for k in [k for k in params if k.startswith("OPENACE_")]:
                    params.pop(k)
                staged = self._stage(gcmd, map_text, params.get("FILENAME"))
                try:
                    line = serialize_extended_params(name, params)
                except ParamError as e:
                    raise gcmd.error("openace: cannot forward %s: %s" % (name, e))
                self._activate(staged)
                try:
                    return prev(self.gcode.create_gcode_command(name, line, params))
                except Exception:
                    self._clear_job("start failed")
                    raise
            finally:
                self._job_depth -= 1
                if depth == 0:
                    self._start_in_progress = False
        return handler

    def _make_m23_wrapper(self, prev):
        def handler(gcmd):
            self._reconcile_print_state()
            if self._job_depth > 0:
                return prev(gcmd)
            self._refuse_if_busy(gcmd)
            raw = gcmd.get_raw_command_parameters()
            remainder, tokens = strip_openace_tokens(raw)
            map_text = tokens.get("OPENACE_MAP")
            # Validate the proposed map BEFORE forwarding: a rejected map must not change the selected file.
            pairs = None
            if map_text is not None:
                try:
                    pairs = parse_openace_map(map_text)
                except ParseError as e:
                    raise gcmd.error("openace: OPENACE_MAP rejected: %s" % e)
                self._resolve_pairs(gcmd, pairs)
            # M23's filename IS the raw remainder (virtual_sdcard.cmd_M23), so it is forwarded byte-for-byte.
            line = "M23" + ((" " + remainder) if remainder else "")
            result = prev(self.gcode.create_gcode_command("M23", line, {}))
            # Only a SUCCESSFUL selection produces a stage, and it is bound to the file the printer
            # actually selected, not to the text we were handed.
            vsd = self.printer.lookup_object("virtual_sdcard", None)
            selected = vsd.get_status(self.reactor.monotonic()).get("file_path") if vsd is not None else None
            self._staged = _StagedJob(None, None, pairs=pairs, file=selected,
                                      config_revision=self.store.config_revision)
            return result
        return handler

    def _make_m24_wrapper(self, prev):
        def handler(gcmd):
            self._reconcile_print_state()
            if self.job_active or self._job_depth > 0:
                return prev(gcmd)                        # M24 on an active job is a resume
            vsd = self.printer.lookup_object("virtual_sdcard", None)
            selected = vsd.get_status(self.reactor.monotonic()).get("file_path") if vsd is not None else None
            if selected is None:
                return prev(gcmd)
            self._start_in_progress = True
            try:
                staged = self._staged_for(gcmd, selected)
                self._activate(staged)
                try:
                    return prev(gcmd)
                except Exception:
                    self._clear_job("start failed")
                    raise
            finally:
                self._start_in_progress = False
        return handler

    def _staged_for(self, gcmd, selected):
        """Turn an M23 stage into a job for THIS start, or fall back to an ordinary start.

        Two things can have changed since the file was selected: the selection itself (another M23, or a
        different path), and the configuration the map resolved against. A stage for a different file is
        discarded with a warning; a stage whose map no longer resolves refuses the start outright, because
        silently printing with the previous destinations is the failure this guards against.
        """
        staged = self._staged
        if staged is None:
            return self._frozen_default_job(selected)
        if staged.file != selected:
            logging.warning("openace: discarding the job staged for %r; %r is selected now",
                            staged.file, selected)
            gcmd.respond_info("openace: the staged map was for %r but %r is selected; starting with the "
                              "current default map" % (staged.file, selected))
            self._staged = None
            return self._frozen_default_job(selected)
        if staged.pairs is None:
            self._staged = None
            return self._frozen_default_job(selected)
        if staged.config_revision != self.store.config_revision:
            logging.info("openace: re-resolving the staged map against configuration revision %d (staged at %d)",
                         self.store.config_revision, staged.config_revision)
        try:
            job_map = self._resolve_pairs(gcmd, staged.pairs, what="the map staged by M23")
        except Exception as e:
            # Keep the stage and remember why. Every further M24 refuses the same way until the map
            # resolves again or the stage is replaced or cleared deliberately.
            staged.blocked_reason = str(e)
            raise
        staged.blocked_reason = None
        self._staged = None
        return _StagedJob(job_map, {"source": "override", "file": selected,
                                    "config_revision": self.store.config_revision, "pairs": staged.pairs,
                                    "active": True},
                          pairs=staged.pairs, file=selected, config_revision=self.store.config_revision)

    def cmd_SLICER_TOOL_MAP(self, gcmd):
        try:
            p = parse_slicer_tool_map(gcmd.get_command_parameters())
        except ParseError as e:
            raise gcmd.error("openace: %s" % e)
        if p.automap:
            raise gcmd.error("openace: AUTOMAP is not supported in this release")
        try:
            warnings = apply_slicer_tool_map(self.expectations, p)
        except ParseError as e:
            raise gcmd.error("openace: %s" % e)
        for w in warnings:
            gcmd.respond_info("openace: %s" % w)
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `.venv/bin/python -m pytest tests/binding tests/klipper -v`
Expected: 192 passed (79 binding + 113 Klipper: 15 harness, 12 load, 4 commands, 5 ownership, 15 heater, 6 publication, 5 U1 profile, 51 lifecycle)

- [ ] **Step 5: Commit**

```bash
git add klipper/extras/openace.py tests/klipper/test_lifecycle.py
git commit -m "feat(klipper): transactional print-start staging, nested wrappers, raw M23, polled terminal-state reconciliation"
```

---

### Task 11: Config templates and the additive installer with preflight, fingerprints and rollback

**Files:**
- Create: `config/openace-zr_ultra.cfg`, `config/openace-u1.cfg`, `install/profiles/zr_ultra.env`, `install/profiles/u1.env`, `install/openace_install_helper.py`, `install/install.sh`, `install/uninstall.sh`
- Test: `tests/install/__init__.py`, `tests/install/test_install.py`

**Interfaces:**
- Profile files are `KEY=VALUE` shell fragments: `VERIFIED`, `KLIPPER_DIR`, **`KLIPPER_PYTHON`**, `CONFIG_DIR`, `PRINTER_CFG`, `KLIPPER_SERVICE`, `MOONRAKER_CONF` (optional), `TEMPLATE`. Both printers' values come from `docs/research/target-environments.md`. `KLIPPER_PYTHON` is stated **explicitly per profile and never derived from a venv layout**: `/home/t13dp/klippy-env/bin/python` on the ZR-Ultra, `/usr/bin/python3` on the U1, which has no venv at all. `u1` carries `VERIFIED=0`, and the installer says so out loud at every run.
- **The import mechanism is a package symlink, not a `.pth`.** `install.sh` links `<repo>/openace` to `<KLIPPER_DIR>/klippy/openace`. That directory is `sys.path[0]` for `klippy.py`, so `import openace` resolves with no `site-packages` involvement — which is what makes the U1 installable at all, since it has no venv and its system `site-packages` may be read-only. Preflight requires `<KLIPPER_DIR>/klippy` writable and the destination absent or already this checkout's symlink; after linking, the installer **proves** the import by running `KLIPPER_PYTHON -c "import openace"` with the working directory set to `<KLIPPER_DIR>/klippy` and checking the resolved `__file__` lands inside the repo. A failure there rolls the run back like any other.
- **Templates set `own_tool_commands: false` explicitly**, with a comment saying to leave it there until the phase-3 motion acceptance run, so a phase-2 installation never disables working stock tool changes.
- `install/openace_install_helper.py` does every text and fingerprint operation, taking **paths as arguments**: `sha256-file`, `sha256-text`, `write-text`, `list-includes`, `has-section <section> <cfg>` (searching `printer.cfg` **and everything it includes**, globs resolved, recursion guarded), `append-block <file> <tag> <body-file>` and `remove-block <file> <tag> <sha256>`. Appended blocks are delimited by `# >>> openACE <tag> >>>` / `# <<< openACE <tag> <<<`, so uninstall can find and verify exactly what was added and leave everything written afterwards alone. There is no `bash -c "<interpolated>"` anywhere, so a path containing a quote or a space cannot become shell syntax.
- `install/install.sh --printer <name> [--root DIR] [--dry-run] [--source DIR] [--fail-after STEP]`:
  1. **Preflight computes every destination and checks every conflict before writing anything**: extras directory writable; `klippy-env` interpreter present and 3.8–3.11; `save_variables.py` present; config directory writable; `printer.cfg` present; `python3` available for the helper; site-packages inside `KLIPPY_ENV`; an extras destination that is a regular file or a symlink pointing elsewhere; an `[openace]` section anywhere in the included config tree other than `openace.cfg`; whether `[save_variables]`, the include line, the template and the Moonraker block are needed at all. When `[save_variables]` already exists it also resolves its `filename` option (`helper get-option`, searching the include tree). `--dry-run` prints the plan and stops here.
  1b. **The shared variables file is copied first.** openACE shares that file with whatever already lives in it — vendor state on the ZR-Ultra — and `SAVE_VARIABLE` rewrites the whole file, so the very first apply step copies it to `openace-save-variables-backup-<stamp>` and records `savevars <file> <sha256 of the copy> <copy path>`. It is the only thing a user can restore from after a failed in-place write, so the persistence text may promise restoration only from this copy. Uninstall reports it and never removes it.
  1c. **Persistence is preflighted, not discovered at runtime.** `save_variables.py` must exist under `klippy/extras`, and the variables file's destination must be usable: an existing file writable, or its directory writable for one openACE will create. A printer where openACE could never save state is refused before anything is written.
  2. **Apply with a rollback journal.** Each write first appends an undo record (remove this file / restore this copy) to a per-run journal. Any failure — including `--fail-after <step>`, the test hook — triggers an `ERR` trap that replays the journal in reverse, restores the manifest to its pre-run contents and exits non-zero, leaving the tree as it was.
  3. **Manifest.** `$CONFIG_DIR/openace-install.manifest` holds one tab-separated record per destination: `<kind>`, `<path>`, `<sha256 of what was installed>`, `<extra>` (the previous state or the block tag). Kinds: `package`, `symlink`, `savevars`, `backup`, `append`, `template`.
  - What openACE writes *into* a config file is the printer's path, not the `--root`-prefixed one the script is touching, so a `[save_variables]` section it appends is valid for Klipper and stable across repeated fixture runs.
  4. Print the restart instruction; never restart, never use sudo.
- `install/uninstall.sh --printer <name> [--root DIR]` reads the manifest in reverse and removes an entry **only when what is there now still matches the recorded fingerprint**: a symlink now pointing elsewhere, or an edited block is reported and left in place, and the run says so. `openace.cfg`, the variables file and the pre-install backup always stay.
- Idempotence: a second install makes no second backup, no duplicate lines and no new manifest entries.

- [ ] **Step 1: Write the failing tests**

```python
# tests/install/test_install.py
"""Installer tests.

The two printers are shaped differently and both are exercised:

  * the ZR-Ultra profile has a klippy-env, so its fixture builds a REAL virtualenv and points
    `KLIPPER_PYTHON` at it;
  * the U1 profile has no venv at all - Moonraker reports `python_path /usr/bin/python3` - so its fixture
    provides a plain interpreter at that path inside the fixture root.

The installer accepts Klipper on Python 3.8-3.11, so these tests only run under an interpreter it accepts;
the Makefile gate runs them under 3.8, 3.9 and 3.11 (the ZR-Ultra runs 3.9.2; Moonraker reports 3.11.8 on
the U1, with Klipper's own interpreter version pending SSH).
"""
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SUPPORTED = (3, 8) <= sys.version_info[:2] <= (3, 11)

pytestmark = pytest.mark.skipif(
    not SUPPORTED,
    reason="install.sh accepts klippy-env Python 3.8-3.11; this interpreter is %d.%d, so the fixture venv "
           "would be refused. Run `make test` (3.8 and 3.9) for installer coverage."
           % sys.version_info[:2])


def fixture_root(tmp_path, name="root"):
    """A fake ZR-Ultra root: a REAL venv for klippy-env, which is what KLIPPER_PYTHON points at."""
    root = tmp_path / name
    (root / "home/t13dp/klipper/klippy/extras").mkdir(parents=True)
    (root / "home/t13dp/klipper/klippy/extras/save_variables.py").write_text("# stub\n")
    (root / "home/t13dp/klipper/klippy/klippy.py").write_text("# stub\n")
    subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(root / "home/t13dp/klippy-env")], check=True)
    cfg = root / "home/t13dp/printer_data/config"
    cfg.mkdir(parents=True)
    (cfg / "printer.cfg").write_text("[include macros.cfg]\n[virtual_sdcard]\npath: /tmp\n")
    (cfg / "macros.cfg").write_text("[gcode_macro HELLO]\ngcode:\n  M117 hi\n")
    return root


def u1_fixture_root(tmp_path, name="u1root"):
    """A fake U1 root: no venv anywhere, a plain interpreter at the path Moonraker reported."""
    root = tmp_path / name
    (root / "home/lava/klipper/klippy/extras").mkdir(parents=True)
    (root / "home/lava/klipper/klippy/extras/save_variables.py").write_text("# stub\n")
    (root / "home/lava/klipper/klippy/klippy.py").write_text("# stub\n")
    (root / "usr/bin").mkdir(parents=True)
    os.symlink(sys.executable, str(root / "usr/bin/python3"))
    cfg = root / "home/lava/printer_data/config"
    cfg.mkdir(parents=True)
    (cfg / "printer.cfg").write_text("[include fluidd.cfg]\n[virtual_sdcard]\npath: /home/lava/printer_data/gcodes\npower_loss_check: True\n")
    (cfg / "fluidd.cfg").write_text("[gcode_macro T4]\ngcode:\n  SWITCH_OF_EXTENDED_EXTRUDER INDEX=4\n")
    return root


def run(args, root, script="install.sh", printer="zr_ultra"):
    cmd = ["bash", str(ROOT / "install" / script), "--printer", printer, "--root", str(root)]
    if script == "install.sh":
        cmd += ["--source", str(ROOT)]
    return subprocess.run(cmd + args, capture_output=True, text=True)


def cfgdir(root):
    return root / "home/t13dp/printer_data/config"


def package_link(root):
    return root / "home/t13dp/klipper/klippy/openace"


def test_dry_run_changes_nothing(tmp_path):
    root = fixture_root(tmp_path)
    r = run(["--dry-run"], root)
    assert r.returncode == 0, r.stderr
    assert not (root / "home/t13dp/klipper/klippy/extras/openace.py").exists()
    assert "[include openace.cfg]" not in (cfgdir(root) / "printer.cfg").read_text()
    assert not (cfgdir(root) / "openace-install.manifest").exists()
    assert not package_link(root).exists()


def test_install_is_additive_and_idempotent(tmp_path):
    root = fixture_root(tmp_path)
    r = run([], root)
    assert r.returncode == 0, r.stderr + r.stdout
    extras = root / "home/t13dp/klipper/klippy/extras"
    assert (extras / "openace.py").is_symlink() and (extras / "openace_adapter_zr_ultra.py").is_symlink()
    text = (cfgdir(root) / "printer.cfg").read_text()
    assert text.count("[include openace.cfg]") == 1 and text.count("[save_variables]") == 1
    assert "[include macros.cfg]" in text
    assert (cfgdir(root) / "openace.cfg").exists() and list(cfgdir(root).glob("printer.cfg.openace-backup-*"))
    assert package_link(root).is_symlink() and os.readlink(str(package_link(root))) == str(ROOT / "openace")
    manifest = (cfgdir(root) / "openace-install.manifest").read_text()
    for kind in ("package", "symlink", "backup", "append", "template"):
        assert kind in manifest
    assert all(len(line.split("\t")) == 4 for line in manifest.strip().splitlines())
    r2 = run([], root)
    assert r2.returncode == 0, r2.stderr
    assert (cfgdir(root) / "printer.cfg").read_text().count("[include openace.cfg]") == 1
    assert len(list(cfgdir(root).glob("printer.cfg.openace-backup-*"))) == 1


def test_the_template_says_ownership_is_off(tmp_path):
    root = fixture_root(tmp_path)
    assert run([], root).returncode == 0
    text = (cfgdir(root) / "openace.cfg").read_text()
    assert "own_tool_commands: false" in text and "phase-3 motion acceptance" in text


def test_uninstall_reverses_the_manifest_and_keeps_later_edits(tmp_path):
    root = fixture_root(tmp_path)
    assert run([], root).returncode == 0
    pcfg = cfgdir(root) / "printer.cfg"
    pcfg.write_text(pcfg.read_text() + "\n[gcode_macro ADDED_LATER]\ngcode:\n  M117 later\n")
    (cfgdir(root) / "openace.cfg").write_text("# user edited\n")
    r = run([], root, script="uninstall.sh")
    assert r.returncode == 0, r.stderr
    assert not (root / "home/t13dp/klipper/klippy/extras/openace.py").exists()
    assert not package_link(root).exists()
    text = pcfg.read_text()
    assert "[include openace.cfg]" not in text and "[save_variables]" not in text
    assert "[include macros.cfg]" in text and "ADDED_LATER" in text     # the later edit survived
    assert (cfgdir(root) / "openace.cfg").read_text() == "# user edited\n"
    assert not (cfgdir(root) / "openace-install.manifest").exists()


def test_uninstall_keeps_anything_edited_since_install(tmp_path):
    root = fixture_root(tmp_path)
    assert run([], root).returncode == 0
    pcfg = cfgdir(root) / "printer.cfg"
    pcfg.write_text(pcfg.read_text().replace("[include openace.cfg]", "[include openace.cfg]\n# my note"))
    extras = root / "home/t13dp/klipper/klippy/extras"
    os.unlink(str(extras / "openace.py"))
    os.symlink("/dev/null", str(extras / "openace.py"))
    r = run([], root, script="uninstall.sh")
    assert r.returncode == 0, r.stderr
    assert "my note" in pcfg.read_text() and "[include openace.cfg]" in pcfg.read_text()
    assert os.readlink(str(extras / "openace.py")) == "/dev/null"
    assert "kept" in r.stderr


def test_rollback_after_a_later_step_fails(tmp_path):
    root = fixture_root(tmp_path)
    before = (cfgdir(root) / "printer.cfg").read_text()
    r = run(["--fail-after", "include"], root)
    assert r.returncode != 0 and "rolling back" in r.stderr
    assert (cfgdir(root) / "printer.cfg").read_text() == before
    assert not (root / "home/t13dp/klipper/klippy/extras/openace.py").exists()
    assert not package_link(root).exists()
    assert not list(cfgdir(root).glob("printer.cfg.openace-backup-*"))
    assert (cfgdir(root) / "openace-install.manifest").read_text() == ""
    assert run([], root).returncode == 0                 # a clean install still works afterwards


def test_preconditions_fail_cleanly(tmp_path):
    root = fixture_root(tmp_path)
    os.unlink(str(root / "home/t13dp/klipper/klippy/extras/save_variables.py"))
    r = run([], root)
    assert r.returncode != 0 and "save_variables" in (r.stderr + r.stdout)
    assert not (root / "home/t13dp/klipper/klippy/extras/openace.py").exists()


def test_a_foreign_extras_file_is_refused_before_anything_is_written(tmp_path):
    root = fixture_root(tmp_path)
    extras = root / "home/t13dp/klipper/klippy/extras"
    (extras / "openace.py").write_text("# somebody else's copy\n")
    r = run([], root)
    assert r.returncode != 0 and "not a symlink" in (r.stderr + r.stdout)
    assert (extras / "openace.py").read_text() == "# somebody else's copy\n"
    assert not package_link(root).exists()
    (extras / "openace.py").unlink()
    os.symlink("/dev/null", str(extras / "openace.py"))
    r = run([], root)
    assert r.returncode != 0 and "not to this checkout" in (r.stderr + r.stdout)


def test_a_foreign_package_link_is_refused_before_anything_is_written(tmp_path):
    root = fixture_root(tmp_path)
    os.symlink("/somewhere/else", str(package_link(root)))
    r = run([], root)
    assert r.returncode != 0 and "not to this checkout" in (r.stderr + r.stdout)
    assert os.readlink(str(package_link(root))) == "/somewhere/else"
    assert not (root / "home/t13dp/klipper/klippy/extras/openace.py").exists()
    package_link(root).unlink()
    package_link(root).write_text("# a real directory entry, not a link\n")
    r = run([], root)
    assert r.returncode != 0 and "not a symlink" in (r.stderr + r.stdout)


def test_the_package_is_importable_by_the_klipper_interpreter(tmp_path):
    """The whole point of the link: `import openace` must resolve from klippy.py's own directory, with no
    site-packages involved, because the U1 has no venv to put anything in."""
    root = fixture_root(tmp_path)
    r = run([], root)
    assert r.returncode == 0, r.stderr + r.stdout
    assert "verified:" in r.stdout and "imports openace from" in r.stdout
    klippy = root / "home/t13dp/klipper/klippy"
    env = dict(os.environ)
    env.pop("PYTHONPATH", None)
    proof = subprocess.run([str(root / "home/t13dp/klippy-env/bin/python"), "-c",
                            "import openace, os; print(os.path.realpath(openace.__file__))"],
                           cwd=str(klippy), capture_output=True, text=True, env=env)
    assert proof.returncode == 0, proof.stderr
    assert proof.stdout.strip() == str((ROOT / "openace" / "__init__.py").resolve())


def test_the_u1_profile_installs_without_a_venv(tmp_path):
    """Moonraker reports python_path /usr/bin/python3 on the U1: no klippy-env exists to write into."""
    root = u1_fixture_root(tmp_path)
    r = run([], root, printer="u1")
    assert r.returncode == 0, r.stderr + r.stdout
    assert "not verified on hardware" in (r.stdout + r.stderr)      # the profile says so out loud
    link = root / "home/lava/klipper/klippy/openace"
    assert link.is_symlink() and os.readlink(str(link)) == str(ROOT / "openace")
    cfg = root / "home/lava/printer_data/config"
    text = (cfg / "printer.cfg").read_text()
    assert text.count("[save_variables]") == 1                       # the U1 has none: openACE adds it
    assert "[include openace.cfg]" in text and "[include fluidd.cfg]" in text
    assert (cfg / "openace.cfg").read_text().startswith("# UNVERIFIED")
    assert "printer_adapter: u1" in (cfg / "openace.cfg").read_text()
    r2 = subprocess.run(["bash", str(ROOT / "install/uninstall.sh"), "--printer", "u1", "--root", str(root)],
                        capture_output=True, text=True)
    assert r2.returncode == 0, r2.stderr
    assert not link.exists() and "[save_variables]" not in (cfg / "printer.cfg").read_text()


def test_an_unwritable_variables_directory_is_refused(tmp_path):
    root = zr_like_root(tmp_path)
    cfg = cfgdir(root)
    (cfg / "macros.cfg").write_text("[save_variables]\nfilename: /nonexistent/dir/saved_variables.cfg\n")
    r = run([], root)
    assert r.returncode != 0 and "is not writable" in (r.stderr + r.stdout)
    assert not package_link(root).exists()


def test_sections_in_included_files_are_found(tmp_path):
    """A [save_variables] living in an included file must not be duplicated in printer.cfg."""
    root = fixture_root(tmp_path)
    (cfgdir(root) / "macros.cfg").write_text(
        "[save_variables]\nfilename: /home/t13dp/printer_data/config/vendor_vars.cfg\n")
    assert run([], root).returncode == 0
    assert "[save_variables]" not in (cfgdir(root) / "printer.cfg").read_text()
    manifest = (cfgdir(root) / "openace-install.manifest").read_text()
    assert "save_variables" not in manifest


def test_an_existing_openace_section_elsewhere_aborts(tmp_path):
    root = fixture_root(tmp_path)
    (cfgdir(root) / "macros.cfg").write_text("[openace]\nprinter_adapter: zr_ultra\n")
    r = run([], root)
    assert r.returncode != 0 and "[openace] section already exists" in (r.stderr + r.stdout)
    assert not (cfgdir(root) / "openace-install.manifest").exists()


def test_paths_with_spaces_and_quotes_are_handled(tmp_path):
    """No path is interpolated into a command string, so shell metacharacters cannot become syntax."""
    root = fixture_root(tmp_path, name="a root's dir")
    r = run([], root)
    assert r.returncode == 0, r.stderr + r.stdout
    assert (root / "home/t13dp/klipper/klippy/extras/openace.py").is_symlink()
    assert "[include openace.cfg]" in (cfgdir(root) / "printer.cfg").read_text()
    assert run([], root, script="uninstall.sh").returncode == 0


def zr_like_root(tmp_path, name="root"):
    """A fixture shaped like the real ZR-Ultra: [save_variables] already configured, its file already
    holding vendor state (docs/research/target-environments.md, re-probed 2026-09-16)."""
    root = fixture_root(tmp_path, name)
    cfg = cfgdir(root)
    (cfg / "printer.cfg").write_text("[include macros.cfg]\n[virtual_sdcard]\npath: /tmp\n")
    (cfg / "macros.cfg").write_text("[save_variables]\nfilename: %s/saved_variables.cfg\n"
                                    % str(cfg).replace(str(root), ""))
    (cfg / "saved_variables.cfg").write_text("[Variables]\nbox_modify_t0 = 0\ncurrent_extruder = 'extruder'\n")
    return root


def test_the_shared_variables_file_is_copied_before_anything_is_written(tmp_path):
    root = zr_like_root(tmp_path)
    original = (cfgdir(root) / "saved_variables.cfg").read_text()
    r = run([], root)
    assert r.returncode == 0, r.stderr + r.stdout
    copies = sorted(cfgdir(root).glob("openace-save-variables-backup-*"))
    assert len(copies) == 1 and copies[0].read_text() == original
    line = [l for l in (cfgdir(root) / "openace-install.manifest").read_text().splitlines()
            if l.startswith("savevars\t")]
    assert len(line) == 1
    kind, path, sha, extra = line[0].split("\t")
    assert path.endswith("/saved_variables.cfg") and extra == str(copies[0])
    import hashlib
    assert sha == hashlib.sha256(copies[0].read_bytes()).hexdigest()
    assert "[save_variables]" not in (cfgdir(root) / "printer.cfg").read_text()   # the existing one is reused
    assert len(sorted(cfgdir(root).glob("openace-save-variables-backup-*"))) == 1
    assert run([], root).returncode == 0                       # idempotent: still one copy
    assert len(sorted(cfgdir(root).glob("openace-save-variables-backup-*"))) == 1


def test_the_variables_copy_is_taken_before_a_later_step_can_fail(tmp_path):
    root = zr_like_root(tmp_path)
    r = run(["--fail-after", "include"], root)
    assert r.returncode != 0 and "rolling back" in r.stderr
    # The rollback removes this run's copy too; what matters is that the file itself is untouched.
    assert (cfgdir(root) / "saved_variables.cfg").read_text().startswith("[Variables]")
    assert sorted(cfgdir(root).glob("openace-save-variables-backup-*")) == []


def test_uninstall_keeps_the_variables_copy(tmp_path):
    root = zr_like_root(tmp_path)
    assert run([], root).returncode == 0
    r = run([], root, script="uninstall.sh")
    assert r.returncode == 0, r.stderr
    assert len(sorted(cfgdir(root).glob("openace-save-variables-backup-*"))) == 1
    assert "left the pre-install copy" in r.stdout
    assert (cfgdir(root) / "saved_variables.cfg").exists()
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `.venv39/bin/python -m pytest tests/install -v`
Expected: FAIL (install.sh missing)

- [ ] **Step 3: Write the implementation**

`install/profiles/zr_ultra.env`:
```bash
# Wondermaker ZR-Ultra (host TM-T1); values verified 2026-09-16, see docs/research/target-environments.md
VERIFIED=1
KLIPPER_DIR=/home/t13dp/klipper
# The interpreter Klipper actually runs under, stated explicitly rather than derived from a venv layout.
KLIPPER_PYTHON=/home/t13dp/klippy-env/bin/python
CONFIG_DIR=/home/t13dp/printer_data/config
PRINTER_CFG=printer.cfg
KLIPPER_SERVICE=klipper
MOONRAKER_CONF=/home/t13dp/printer_data/config/moonraker.conf
TEMPLATE=config/openace-zr_ultra.cfg
```

`install/profiles/u1.env`:
```bash
# Snapmaker U1 - probed 2026-09-16 through Moonraker only (SSH is off); see docs/research/target-environments.md.
# Moonraker reports klipper_path /home/lava/klipper and python_path /usr/bin/python3: there is NO klippy-env,
# so the interpreter is the system Python (Moonraker reports 3.11.8; Klipper's own version is pending SSH).
# Filesystem writability under /home/lava/klipper is unverified, so installation on a U1 is unverified.
VERIFIED=0
KLIPPER_DIR=/home/lava/klipper
KLIPPER_PYTHON=/usr/bin/python3
CONFIG_DIR=/home/lava/printer_data/config
PRINTER_CFG=printer.cfg
KLIPPER_SERVICE=klipper
MOONRAKER_CONF=
TEMPLATE=config/openace-u1.cfg
```

`config/openace-zr_ultra.cfg`:
```ini
# openACE configuration for the Wondermaker ZR-Ultra (installed by install.sh; edit as needed)
[openace]
printer_adapter: zr_ultra
max_virtual_tools: 32
# Phase 2 is a non-moving installation: openACE does NOT take over T<n> unless you opt in.
# Leave this at false until the phase-3 motion acceptance run, so stock tool changes keep working.
own_tool_commands: false
stock_temp_policy: standard
temp_tolerance: 10
inventory_publication: auto

[openace_head h0]
extruder: extruder
feed: ace
toolhead_sensor: filament_switch_sensor filament0

[openace_head h1]
extruder: extruder1
feed: ace
toolhead_sensor: filament_switch_sensor filament1

[openace_head h2]
extruder: extruder2
feed: ace
toolhead_sensor: filament_switch_sensor filament2

[openace_head h3]
extruder: extruder3
feed: ace
toolhead_sensor: filament_switch_sensor filament3

# Power loss / resume: a Klipper restart drops the per-print job map. If a print resumes without going
# through an openACE start command, openACE marks the job "unestablished" and refuses routed operations
# until you run OPENACE_JOB_MAP MAP="[[sliced,virtual],...]" or OPENACE_JOB_MAP DEFAULT=1. It will not
# guess a mapping. Restoring job context across restarts is a later-phase item.

# Declare each ACE unit with its USB identity, for example:
# [openace_unit ace0]
# generation: ace2
# usb_serial: <serial from /dev/serial/by-id>
```

`config/openace-u1.cfg`: the same shape with `printer_adapter: u1` and sensors `filament_motion_sensor e<h>_filament`, opening with a header that states what the Moonraker probe did and did not establish — that the template is unverified on hardware, that `T0`..`T3` are native commands openACE will not take over automatically, that `M104`/`M109` have no verifiable physical primitive so heater routing stays unavailable, that the sensors report motion rather than presence, and that `power_loss_check: True` means a vendor resume leaves the job unestablished until `OPENACE_JOB_MAP` establishes one:

```ini
# UNVERIFIED on hardware: the U1 was probed through Moonraker only (SSH is off), so every name
# below is taken from the command registry and configfile settings, not from a running install.
#
# Known U1 specifics (docs/research/target-environments.md, 2026-09-16):
#  * T0..T3 are native vendor commands with no macro body, so openACE will NOT take them over
#    automatically. own_tool_commands: true is a deliberate choice, and it preserves T0..T31.
#  * M104/M109 are not macros either, so there is no verified physical heater primitive:
#    openACE leaves heater commands untouched and reports heater_routing: unavailable.
#  * The configured filament sensors are filament_motion_sensor, which report MOTION, never
#    presence. The vendor's filament_detect and filament_entangle_detect objects are unverified.
#  * [virtual_sdcard] sets power_loss_check: True. A vendor power-loss resume does not go
#    through an openACE start command, so the job is marked unestablished and routed
#    operations refuse until OPENACE_JOB_MAP establishes a map.
# openACE configuration for the Snapmaker U1 (installed by install.sh; edit as needed)
[openace]
printer_adapter: u1
max_virtual_tools: 32
# Phase 2 is a non-moving installation: openACE does NOT take over T<n> unless you opt in.
# Leave this at false until the phase-3 motion acceptance run, so stock tool changes keep working.
own_tool_commands: false
stock_temp_policy: standard
temp_tolerance: 10
inventory_publication: auto

[openace_head h0]
extruder: extruder
feed: ace
toolhead_sensor: filament_motion_sensor e0_filament

[openace_head h1]
extruder: extruder1
feed: ace
toolhead_sensor: filament_motion_sensor e1_filament

[openace_head h2]
extruder: extruder2
feed: ace
toolhead_sensor: filament_motion_sensor e2_filament

[openace_head h3]
extruder: extruder3
feed: ace
toolhead_sensor: filament_motion_sensor e3_filament

# Declare each ACE unit with its USB identity, for example:
# [openace_unit ace0]
# generation: ace2
# usb_serial: <serial from /dev/serial/by-id>
```

```python
# install/openace_install_helper.py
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


def append_block(path, tag, content_path):
    with open(content_path, "r") as f:
        body = f.read()
    if not body.endswith("\n"):
        body += "\n"
    block = "\n%s\n%s%s\n" % (START % tag, body, END % tag)
    with open(path, "a") as f:
        f.write(block)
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


def main(argv):
    cmd = argv[1]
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
```

`install/install.sh` (mark executable):
```bash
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
set -euo pipefail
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
fail() { echo "openace-install: $*" >&2; exit 1; }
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
if [ -f "$MANIFEST" ]; then cp "$MANIFEST" "$MANIFEST_BEFORE"; else : > "$MANIFEST_BEFORE"; fi
rollback() {
  echo "openace-install: rolling back this run" >&2
  local kind a b
  while IFS="$TAB" read -r kind a b; do
    case "$kind" in
      drop) drop "$a";;
      restore) cp "$b" "$a"; drop "$b";;
    esac
  done < <(tac "$JOURNAL")
  cp "$MANIFEST_BEFORE" "$MANIFEST"
  drop "$JOURNAL" "$MANIFEST_BEFORE"
  exit 1
}
trap 'rollback' ERR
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
```

`install/uninstall.sh` (mark executable):
```bash
#!/usr/bin/env bash
# Reverse exactly what install.sh recorded, and nothing else.
#
# Each manifest line is "<kind>\t<path>\t<sha256>\t<extra>". A destination is removed only when what is
# there now still matches the fingerprint recorded at install time; anything changed afterwards is
# reported and left alone. openace.cfg and the variables file are user data and always stay.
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
    package|symlink)
      if [ ! -L "$path" ]; then keep "$path (not a symlink any more)"; continue; fi
      if [ "$(python3 "$HELPER" sha256-text "$(readlink "$path")")" != "$sha" ]; then keep "$path (points somewhere else)"; continue; fi
      drop "$path"; log "removed $path";;
    append)
      if python3 "$HELPER" remove-block "$path" "$extra" "$sha"; then log "removed the openACE $extra block from $path"; else keep "the $extra block in $path"; fi;;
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
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `.venv39/bin/python -m pytest tests/install -v`
Expected: 18 passed under Python 3.9 (and under 3.8 and 3.11); 18 skipped under any interpreter the installer would refuse for Klipper, with the skip reason naming that interpreter. The ZR-Ultra fixture builds a real venv; the U1 fixture provides a plain interpreter at `/usr/bin/python3` inside the fixture root, with no venv anywhere.

- [ ] **Step 5: Commit**

```bash
git add config install tests/install
git commit -m "feat(install): preflight, fingerprinted manifest, rollback, and ownership-off templates"
```

---

### Task 12: Phase 2 gate, lint scope, and acceptance checklist

**Files:**
- Modify: `Makefile`, `.gitignore` (add `.venv39/` and `.venv311/`), `docs/superpowers/specs/2026-09-12-openace-design.md` (decision log); Create: `scripts/check_imports.py`, `tests/lint/__init__.py`, `tests/lint/test_check_imports.py`, `docs/testing/phase2-acceptance.md`

**Interfaces:**
- **`scripts/check_imports.py` replaces the grep-based import gate.** `grep -rn "import serial\|klippy" openace` rejects the source this plan specifies: `openace/binding/ownership.py`, `gcode_params.py` and `commands.py` all name `klippy` in comments and docstrings *because that is where the behaviour they mirror lives*, and one of them contains the text `import serial` inside a sentence. The gate must judge imports. `check_imports.py` walks each given directory, parses every `.py` with `ast`, collects the top-level module of each real `Import` / `ImportFrom` (skipping relative imports, which can never reach outside the package), and fails naming file, line and module if any is `serial`, `klippy`, `extras` or `configfile`. `--forbid` overrides the list, so `klipper/extras/` can be checked against `serial` alone.
- `make lint`: `compileall` over `openace tests klipper install scripts` under 3.8; `check_imports.py openace`; `check_imports.py klipper --forbid serial`; a grep asserting the installer never uses `bash -c`; `bash -n` on both install scripts.
- `make test`: runs the suite under Python 3.8 (`.venv38`), **3.9** (`.venv39`, the ZR-Ultra's `klippy-env` version), **3.11** (`.venv311`, matching the interpreter Moonraker reports on the U1) and the default interpreter. **The installer tests only run under interpreters `install.sh` accepts for klippy-env (3.8–3.11)**; under any other default interpreter they skip with a reason naming it, so the three runs are consistent but not identical in count. The gate's installer coverage comes from the 3.8 and 3.9 runs.
- `docs/testing/phase2-acceptance.md`: the roadmap's phase 2 exit checks as a table (exit check | covering test or hardware step | status), including:
  - config errors named (`tests/binding/test_config_model.py`); every editing command validates before committing and a failed write changes nothing (`test_commands.py::test_persist_failure_applies_nothing_and_says_so`, `tests/klipper/test_commands.py::test_a_failed_save_leaves_state_and_revision_untouched`); no `[save_variables]` means read-only, not silent acceptance (`test_missing_save_variables_makes_editing_read_only`);
  - restart restores configuration with unverified loaded state and keeps unit names (`test_state_persists_across_restart_including_unit_names`); corruption is reported without overwriting its evidence (`test_corrupt_document_is_reported_and_left_in_place`);
  - Moonraker outage never blocks configuration (`tests/klipper/test_publisher.py::test_failure_marks_stale_never_raises_and_retries_from_the_reactor`); exact `lane_data` rows (`test_publishes_default_map_rows_and_reports_current`); foreign rows preserved and the decision taken before any write (`tests/binding/test_publisher.py::test_decline_happens_before_any_write_and_stops_the_publisher`, `tests/klipper/test_publisher.py::test_declines_before_writing_when_foreign_rows_and_afc`); a stale result never marks newer inventory current (`test_a_stale_result_does_not_mark_newer_inventory_current`);
  - ownership auto/forced/declined and the conflict scan (`tests/binding/test_ownership.py`, `tests/klipper/test_ownership.py`), including that the default configuration leaves stock tool commands alone (`test_default_config_leaves_stock_tool_commands_alone`);
  - heater routing reaches the physical head exactly once, waits on M109, passes a no-`T` command through, refuses rather than inventing a fallback, and resolves a T-addressed command only **after** the guard has reconciled, so a finished print's override can never pick the head (`tests/klipper/test_temp_wrapper.py`, including `test_m104_uses_the_current_map_not_a_finished_jobs_override` and its M109 twin);
  - vendor start parameters preserved and `OPENACE_MAP` stripped, awkward filenames round-tripped under both upstream parsers, raw `M23` text forwarded (`tests/klipper/test_lifecycle.py`);
  - the roadmap lifecycle regression set: start failure, EOF, cancel, restart, immediate reprint, pause/resume, nested wrappers, files too short for timer-only detection, and a failed new start not erasing an active job (`tests/klipper/test_lifecycle.py`);
  - `MMU_SLICER_TOOL_MAP RESET` never changes routing, missing declarations fail, `AUTOMAP` fails explicitly, and the declared tool count is retained (`test_slicer_tool_map_and_automap`, `tests/binding/test_start_parsers.py`);
  - installer dry run, idempotence, preflight refusals, included-file section search, rollback after a partial failure, fingerprinted uninstall, and paths containing spaces and quotes (`tests/install`);
  - the import gate judges imports rather than text (`tests/lint/test_check_imports.py`);
  - the round-2 regressions, each of which fails against the behaviour it replaced: nested starts and poll ticks during a start transaction (`test_a_nested_start_does_not_inherit_the_previous_terminal_state`, `test_a_poll_tick_during_a_start_transaction_does_not_clear_the_new_job`); an M23 stage revalidated at M24 (`test_m24_uses_the_current_configuration_not_the_one_staged_by_m23`, `test_m24_refuses_to_start_when_the_staged_map_no_longer_resolves`, `test_m23_does_not_forward_a_rejected_map`); publication not silencing the lifecycle poll (`test_stopping_publication_does_not_stop_lifecycle_reconciliation`, `test_shutdown_and_disconnect_disarm_both_timers`); a stopped publisher writing nothing further (`test_a_stop_during_the_namespace_read_writes_nothing`, `test_a_stop_between_writes_stops_the_rest`); a pre-registered Happy Hare command declined rather than overwritten (`test_a_preregistered_happy_hare_command_is_declined_not_overwritten`); an unverified rename chain refused (`test_a_rename_target_that_is_not_the_upstream_handler_is_refused`);
  - the shared variables file copied before the first write and kept by uninstall (`tests/install/test_install.py::test_the_shared_variables_file_is_copied_before_anything_is_written`, `test_uninstall_keeps_the_variables_copy`), and `OPENACE_RESET_STATE FORCE=1` rewriting only the openACE key (`test_reset_state_rewrites_only_the_openace_key`);
  - the U1's own shape: auto never takes over its native tool commands, a forced takeover preserves all 32, an unrecognised alias macro refuses, heater routing is unavailable with the provenance reason, and the adapter reports itself unverified (`tests/klipper/test_u1_profile.py`);
  - a print openACE did not start fails closed and `OPENACE_JOB_MAP` is the only way out, with the guards catching a resume synchronously rather than at the next poll (`tests/klipper/test_lifecycle.py`, `tests/klipper/test_temp_wrapper.py::test_a_T_addressed_heater_command_is_refused_while_the_job_is_unestablished`, `::test_a_routed_heater_command_is_refused_in_the_polling_window`);
  - every private `_OPENACE_VENDOR_T<n>` destination is preflighted and is a conflict whatever holds it, and a U1 alias macro is recognised only on a whole-body match (`tests/binding/test_ownership.py`);
  - `OPENACE_JOB_MAP` is confined to an unestablished job and to the literal `DEFAULT=1` (`tests/klipper/test_lifecycle.py`);
  - a refused start stays refused instead of falling back to the default map (`test_a_refused_m24_does_not_become_an_ordinary_start_on_the_next_try`, plus the three tests covering how a blocked stage is cleared);
  - `OPENACE_RESET_STATE` really resets, persists before swapping, and is refused under a running job (`test_reset_state_really_resets_the_configuration`, `test_a_failed_reset_leaves_the_live_configuration_untouched`, `test_reset_state_is_refused_while_a_job_is_active`, `test_reset_state_is_refused_while_a_job_is_unestablished`, `test_reset_state_is_refused_while_an_operation_is_in_flight`);
  - the package symlink is importable by the interpreter Klipper will use, and the U1 profile installs with no venv present (`tests/install/test_install.py::test_the_package_is_importable_by_the_klipper_interpreter`, `test_the_u1_profile_installs_without_a_venv`);
  - Python 3.8, 3.9, 3.11 and default suites (`make test`);
  - **verified, with a residual unknown:** the ZR-Ultra runs the pre-v0.13 `_get_extended_params` form (`extended_r` + `shlex.split`), re-probed 2026-09-16, and its vendor M104/M109 preserve `M99104`/`M99109`. Its Klipper is not a git checkout and has no `.version`, so the exact upstream revision stays unknown; openACE is written to be correct under both forms, and the step below re-checks after any firmware update. The U1 is still unprobed, so both facts are open there.
  - **ZR-Ultra non-moving acceptance (hardware, pending).** This checklist must not move the printer, so it **never executes `T<n>`**: with the shipped templates `own_tool_commands` is false, `T0` still has its vendor behaviour, and running it would change tools. Preservation is asserted by inspection instead. The exact SSH steps:
    1. `grep -n "extended_r\|shlex.shlex" ~/klipper/klippy/gcode.py` to re-confirm the parser form, and `grep -n rename_existing ~/printer_data/config/macros.cfg` to re-confirm `M99104`/`M99109`. Both were true on 2026-09-16; re-check after any firmware update.
    2. `install.sh --printer zr_ultra --dry-run`, then the real run, then `sudo systemctl restart klipper`.
    3. `curl "http://127.0.0.1:7125/printer/objects/query?openace"` and `OPENACE_STATUS` in the console: `persistence` is `ok`, `capabilities.owns_tool_commands` is false, `vendor_handlers` is empty, `declined_commands` is empty, and `heater_routing` is `unavailable` with the vendor-semantics reason.
    4. Confirm the stock tool commands are **registered and untouched** without running one: `HELP` (or `gcode.get_status()["commands"]` through the Moonraker query) still lists `T0..T3`, and `printer.openace.vendor_handlers` is empty, so nothing was moved to `_OPENACE_VENDOR_T<h>`.
    5. `OPENACE_SELECT TOOL=0` refuses with the phase-3 message (a native command, no vendor motion path).
    6. Stock Orca "sync filaments" shows the published lanes.
    7. A mapped `SDCARD_PRINT_FILE` with a space in the filename starts, `printer.openace.job` shows the override, and cancelling it clears the job.
    8. Exercise the unestablished path **without interrupting power and without motion**: get the printer into `print_stats` `printing` by a route openACE does not wrap — a vendor command that starts a job but moves nothing, or the harness fixture — then check that `printer.openace.job.state` is `unestablished`, that `OPENACE_SELECT TOOL=0` refuses naming `OPENACE_JOB_MAP`, and that `OPENACE_JOB_MAP DEFAULT=1` establishes a map. **Do not pull the power on a live printer for this check.** Real power-loss behaviour is a hardware-integration item for a later phase, where motion is already accepted; phase 2 is a non-moving milestone and a power cut during a print is neither non-moving nor reversible.
    9. `uninstall.sh` restores the config, removes the package symlink, leaves the variables-file copy in place, and Klipper restarts clean.
    Executing `T<n>` and checking the phase-3 refusal belongs to the phase-3 motion-acceptance run, where ownership is enabled deliberately. **U1 (hardware, pending).** The unit at <u1-host> answered a read-only Moonraker probe on 2026-09-16 but SSH is off, so nothing about installing on it is verified: filesystem writability under `/home/lava/klipper`, Klipper's own interpreter version, the provenance of the native `T0`..`T3` handlers and of `M104`/`M109`, and `filament_motion_sensor` behaviour all stay open. Enabling SSH is a display-side action (Settings > About > tap the firmware version ten times > Root Access, then `touch /oem/.debug` and reboot). Until then the U1 profile ships `VERIFIED=0`, the installer warns at every run, and no U1 acceptance row may be marked passed.
  - **Pending on-device, not claimed by the harness:** the heater contract model proves openACE forwards `wait`, reaches readiness, waits while cooling, never waits on `S0` and abandons a wait on shutdown *against a model of upstream's settle rule*. It does not prove the ZR-Ultra's real heaters behave that way, nor that `M99104`/`M99109` remain the upstream handlers after a firmware update. Both are on-device checks for phase 3, listed as pending.

- [ ] **Step 1: Record the persistence limitation in the spec decision log**

Add one entry to the spec's decision log, agreed with the partner before it is written (the spec is frozen;
changes go through explicit agreement): *Klipper's `save_variables` rewrites its file in place rather than
replacing it atomically, so a power loss during a write can truncate `openace-variables.cfg`. openACE
accepts this: it commits only after a successful write, and a document that comes back unreadable is
reported as `status.persistence = "corrupt"` and left on disk rather than overwritten.*

- [ ] **Step 2: Write the import gate and its tests**

```python
# scripts/check_imports.py
#!/usr/bin/env python3
"""Fail if anything under a package imports a module it is not allowed to.

`grep` cannot do this job: the phase-2 plan, the docstrings and the comments all talk about `klippy`,
`configfile` and `import serial` on purpose, and a text match on those words rejects correct source.
This walks the tree with `ast` and looks at real `Import` / `ImportFrom` statements only.

Usage: check_imports.py <package-dir> [<package-dir> ...] [--forbid name,name,...]
Default forbidden roots: serial, klippy, extras, configfile.
"""
import argparse
import ast
import os
import sys

DEFAULT_FORBIDDEN = ("serial", "klippy", "extras", "configfile")


def imported_roots(tree):
    """Every top-level module name a file imports, as (root, full_name, lineno)."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield alias.name.split(".")[0], alias.name, node.lineno
        elif isinstance(node, ast.ImportFrom):
            if node.level:                      # relative import: never an outside package
                continue
            if node.module:
                yield node.module.split(".")[0], node.module, node.lineno


def check_file(path, forbidden):
    with open(path, "rb") as f:
        source = f.read()
    try:
        tree = ast.parse(source, filename=path)
    except SyntaxError as e:
        return ["%s:%s: syntax error: %s" % (path, e.lineno, e.msg)]
    return ["%s:%d: imports %r, which %s must not import"
            % (path, lineno, full, os.path.dirname(path) or path)
            for root, full, lineno in imported_roots(tree) if root in forbidden]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("paths", nargs="+")
    parser.add_argument("--forbid", default=",".join(DEFAULT_FORBIDDEN))
    args = parser.parse_args(argv)
    forbidden = {name.strip() for name in args.forbid.split(",") if name.strip()}
    problems = []
    for path in args.paths:
        if os.path.isfile(path):
            problems += check_file(path, forbidden)
            continue
        for dirpath, dirnames, filenames in os.walk(path):
            dirnames[:] = sorted(d for d in dirnames if d != "__pycache__")
            for name in sorted(filenames):
                if name.endswith(".py"):
                    problems += check_file(os.path.join(dirpath, name), forbidden)
    for problem in problems:
        print(problem, file=sys.stderr)
    if problems:
        print("check_imports: %d forbidden import(s)" % len(problems), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
```

```python
# tests/lint/test_check_imports.py
"""The import gate must judge imports, not prose: the real `openace/` tree mentions the forbidden names
in docstrings and comments on purpose, and a grep-based gate rejected it."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
from check_imports import main  # noqa: E402


def test_the_real_openace_package_passes():
    assert main([str(ROOT / "openace")]) == 0


def test_prose_mentioning_the_forbidden_names_is_not_a_failure(tmp_path):
    f = tmp_path / "m.py"
    f.write_text('"""Klipper imports (`klippy` objects) are not allowed here; no `import serial` either."""\n'
                 "# configfile settings are read by the extra, not by this module\n"
                 "SERIAL_NOTE = 'import serial'\n")
    assert main([str(tmp_path)]) == 0


def test_a_real_forbidden_import_fails(tmp_path, capsys):
    f = tmp_path / "m.py"
    f.write_text("import serial\n")
    assert main([str(tmp_path)]) == 1
    assert "imports 'serial'" in capsys.readouterr().err


def test_submodules_and_from_imports_are_caught(tmp_path, capsys):
    (tmp_path / "a.py").write_text("import serial.tools.list_ports\n")
    (tmp_path / "b.py").write_text("from klippy import gcode\n")
    (tmp_path / "c.py").write_text("from extras.openace import thing\n")
    assert main([str(tmp_path)]) == 1
    err = capsys.readouterr().err
    assert "serial.tools.list_ports" in err and "klippy" in err and "extras.openace" in err
    assert "3 forbidden import(s)" in err


def test_relative_imports_are_never_forbidden(tmp_path):
    (tmp_path / "d.py").write_text("from ..model.topology import Topology\nfrom . import serial\n")
    assert main([str(tmp_path)]) == 0


def test_the_forbidden_list_is_configurable(tmp_path):
    (tmp_path / "e.py").write_text("import json\n")
    assert main([str(tmp_path)]) == 0
    assert main([str(tmp_path), "--forbid", "json"]) == 1
```

Run: `.venv/bin/python -m pytest tests/lint -v`
Expected: 6 passed. Also confirm the old gate really was broken: `grep -rn "import serial\|klippy" openace` matches three files (`ownership.py`, `gcode_params.py`, `commands.py`), while `python scripts/check_imports.py openace` exits 0.

- [ ] **Step 3: Update the Makefile and write the checklist**

```makefile
# Makefile
.PHONY: test lint py38 py39 py311
UV := $(shell command -v uv 2>/dev/null || echo $(HOME)/.local/bin/uv)
PY38 := $(shell command -v python3.8 2>/dev/null || $(UV) python find 3.8 2>/dev/null)
PY39 := $(shell command -v python3.9 2>/dev/null || $(UV) python find 3.9 2>/dev/null)
PY311 := $(shell command -v python3.11 2>/dev/null || $(UV) python find 3.11 2>/dev/null)
PY38_TEST := $(shell [ -x .venv38/bin/python ] && echo .venv38/bin/python || echo $(PY38))
PY39_TEST := $(shell [ -x .venv39/bin/python ] && echo .venv39/bin/python || echo $(PY39))
PY311_TEST := $(shell [ -x .venv311/bin/python ] && echo .venv311/bin/python || echo $(PY311))
PY_DEFAULT := $(shell [ -x .venv/bin/python ] && echo .venv/bin/python || echo python3)
py38:
	@[ -n "$(PY38)" ] || { echo "python3.8 not found; run: uv python install 3.8 && uv venv --python 3.8 .venv38 && uv pip install --python .venv38/bin/python -e '.[test]'"; exit 1; }
py39:
	@[ -n "$(PY39)" ] || { echo "python3.9 not found; run: uv python install 3.9 && uv venv --python 3.9 .venv39 && uv pip install --python .venv39/bin/python -e '.[test]'"; exit 1; }
py311:
	@[ -n "$(PY311)" ] || { echo "python3.11 not found; run: uv python install 3.11 && uv venv --python 3.11 .venv311 && uv pip install --python .venv311/bin/python -e '.[test]'"; exit 1; }
# 3.8 is the syntax floor, 3.9 is the ZR-Ultra's klippy-env, 3.11 is what Moonraker reports on the U1.
test: py38 py39 py311
	$(PY38_TEST) -m pytest -q
	$(PY39_TEST) -m pytest -q
	$(PY311_TEST) -m pytest -q
	$(PY_DEFAULT) -m pytest -q
lint: py38
	$(PY38) -m compileall -q openace tests klipper install scripts
	$(PY38) scripts/check_imports.py openace
	$(PY38) scripts/check_imports.py klipper --forbid serial
	@if grep -rn "bash -c" install; then echo "install scripts must pass paths as arguments, not interpolate them into a shell string"; exit 1; fi
	bash -n install/install.sh && bash -n install/uninstall.sh
```



- [ ] **Step 4: Run the gate**

Run: `uv python install 3.9 && uv venv --python 3.9 .venv39 && uv pip install --python .venv39/bin/python -e ".[test]" && uv python install 3.11 && uv venv --python 3.11 .venv311 && uv pip install --python .venv311/bin/python -e ".[test]" && make lint && make test`
Expected: lint clean. 216 passed under 3.8, 3.9 and 3.11 (79 binding + 6 lint + 113 Klipper + 18 install); 198 passed and 18 skipped under the default interpreter, the skips being `tests/install` with a reason naming that interpreter.

- [ ] **Step 5: Commit**

```bash
git add Makefile scripts tests/lint docs/testing/phase2-acceptance.md docs/superpowers/specs/2026-09-12-openace-design.md .gitignore
git commit -m "chore: phase 2 gate (3.8/3.9/default), lint scope, and acceptance checklist"
```
