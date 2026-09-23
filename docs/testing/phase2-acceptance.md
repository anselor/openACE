# Phase 2 acceptance

Phase 2 is complete when, on a clean checkout, `make lint` and `make test` pass under Python 3.8, 3.9
and 3.11 (`.venv38`, `.venv39`, `.venv311`) plus the default interpreter, and every roadmap phase-2 exit
check below has a covering automated test or a completed hardware step.

The installer tests only run under interpreters `install.sh` accepts for klippy-env (3.8–3.11); under
any other default interpreter they skip with a reason naming it, so the 3.8/3.9/3.11 runs and the
default run are consistent but not necessarily identical in count. The gate's installer coverage comes
from the 3.8 and 3.9 runs.

| Exit check | Covering test or hardware step | Status |
|---|---|---|
| Config errors are named | `tests/binding/test_config_model.py` | automated |
| Every editing command validates before committing; a failed write changes nothing | `tests/binding/test_commands.py::test_persist_failure_applies_nothing_and_says_so`, `tests/klipper/test_commands.py::test_a_failed_save_leaves_state_and_revision_untouched` | automated |
| No `[save_variables]` means read-only, not silent acceptance | `tests/klipper/test_openace_load.py::test_missing_save_variables_makes_editing_read_only` | automated |
| Restart restores configuration with unverified loaded state and keeps unit names | `tests/klipper/test_openace_load.py::test_state_persists_across_restart_including_unit_names` | automated |
| Corruption is reported without overwriting its evidence | `tests/klipper/test_openace_load.py::test_corrupt_document_is_reported_and_left_in_place` | automated |
| A persisted assignment above the configured `max_virtual_tools` is reported (`persistence = "incompatible"`) without a crash or a partial restore, and without overwriting its evidence | `tests/binding/test_state_store.py::test_a_persisted_assignment_above_max_virtual_tools_is_not_partially_restored`, `tests/klipper/test_openace_load.py::test_a_persisted_assignment_above_max_virtual_tools_is_incompatible_not_a_crash` | automated |
| Moonraker outage never blocks configuration | `tests/klipper/test_publisher.py::test_failure_marks_stale_never_raises_and_retries_from_the_reactor` | automated |
| Exact `lane_data` rows | `tests/klipper/test_publisher.py::test_publishes_default_map_rows_and_reports_current` | automated |
| Foreign rows preserved; the decision is taken before any write | `tests/binding/test_publisher.py::test_decline_happens_before_any_write_and_stops_the_publisher`, `tests/klipper/test_publisher.py::test_declines_before_writing_when_foreign_rows_and_afc` | automated |
| A stale result never marks newer inventory current | `tests/klipper/test_publisher.py::test_a_stale_result_does_not_mark_newer_inventory_current` | automated |
| Ownership auto/forced/declined and the conflict scan | `tests/binding/test_ownership.py`, `tests/klipper/test_ownership.py` | automated |
| The default configuration leaves stock tool commands alone | `tests/klipper/test_ownership.py::test_default_config_leaves_stock_tool_commands_alone` | automated |
| Heater routing reaches the physical head exactly once, waits on M109, passes a no-`T` command through, refuses rather than inventing a fallback, and resolves a T-addressed command only after the guard has reconciled | `tests/klipper/test_temp_wrapper.py`, including `test_m104_uses_the_current_map_not_a_finished_jobs_override` and its M109 twin | automated |
| Vendor start parameters preserved and `OPENACE_MAP` stripped; awkward filenames round-tripped under both upstream parsers; raw `M23` text forwarded | `tests/klipper/test_lifecycle.py` | automated |
| Roadmap lifecycle regression set: start failure, EOF, cancel, restart, immediate reprint, pause/resume, nested wrappers, files too short for timer-only detection, a failed new start not erasing an active job | `tests/klipper/test_lifecycle.py` | automated |
| `MMU_SLICER_TOOL_MAP RESET` never changes routing; missing declarations fail; `AUTOMAP` fails explicitly; the declared tool count is retained | `tests/klipper/test_lifecycle.py::test_slicer_tool_map_and_automap`, `tests/binding/test_start_parsers.py` | automated |
| Installer dry run, idempotence, preflight refusals, included-file section search, rollback after a partial failure, fingerprinted uninstall, and paths containing spaces and quotes | `tests/install/` | automated |
| The import gate judges imports rather than text | `tests/lint/test_check_imports.py` | automated |
| Round-2 regression: nested starts and poll ticks during a start transaction don't inherit stale state | `tests/klipper/test_lifecycle.py::test_a_nested_start_does_not_inherit_the_previous_terminal_state`, `::test_a_poll_tick_during_a_start_transaction_does_not_clear_the_new_job` | automated |
| Round-2 regression: an M23 stage is revalidated at M24 | `tests/klipper/test_lifecycle.py::test_m24_uses_the_current_configuration_not_the_one_staged_by_m23`, `::test_m24_refuses_to_start_when_the_staged_map_no_longer_resolves`, `::test_m23_does_not_forward_a_rejected_map` | automated |
| Round-2 regression: publication does not silence the lifecycle poll | `tests/klipper/test_lifecycle.py::test_stopping_publication_does_not_stop_lifecycle_reconciliation`, `::test_shutdown_and_disconnect_disarm_both_timers` | automated |
| Round-2 regression: a stopped publisher writes nothing further | `tests/binding/test_publisher.py::test_a_stop_during_the_namespace_read_writes_nothing`, `::test_a_stop_between_writes_stops_the_rest` | automated |
| Round-2 regression: a pre-registered Happy Hare command is declined, not overwritten | `tests/klipper/test_lifecycle.py::test_a_preregistered_happy_hare_command_is_declined_not_overwritten` | automated |
| Round-2 regression: an unverified rename chain is refused | `tests/klipper/test_temp_wrapper.py::test_a_rename_target_that_is_not_the_upstream_handler_is_refused` | automated |
| The shared variables file is copied before the first write and kept by uninstall | `tests/install/test_install.py::test_the_shared_variables_file_is_copied_before_anything_is_written`, `::test_uninstall_keeps_the_variables_copy` | automated |
| `OPENACE_RESET_STATE FORCE=1` rewrites only the openACE key | `tests/klipper/test_openace_load.py::test_reset_state_rewrites_only_the_openace_key` | automated |
| The U1's own shape: auto never takes over its native tool commands, a forced takeover preserves all 32, an unrecognised alias macro refuses, heater routing is unavailable with the provenance reason, and the adapter reports itself unverified | `tests/klipper/test_u1_profile.py` | automated |
| A print openACE did not start fails closed and `OPENACE_JOB_MAP` is the only way out, with the guards catching a resume synchronously rather than at the next poll | `tests/klipper/test_lifecycle.py`, `tests/klipper/test_temp_wrapper.py::test_a_T_addressed_heater_command_is_refused_while_the_job_is_unestablished`, `::test_a_routed_heater_command_is_refused_in_the_polling_window` | automated |
| Every private `_OPENACE_VENDOR_T<n>` destination is preflighted and is a conflict whatever holds it; a U1 alias macro is recognised only on a whole-body match | `tests/binding/test_ownership.py` | automated |
| `OPENACE_JOB_MAP` is confined to an unestablished job and to the literal `DEFAULT=1` | `tests/klipper/test_lifecycle.py` | automated |
| A refused start stays refused instead of falling back to the default map | `tests/klipper/test_lifecycle.py::test_a_refused_m24_does_not_become_an_ordinary_start_on_the_next_try`, plus the three tests covering how a blocked stage is cleared | automated |
| `OPENACE_RESET_STATE` really resets, persists before swapping, and is refused under a running job | `tests/klipper/test_openace_load.py::test_reset_state_really_resets_the_configuration`, `::test_a_failed_reset_leaves_the_live_configuration_untouched`, `::test_reset_state_is_refused_while_a_job_is_active`, `::test_reset_state_is_refused_while_a_job_is_unestablished`, `::test_reset_state_is_refused_while_an_operation_is_in_flight` | automated |
| The package symlink is importable by the interpreter Klipper will use; the U1 profile installs with no venv present | `tests/install/test_install.py::test_the_package_is_importable_by_the_klipper_interpreter`, `::test_the_u1_profile_installs_without_a_venv` | automated |
| Python 3.8, 3.9, 3.11 and default suites | `make test` | automated |
| ZR-Ultra parser form and `rename_existing` targets (verified, residual unknown): the pre-v0.13 `_get_extended_params` form (`extended_r` + `shlex.split`) and vendor M104/M109 preserving `M99104`/`M99109`, re-probed 2026-09-16; the exact upstream revision stays unknown since the ZR-Ultra's Klipper is not a git checkout | re-probe SSH step below, repeated after any firmware update | verified 2026-09-16; re-check pending |
| ZR-Ultra non-moving acceptance (never executes `T<n>`) | SSH checklist below | hardware, pending |
| U1 acceptance | hardware, pending — SSH is off; no U1 row may be marked passed until it is available | hardware, pending |
| On-device heater-contract confirmation (real ZR-Ultra heaters match the upstream settle-rule model; `M99104`/`M99109` remain the upstream handlers after a firmware update) | phase 3 on-device check | pending |

## ZR-Ultra non-moving acceptance (hardware, pending)

This checklist must not move the printer, so it **never executes `T<n>`**: with the shipped templates
`own_tool_commands` is false, `T0` still has its vendor behaviour, and running it would change tools.
Preservation is asserted by inspection instead. U1 rows may not be marked passed until SSH is available
on that unit.

1. `grep -n "extended_r\|shlex.shlex" ~/klipper/klippy/gcode.py` to re-confirm the parser form, and
   `grep -n rename_existing ~/printer_data/config/macros.cfg` to re-confirm `M99104`/`M99109`. Both were
   true on 2026-09-16; re-check after any firmware update.
2. `install.sh --printer zr_ultra --dry-run`, then the real run, then `sudo systemctl restart klipper`.
3. `curl "http://127.0.0.1:7125/printer/objects/query?openace"` and `OPENACE_STATUS` in the console:
   `persistence` is `ok`, `capabilities.owns_tool_commands` is false, `vendor_handlers` is empty,
   `declined_commands` is empty, and `heater_routing` is `unavailable` with the vendor-semantics reason.
4. Confirm the stock tool commands are **registered and untouched** without running one: `HELP` (or
   `gcode.get_status()["commands"]` through the Moonraker query) still lists `T0..T3`, and
   `printer.openace.vendor_handlers` is empty, so nothing was moved to `_OPENACE_VENDOR_T<h>`.
5. `OPENACE_SELECT TOOL=0` refuses with the phase-3 message (a native command, no vendor motion path).
6. Stock Orca "sync filaments" shows the published lanes.
7. A mapped `SDCARD_PRINT_FILE` with a space in the filename starts, `printer.openace.job` shows the
   override, and cancelling it clears the job.
8. Exercise the unestablished path **without interrupting power and without motion**: get the printer
   into `print_stats` `printing` by a route openACE does not wrap — a vendor command that starts a job
   but moves nothing, or the harness fixture — then check that `printer.openace.job.state` is
   `unestablished`, that `OPENACE_SELECT TOOL=0` refuses naming `OPENACE_JOB_MAP`, and that
   `OPENACE_JOB_MAP DEFAULT=1` establishes a map. **Do not pull the power on a live printer for this
   check.** Real power-loss behaviour is a hardware-integration item for a later phase, where motion is
   already accepted; phase 2 is a non-moving milestone and a power cut during a print is neither
   non-moving nor reversible.
9. `uninstall.sh` restores the config, removes the package symlink, leaves the variables-file copy in
   place, and Klipper restarts clean.

Executing `T<n>` and checking the phase-3 refusal belongs to the phase-3 motion-acceptance run, where
ownership is enabled deliberately.

### ZR-Ultra results (2026-09-17, openACE main 5fd757c, Klipper unchanged, Python 3.9.2)

| Step | Result | Evidence |
|---|---|---|
| 1 parser form, rename targets | passed | `extended_r` at gcode.py:260; `M99109`/`M99104` at macros.cfg:665/694 |
| 2 dry run, install, restart | passed, with one installer defect found and fixed | the first install appended the include block **below** Klipper's `#*# SAVE_CONFIG` header, which would have discarded the saved bed mesh/PID on load; fixed by hand on the printer before the restart and in the installer at 5fd757c (blocks are inserted above the header; regression test). Restart via the `RESTART` command (no passwordless sudo on this host). klippy.log: no `modifications after header`, no traceback. |
| 3 status | passed | `persistence: ok`, `owns_tool_commands: false`, `vendor_handlers: {}`, `declined_commands: {}`, `heater_routing: unavailable` with the vendor-semantics reason |
| 4 stock T0..T3 untouched | passed | `gcode.commands` lists `T0`..`T3` as the vendor macros; no `_OPENACE_VENDOR_T<h>` registered |
| 5 `OPENACE_SELECT TOOL=0` refuses | passed (different guard) | refused with `T0 is unassigned; run OPENACE_MAP_TOOL` — the map guard fires before the driver guard because nothing is mappable yet |
| 6 Orca sync | pending (user's Orca) | note: with zero mapped lanes the `lane_data` namespace does not exist yet; status reports publication `current` |
| 7 mapped start with a space in the filename | pending until an ACE unit is attached | every head is `feed: ace` and no unit is wired, so `OPENACE_MAP_TOOL TOOL=0 HEAD=h0` refuses (`h0(direct) is not wired`) and the mapped start refuses (`virtual tool 0 is unassigned`); nothing started; `CANCEL_PRINT` cleared cleanly |
| 8 unestablished path | not exercisable on this printer without an unwrapped no-motion start route | covered by the harness; revisit in the phase-3 run |
| 9 uninstall / reinstall | passed | uninstall restored printer.cfg to its pre-install sha (e11ba946…), removed the package link and eight extras links, kept `openace.cfg`, the variables-file copy and the printer.cfg backup; reinstall placed the include above the header; Klipper ready afterwards |

## U1 (hardware, pending)

The unit at <u1-host> answered a read-only Moonraker probe on 2026-09-16 but SSH is off, so nothing
about installing on it is verified: filesystem writability under `/home/lava/klipper`, Klipper's own
interpreter version, the provenance of the native `T0`..`T3` handlers and of `M104`/`M109`, and
`filament_motion_sensor` behaviour all stay open. Enabling SSH is a display-side action (Settings > About
> tap the firmware version ten times > Root Access, then `touch /oem/.debug` and reboot). Until then the
U1 profile ships `VERIFIED=0`, the installer warns at every run, and no U1 acceptance row may be marked
passed.

## Pending on-device, not claimed by the harness

The heater contract model proves openACE forwards `wait`, reaches readiness, waits while cooling, never
waits on `S0` and abandons a wait on shutdown *against a model of upstream's settle rule*. It does not
prove the ZR-Ultra's real heaters behave that way, nor that `M99104`/`M99109` remain the upstream
handlers after a firmware update. Both are on-device checks for phase 3, listed as pending.

## Persistence limitation (accepted, see spec decision log 2026-09-16)

Klipper's `save_variables` rewrites its file in place rather than replacing it atomically, so a power
loss during a write can truncate `openace-variables.cfg`. openACE accepts this: it commits only after a
successful write, and a document that comes back unreadable is reported as `status.persistence =
"corrupt"` and left on disk rather than overwritten. A document that parses but assigns a tool above the
currently configured `max_virtual_tools` (e.g. after lowering the setting) is reported the same way, as
`status.persistence = "incompatible"`: configured defaults are loaded, the stored document is left
untouched, and editing stays refused until `max_virtual_tools` is raised to cover it again or
`OPENACE_RESET_STATE FORCE=1` discards the stored assignments.
