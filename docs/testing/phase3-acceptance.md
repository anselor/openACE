# Phase 3 acceptance

Phase 3 is complete when, on a clean checkout, `make lint` and `make test` pass under Python 3.8, 3.9
and 3.11 (`.venv38`, `.venv39`, `.venv311`) plus the default interpreter, and the matrix below has a
`covered` simulation row for every capability this phase implements. **No hardware row may be marked
passed by this document; every hardware row is filled in only after the on-device sequence below has
actually run on the named unit**, and a `covered` simulation row never substitutes for it (GC7).

## Prerequisites: phase 2's pending on-device checks, carried forward

Phase 3's motion rows may not begin on a unit until phase 2's own pending on-device checks (`docs/testing/
phase2-acceptance.md`) are green on that same unit, because they establish the non-moving baseline phase
3 adds motion on top of:

1. The ZR-Ultra non-moving installation checklist (install, restart, `OPENACE_STATUS`, stock tool commands
   still registered, `OPENACE_SELECT` refusing on the native path, stock Orca "sync filaments", a mapped
   print, the unestablished-job path, and `uninstall.sh` restoring the config) -- phase 2's ZR-Ultra
   non-moving acceptance checklist, none of it executes `T<n>`.
2. Stock Orca sync and command-preservation and rollback checks from the same checklist.
3. The two re-probes phase 2 left open: the pre-v0.13 `_get_extended_params` form (`extended_r` +
   `shlex.split`) and the `M99104`/`M99109` `rename_existing` targets, re-confirmed after any firmware
   update.

Phase 4 owns the U1 adapter's own on-device work; SSH is off on that unit (phase 2 open item), so no U1
row in this document -- simulation or hardware -- may be marked passed until it is available.

## The on-device sequence

**Deploying code to the printer:** Klipper's `RESTART` and `FIRMWARE_RESTART` re-create the printer inside the SAME Python process and never reload imported modules, so a code update only takes effect after a PROCESS restart (`systemctl restart klipper`, or Moonraker's `POST /machine/services/restart?service=klipper`). Verify with the `process_id` from `/printer/info` before attributing any result to a revision. Found on 2026-09-17 when the D1/D2 fix appeared not to work: the printer was still running the first-imported code.

Each numbered step runs in order on one unit, and **every step that can move filament is preceded by an
operator confirmation of physical routing and the filament path, recorded in the row it clears.** No
step after the first two moves filament until its confirmation is on record.

1. **Status and identification** (no motion). `OPENACE_STATUS` / the Moonraker `openace` object report
   identification, persistence, and capabilities correctly, and nothing moves.
2. **Re-plug identity stability.** Unplug and replug the unit's USB connection, then run
   `OPENACE_RECOVER` (or `OPENACE_RECOVER UNIT=<id>`): it reopens the unit and re-identifies it without a
   Klipper restart. The recorded identity is compared, not re-adopted, and status says whether it is the
   same unit. While the unit is down status reports `status: "disconnected"`, never `ready`. The link
   coming back restores nothing about loaded state: every head this unit feeds stays unknown until the
   rest of recovery proves it.
3. *Operator confirmation: routing and filament path checked for the destination head.* **First load on
   one head (h0), load only.** This step was rewritten on 2026-09-18 after the D3-D6 findings (see the
   `mount evidence`, `capture qualification`, `first load to nozzle` and `unload prep` rows). It has four
   parts, in order, and each part fills its own row:
   1. **Measure `capture_mm`** (no openACE motion, printer idle and cold). Push a straight length of
      filament by hand into h0's inlet until Klipper reports `filament0` present (the observer watches
      the sensor and calls it). Mark the filament at the inlet, keep pushing until the gear nip stops it,
      mark again. Pull it out: distance between the marks + 10 mm margin = `capture_mm` for h0, entered
      as a whole number of millimetres in `[openace_head h0]`.
   2. **Declare the wiring, the default map and the filament identity.** Record which ACE slot feeds h0
      (tube slot n -> head hn as connected), that the default map routes the tool to that slot, and the
      filament identity for the slot (`OPENACE_SET_FILAMENT`: material and temperature). Preflight
      refuses a load with no temperature or a target below `min_extrude_temp`, so this is not optional.
   3. **Supervised capture qualification** (historical: `OPENACE_QUALIFY` was removed from the product in
      AUD-04, 2026-11-30; these steps record how the row was qualified then) (the `capture qualification` row), run with
      `OPENACE_QUALIFY`, the staged command of
      `docs/superpowers/plans/2026-09-18-openace-capture-qualification.md`. Every stage reports what it
      COMMANDED, never what happened physically: the ACE 2's spring buffer (about 14 mm) is invisible to
      openACE, so a bounded feed reports done whether the length was fed or the feeder rested on the
      buffer. A person supervises every step.
      1. Add `toolhead_sensor:h0`, `change_tool` and `park` to `verified_actions` and set
         `motion_enabled: true` (each its own row). Restart Klipper's config; run `OPENACE_RECOVER` so h0
         is verified empty. Nothing else is required: not `purge`, `wipe`, `purge_units` or the capture
         token (no token is granted to get through preflight).
      2. `OPENACE_QUALIFY UNIT=ace0 SLOT=0 STAGE=begin`. Note the trial id it reports; every later stage
         names it as `TRIAL=<n>`. Watch the head select, move to the purge position, heat (the command
         never waits for the heater; `pair` only checks it), and the ACE feed until the inlet LED lights.
      3. `OPENACE_QUALIFY TRIAL=<n> STAGE=advance MM=5`, repeated, watching the ACE buffer and the inlet.
         Five commanded advances equal the measured 25 mm but do NOT establish that the tip is at the nip:
         the ACE may have rested on its buffer during any of them. The operator establishes the staging
         condition themselves (the buffer compressing on an advance and staying compressed is the usual
         sign) and records it as an observation before authorising `pair`; the total is bounded by
         `capture_mm` regardless.
      4. `OPENACE_QUALIFY TRIAL=<n> STAGE=pair MM=5` once: the ACE feeds 5 mm, then the extruder alone
         pushes 5 mm (`_OPENACE_ZRU_EXTRUDE MM=5`), the capture pair exactly as a load performs it. Watch
         whether the buffer relaxes and the filament moves at the inlet. Both are observations, neither is
         guaranteed. Record them.
      5. `OPENACE_QUALIFY TRIAL=<n> STAGE=stop`. Assess. `STAGE=cleanup CONFIRM=1` authorises the retract
         attempt (extruder `extruder_mm + 5` through `_OPENACE_ZRU_RETRACT`, then the ACE unload retract);
         read its report (commanded retracts, fresh inlet reading, "downstream not established"). Check the
         inlet LED and the ACE slot yourself, then `STAGE=resolve CONFIRM=1 RESULT=clear` or
         `RESULT=filament`, or `OPENACE_RECOVER` if anything is doubtful (a trial that is stopped with an
         uncertain attempt, or aborted, is closed by recovery; there is no continuation). `STAGE=stop` and
         `STAGE=abort` always work, whatever the gates say.
      6. If step 4 was acceptable: add `capture:h0:5` to `verified_actions` by hand (the command never
         writes it, never records the head loaded, never declares success), restart, `OPENACE_RECOVER`.
         The row records the step size qualified. Until the token exists, every load on h0 is refused at
         preflight by name; a configured `capture_step_mm` above the qualified step is refused too, and
         raising it later re-opens this row.
   4. **The first LOAD on h0, operator at the machine** (the `first load to nozzle` row). A selection
      that feeds to the inlet edge, captures in whole-millimetre alternating steps (ACE, confirmed stop,
      extruder) up to `capture_mm`, then runs `_OPENACE_ZRU_PURGE` with its `load_mm` variable (100 mm,
      the vendor push length, NOT a measurement) and `WIPE_NOZZLE`. The operator watches for extrusion
      at the nozzle and adjusts `load_mm` from what they see; that adjustment IS the `load_mm`
      qualification.
   **Step 3 is load only.** There is no `OPENACE_UNLOAD` command yet, so nothing in this step retracts
   filament; unload (`_OPENACE_ZRU_UNLOAD_PREP` through tip shaping and the nip-clearing retract, then
   the ACE retract) is first exercised by the same-head swap in step 4, which is where the `unload prep
   clears the gear nip` row is filled.
4. *Operator confirmation.* **Same-head swap** between two units feeding the one head. This is the
   first unload the machine runs (see step 3): it fills the `unload prep clears the gear nip` row and
   decides the unload temperature policy recorded there.
5. *Operator confirmation.* **Cross-head change** to a different head.
6. *Operator confirmation.* **Already-loaded selection** (selecting the tool that is already active) is a
   no-op.
7. *Operator confirmation, if applicable to this printer's configuration.* **Direct-spool head.**
8. *Operator confirmation.* **Different-head preheat** (destination other than the active head).
9. *Operator confirmation.* **Stock-profile print** (unmapped, vendor path unmodified).
   Not applicable to the tested ACE-fed h0/h1: the idle ACE holds filament, so the unmodified
   vendor path cannot print without assist. Do not count an owned/mapped print as this row.
10. *Operator confirmation.* **Mapped start** (ordinary `SDCARD_PRINT_FILE` freezing the default
    map, or a start with an explicit override). Default-map/owned-T two-tool print PASSED below;
    an explicit override print remains a separate check.
11. *Operator confirmation.* **Cancel mid-swap and `OPENACE_RECOVER`.**
12. *Operator confirmation.* **Controlled disconnect during motion** -- unplug the unit mid-move and
    confirm the resulting stop is recorded as uncertain (never confirmed) and that recovery is required
    before the head is usable again.

## What a passing simulation row does not mean

Three kinds of non-hardware evidence appear in the matrix above, and they are not equivalent:

- **Upstream baseline** -- the vendored ACEResearch V1 emulator (`tests/emulator/aceresearch.py`,
  `tests/drivers/test_ace1_upstream_emulator.py`), an implementation openACE did not write. It validates
  V1 framing, CRC and correlation, and **nothing about state or motion**.
- **openACE simulation** -- `tests/emulator/ace1_device.py` and `tests/emulator/ace2_device.py`. Their
  motion timing, error codes and assist semantics are invented, and they share openACE's own codec, so
  they validate the driver and the transport but **never the protocol**.
- **Phase-1 byte fixtures** -- independently sourced (`tests/protocol/test_v1.py`), and the only
  non-hardware protocol evidence that exists. `tests/protocol/test_v2.py`'s fixtures are generated with
  the decoder's own CRC function (see `response_frame`'s docstring there), which proves the decoder
  inverts the builder and **nothing about an ACE 2**.

The ACE 2 has no upstream emulator at all, so its protocol rests on the phase-1 fixtures alone until
hardware captures exist. A green simulation row never says more than the kind of evidence above it names.

## The abort distinction

A row that ends in a stop records whether the stop was **confirmed** (a status sample taken after the
stop's completion barrier showed the slot in a KNOWN non-moving state, GC14) or **uncertain** (a timeout
or a disconnect, GC24). **A protocol timeout alone is never recorded as a confirmed stop.** The
"unplug mid-print" and "uncertain stop on disconnect" rows below are the ones this applies to directly,
and any hardware row that ends in a stop must say which of the two it observed.

## The matrix

A matrix indexed by printer x ACE generation x capability, not a checklist. `Evidence` is `simulation` or
`hardware` and nothing else. **A simulation row never qualifies the matching hardware row** (GC7): each
capability below appears twice, once per evidence kind, and the hardware row stays `pending` until the
on-device sequence above has actually run it on that unit.

- Printers: `zr_ultra` and `u1`. Every `u1` row is pending -- phase 4 owns that printer's adapter, and
  SSH is still off on that unit (see Prerequisites).
- Generations: `ace2` (the user's hardware) and `ace` (V1). **ACE 1 support is experimental. No V1
  unit is available for this project: every `ace`-generation hardware row is pending, and no release
  claim may cite one.**

| Printer | Generation | Capability | Check | Evidence | openACE version | Firmware | Status |
|---|---|---|---|---|---|---|---|
| `zr_ultra` | `ace2` | D7 non-RFID filament presence | Found 2026-09-18: qualification `begin` refused before motion with "no spool present" despite a loaded Wondermaker PLA+ spool. Diagnostics build `1abcb88` reported slot 0 filament word `unknown`, motion `idle`, presence null; the original snapshot collapsed null to false | hardware | `1abcb88` diagnostics | V1.1.31 | defect reproduced before fix |
| `zr_ultra` | `ace2` | D7 non-RFID filament presence | Fixed at `8bfc39a`; deployed and PROCESS restarted, PID 1443857, no tracebacks. Live slot 0 reports `present: true`, `has_identity: true`, `firmware_identified: false`, `filament_state: 1`, word `unknown`. Presence and configured PLA+/220 C identity remain distinct from RFID identification. This is a read-only semantic check, not capture/load qualification | hardware | `8bfc39a` | V1.1.31 | passed: non-RFID presence re-check |
| `zr_ultra` | `ace2` | D7 omitted-zero empty slot | Same live read at `8bfc39a`: physically empty slots 1–3 report null filament state/presence because their slot messages omit the filament field. Earlier `empty` words came from the old decoder's default. Follow-up applies zero only to a valid reported slot with the field omitted; malformed, duplicate, unrecognized and padded observations stay unknown | hardware | `8bfc39a` observation | V1.1.31 | omitted-default evidence recorded; follow-up live re-check pending |
| `zr_ultra` | `ace2` | D7 omitted-zero empty slot | `tests/protocol/test_v2.py::test_valid_reported_slot_defaults_omitted_filament_to_zero`, malformed/truncated counterparts, codec-to-guard matrix and `tests/drivers/test_status_normalisers.py::test_omitted_empty_default_over_real_pty` | simulation | D7 omitted-default follow-up | -- | covered |
| `zr_ultra` | `ace2` | identification | tests/drivers/test_ace2_driver.py::test_open_identifies_the_unit_and_reads_status_without_moving_anything | simulation | 0.1.0 | -- | covered |
| `zr_ultra` | `ace2` | identification | on-device 2026-09-17 (openACE main b01a72c, Klipper vendor build, Python 3.9.2): one ACE 2 on the modified cable at `/dev/ttyACM0` (USB 1a86:55d3, adapter serial 5B5F011090, by-path platform-ff440000.usb-usb-0:1.3:1.0); bound by `usb_serial`; identified as `device uid:8f3b4b9749b091083536364b`, firmware `V1.1.31`, `identity_distinguishable: true` (the device UID differs from the cable serial), identity persisted; sensors h0..h3 in `event` mode; nothing moved. Observed idle request cadence on the wire: 31 requests in 60 s = 0.51 req/s (configured idle poll 2 s); klippy RSS 47 MB with 288 MB free on the 487 MB host; no serial errors. Qualifies read-only identification only; no motion capability | hardware | 0.1.0 | ACE 2 fw V1.1.31 | passed |
| `zr_ultra` | `ace2` | unit identity across reconnect | tests/klipper/test_unit_identity.py::test_identity_survives_a_reconnect_because_the_record_outlives_the_driver | simulation | 0.1.0 | -- | covered |
| `zr_ultra` | `ace2` | unit identity across reconnect | on-device 2026-09-17: USB unplug/replug detected (`connected: false`, identity retained, `replacement_suspected: false`); after a Klipper restart the unit reconnected and the persisted identity (location, adapter serial, device UID) was COMPARED, not re-adopted — same unit. Two defects: (D1) no live reconnect path — status tells the operator to rerun `OPENACE_RECOVER`, which recovers head loaded-state only and never reopens the unit, so it stayed disconnected until a restart; (D2) `OPENACE_RECOVER` reports "no toolhead sensor" for every head because presence is known only from sensor edges and never read on demand. Both fixed in simulation (tests/klipper/test_hw_fixes.py): `OPENACE_RECOVER` now reopens and re-identifies a unit whose port is still attached, and recovery reads presence on demand and names which of the four sensor cases a head is in. **The re-plug row stays FAILED until the fixed build is rerun on the machine**. D2 re-verified on device 2026-09-17 at 2c59303 after a PROCESS restart (pid 1271963): recovery read all four switches fresh — h0 present, h1 absent, h2 present, h3 absent, matching the operator's two loaded filaments — and, with no per-head qualification token recorded, reported them as observations and recorded nothing. D1 re-verified on device 2026-09-18 at 2c59303 (same process, pid 1271963): after a second USB unplug/replug status read `disconnected` with an action naming OPENACE_RECOVER; the command reopened the unit and re-identified the same UID within a second (log: "unit ace0 reopened and re-identified"), then proceeded to the head questions | hardware | 0.1.0 | ACE 2 fw V1.1.31 | identity: passed; reconnect: passed (after D1 fix); recovery sensor read: passed (after D2 fix) |
| `zr_ultra` | `ace2` | USB serial names the unit, not the cable | tests/transport/test_discovery.py::test_a_serial_binding_is_never_satisfied_by_a_port_with_no_serial; tests/klipper/test_unit_identity.py::test_a_changed_adapter_serial_is_replacement_evidence_too; tests/klipper/test_review_signoff.py::test_a_serial_bound_unit_whose_serial_is_missing_is_still_refused, ::test_location_bound_unit_without_serial_or_uid_can_open, ::test_status_carries_the_location_only_limitation (a `usb_path:` binding connects and reports what it cannot promise; see limitation 2 below) | simulation | 0.1.0 | -- | covered |
| `zr_ultra` | `ace2` | USB serial names the unit, not the cable | on-device 2026-09-17: the USB serial `5B5F011090` belongs to the modified cable's adapter (1a86:55d3); the unit itself is identified by firmware UID `8f3b4b9749b091083536364b`, distinct from the serial, so a swapped unit on the same cable IS distinguishable — the row's premise is answered: serial = cable, UID = unit | hardware | 0.1.0 | ACE 2 fw V1.1.31 | passed (as UID) |
| `zr_ultra` | `ace2` | status polling | tests/drivers/test_ace2_driver.py::test_the_heartbeat_is_slow_while_idle_and_fast_only_while_an_operation_is_in_flight, ::test_next_poll_interval_stays_fast_while_a_stop_is_unresolved | simulation | 0.1.0 | -- | covered |
| `zr_ultra` | `ace2` | status polling | on-device 2026-09-17: 31 requests in 60 s idle = 0.51 req/s against the configured 2 s idle poll; no errors; klippy RSS 47 MB | hardware | 0.1.0 | ACE 2 fw V1.1.31 | passed |
| `zr_ultra` | `ace2` | slot insertion/removal | tests/drivers/test_ace2_driver.py::test_insertion_and_removal_are_reported_while_idle | simulation | 0.1.0 | -- | covered |
| `zr_ultra` | `ace2` | slot insertion/removal | on-device sequence (see "The on-device sequence" below); no unit run yet | hardware | -- | -- | pending |
| `zr_ultra` | `ace2` | bounded feed | tests/drivers/test_ace2_driver.py::test_a_bounded_feed_completes_only_after_the_ack_and_says_whether_motion_was_seen, ::test_a_feed_beyond_the_configured_bound_is_refused_before_anything_is_sent | simulation | 0.1.0 | -- | covered |
| `zr_ultra` | `ace2` | bounded feed | on-device sequence (see "The on-device sequence" below); no unit run yet | hardware | -- | -- | pending |
| `zr_ultra` | `ace2` | bounded retract | tests/coordinator/test_select.py::test_swap_between_units_on_one_head_retracts_from_old_unit | simulation | 0.1.0 | -- | covered |
| `zr_ultra` | `ace2` | bounded retract | on-device sequence (see "The on-device sequence" below); no unit run yet | hardware | -- | -- | pending |
| `zr_ultra` | `ace2` | confirmed stop | tests/drivers/test_ace2_driver.py::test_stop_is_confirmed_by_a_status_sample_not_by_the_ack, ::test_a_post_barrier_unknown_slot_never_confirms_a_stop | simulation | 0.1.0 | -- | covered |
| `zr_ultra` | `ace2` | confirmed stop | on-device sequence (see "The on-device sequence" below); no unit run yet | hardware | -- | -- | pending |
| `zr_ultra` | `ace2` | uncertain stop on disconnect | tests/drivers/test_ace2_driver.py::test_a_disconnect_during_a_move_reports_an_uncertain_stop | simulation | 0.1.0 | -- | covered |
| `zr_ultra` | `ace2` | uncertain stop on disconnect | on-device sequence (see "The on-device sequence" below); no unit run yet | hardware | -- | -- | pending |
| `zr_ultra` | `ace2` | feed assist | tests/drivers/test_ace2_driver.py::test_assist_is_refused_until_its_capability_is_established, ::test_assist_can_still_be_driven_when_a_unit_enables_it | simulation | 0.1.0 | -- | covered |
| `zr_ultra` | `ace2` | feed assist | Operator/Claude report 2026-09-18, `b35d623`, PID 1481892: h0 trial 4, 60 s idle held extended buffer; assisted 100 mm pull produced nozzle extrusion without clicking. USB-loss observation and scope below | hardware | b35d623 | ACE 2 fw V1.1.31 | PASSED ace0:0 trial; production lifecycle rows pending |
| `zr_ultra` | `ace2` | toolhead sensor semantics | tests/klipper/test_zr_ultra_printer.py::test_filament_arrival_reaches_openace_on_the_klipper_callback_not_on_a_tick (what the sensor callback carries is simulated, not verified against the real toolhead sensor; see open item 4) | simulation | 0.1.0 | -- | covered |
| `zr_ultra` | `ace2` | toolhead sensor semantics | on-device sequence (see "The on-device sequence" below); no unit run yet | hardware | -- | -- | pending |
| `zr_ultra` | `ace2` | sensor mode is `event` rather than `sampled` | tests/klipper/test_zr_ultra_printer.py::test_filament_arrival_reaches_openace_on_the_klipper_callback_not_on_a_tick, ::test_a_sensor_with_no_callback_falls_back_to_sampling_only_when_it_is_configured, ::test_the_fallback_rate_is_capped_at_10_hz | simulation | 0.1.0 | -- | covered |
| `zr_ultra` | `ace2` | sensor mode is `event` rather than `sampled` | on-device sequence (see "The on-device sequence" below); no unit run yet | hardware | -- | -- | pending |
| `zr_ultra` | `ace2` | sensor-guided load | tests/coordinator/test_contracts.py::test_sensorless_head_loads_with_length_only_evidence, ::test_sensorless_head_without_sensorless_load_mm_fails_at_feed | simulation | 0.1.0 | -- | covered |
| `zr_ultra` | `ace2` | sensor-guided load | on-device sequence (see "The on-device sequence" below); no unit run yet | hardware | -- | -- | pending |
| `zr_ultra` | `ace2` | same-head swap | tests/coordinator/test_select.py::test_swap_between_units_on_one_head_retracts_from_old_unit | simulation | 0.1.0 | -- | covered |
| `zr_ultra` | `ace2` | same-head swap, manual reverse unload + automatic load | 2026-09-18 h0 green ace0:0 cleared from hub under operator assessment; second SELECT loaded blue ace0:3 in 41 s, assist observed and blue nozzle extrusion confirmed; see post-D16 report | hardware | ab7ccae, PID 1733176 | V1.1.31 | PASSED end to end for this supervised/manual-unload workflow |
| `zr_ultra` | `ace2` | fully automatic same-head unload/swap | Requires qualified tip shaping, reverse steps and measured source clearance recipe; manual workflow does not qualify the full automatic sequence | hardware | -- | -- | pending |
| `zr_ultra` | `ace2` | cross-head change | tests/klipper/test_zr_ultra_printer.py::test_selection_calls_change_tool_with_the_physical_index_exactly_once | simulation | 0.1.0 | -- | covered |
| `zr_ultra` | `ace2` | cross-head change | on-device sequence (see "The on-device sequence" below); no unit run yet | hardware | -- | -- | pending |
| `zr_ultra` | `ace2` | already-loaded selection | tests/klipper/test_full_extra.py::test_selection_reads_the_active_head_fresh_not_from_a_stale_cache; tests/klipper/test_review_signoff.py::test_active_extruder_without_mount_evidence_must_not_feed, ::test_the_refusal_names_the_dock_sensor_it_read (the shortcut needs the head's dock sensor, not just the active extruder) | simulation | 0.1.0 | -- | covered |
| `zr_ultra` | `ace2` | already-loaded selection | on-device sequence (see "The on-device sequence" below); no unit run yet | hardware | -- | -- | pending |
| `zr_ultra` | `ace2` | direct-spool head | tests/klipper/test_zr_ultra_printer.py::test_selection_does_not_touch_box_modify_t | simulation | 0.1.0 | -- | covered |
| `zr_ultra` | `ace2` | direct-spool head | on-device sequence (see "The on-device sequence" below); no unit run yet | hardware | -- | -- | pending |
| `zr_ultra` | `ace2` | different-head preheat | tests/klipper/test_full_extra.py::test_preheat_routes_through_the_same_seam_and_needs_no_motion_gate, ::test_preheat_uses_the_jobs_destination_not_the_default_map | simulation | 0.1.0 | -- | covered |
| `zr_ultra` | `ace2` | different-head preheat | on-device sequence (see "The on-device sequence" below); no unit run yet | hardware | -- | -- | pending |
| `zr_ultra` | `ace2` | stock-profile print | tests/klipper/test_lifecycle.py (phase-2 stock-path regression set, carried forward unmodified) | simulation | 0.1.0 | -- | covered |
| `zr_ultra` | `ace2` | stock-profile print, unmodified vendor path | Tested heads are ACE-fed and require openACE buffer assist; the vendor-only path cannot supply that. The two-tool result below used openACE T ownership and a frozen default map | hardware | 2bf6336 runtime equivalent, operator report | V1.1.31 | NOT APPLICABLE on these ACE-fed heads |
| `zr_ultra` | `ace2` | mapped start | tests/klipper/test_full_extra.py::test_a_mapped_selection_runs_end_to_end_through_the_command | simulation | 0.1.0 | -- | covered |
| `zr_ultra` | `ace2` | mapped start | 2026-09-18 two-tool print via Moonraker, default map frozen, owned T0/T1; 16 selections, assist handoffs and buffer refill observed; see first-print report below | hardware | 2bf6336 runtime equivalent, operator report | V1.1.31 | PASSED default-map print; explicit override pending |
| `zr_ultra` | `ace2` | cancel mid-swap and recover | tests/klipper/test_full_extra.py::test_cancel_during_wait_moves_stops_the_change_before_any_purge, ::test_recover_reconciles_and_needs_a_destination_to_confirm; tests/klipper/test_review_signoff.py::test_a_macro_error_with_a_failed_barrier_keeps_the_printer_reserved, ::test_recover_releases_the_printer_only_when_a_barrier_returns, ::test_late_failed_barrier_keeps_reservations, ::test_shutdown_during_barrier_is_not_stop_evidence, ::test_an_event_from_a_previous_printer_session_is_ignored (a failed or shutdown-interrupted motion barrier holds the printer until another barrier returns, including when the action's waiter has already timed out or been cancelled; the evidence is correlated to the printer session and the owning operation) | simulation | 0.1.0 | -- | covered |
| `zr_ultra` | `ace2` | cancel mid-swap and recover | on-device sequence (see "The on-device sequence" below); no unit run yet | hardware | -- | -- | pending |
| `zr_ultra` | `ace2` | unplug mid-print | tests/klipper/test_full_extra.py::test_a_shutdown_mid_change_stops_the_unit_and_requires_recovery; tests/drivers/test_ace2_driver.py::test_a_disconnect_during_a_move_reports_an_uncertain_stop; tests/klipper/test_review_signoff.py::test_shutdown_during_barrier_is_not_stop_evidence, ::test_a_shutdown_after_a_macro_error_is_still_motion_unknown (a shutdown that interrupted the barrier leaves the TOOLHEAD uncertain too, not just the unit) | simulation | 0.1.0 | -- | covered |
| `zr_ultra` | `ace2` | unplug mid-print | on-device sequence (see "The on-device sequence" below); no unit run yet | hardware | -- | -- | pending |
| `zr_ultra` | `ace2` | vendor macro names exist as configured (park, unload prep, purge, wipe) | tests/klipper/test_zr_ultra_printer.py::test_park_unload_prep_and_finish_load_call_the_configured_macros, ::test_a_missing_vendor_macro_is_a_named_refusal_not_a_silent_skip, ::test_preflight_names_everything_missing_before_a_change_begins; tests/klipper/test_hw_fixes_2.py::test_the_defaults_are_entry_points_that_exist_and_stay_pending, ::test_the_template_ships_every_macro_the_defaults_name, ::test_preflight_load_checks_the_configured_macro_names_not_the_defaults (the defaults are now `_OPENACE_ZRU_PARK` / `_OPENACE_ZRU_UNLOAD_PREP` / `_OPENACE_ZRU_PURGE` from the installed template and the vendor's `WIPE_NOZZLE`; preflight names whichever configured macro is not registered) | simulation | 0.1.0 | -- | covered |
| `zr_ultra` | `ace2` | vendor macro names exist as configured (park, unload prep, purge, wipe) | on-device 2026-09-18 (read-only, nothing moved): the full `gcode_macro` list was scanned. Two defects: (D4) the phase-3 defaults `SM_UNLOAD_PREP`, `SM_PURGE` and `CLEAN_NOZZLE` do not exist on this machine; present are `WIPE_NOZZLE`, `_TIP_SHAPE_RETRACT` (`MATERIAL=`/`CLASS=`/`T=`, assumes the hotend is hot) and no parametric purge (`EXTRUDE_FILAMENT` is a fixed 100 mm at 220 C that then wipes and DOCKS the tool), so preflight refused `finish_load` and there was nowhere to point `purge`; (D5) the `park` default `PARK_CURRENT_TOOL` is `_UNLOCK_TOOL T=current` plus a retry, so it drops the tool into its dock and the coordinator would have fed, purged and wiped with no tool on the carriage. Both fixed in simulation at this branch (`phase3-hw-fixes-2`): the defaults point at `_OPENACE_ZRU_PARK` (a homed move to the vendor purge position `X-13 Y80` in the selected tool's offset frame, never `_UNLOCK_TOOL`), `_OPENACE_ZRU_PURGE PURGE=<mm3>` and `_OPENACE_ZRU_UNLOAD_PREP` shipped in `config/openace-zr_ultra.cfg`, and `WIPE_NOZZLE`; `park` re-reads mount evidence after the barrier and fails the operation when the tool is gone (tests/klipper/test_hw_fixes_2.py::test_park_macro_refuses_unhomed_moves_to_the_purge_position_and_never_unlocks, ::test_park_fails_when_the_head_is_no_longer_mounted_after_the_barrier, ::test_a_park_that_unlocks_the_tool_stops_the_change_before_unload_prep_and_feed; tests/coordinator/test_capture.py::test_a_park_failure_carries_the_adapters_evidence). **Hardware verification pending**: the row is filled by step 3 part 4 (park to the purge position with the tool still mounted, purge, wipe) after the fixed build is deployed with a Klipper PROCESS restart | hardware | -- | ACE 2 fw V1.1.31 | D4, D5 found; fix pending hardware verification |
| `zr_ultra` | `ace2` | mount evidence (dock polarity + hall band) | tests/klipper/test_hw_fixes_2.py::test_dock_polarity_docked_false_plus_hall_in_band_plus_active_is_mounted, ::test_hall_band_endpoints_are_inclusive, ::test_a_hall_reading_that_is_not_a_finite_number_is_not_mounted, ::test_a_missing_dock_object_or_hall_object_is_not_mounted_and_is_named, ::test_the_dock_and_hall_defaults_are_wired_with_no_config, ::test_snapshot_and_selection_use_the_one_predicate (one fresh-read predicate: active extruder, `docked<n>` reads exactly False, `custom_hall.Raw` finite and inside 3450..6000 inclusive; anything missing or unreadable is "not mounted" with the failing piece named) | simulation | 0.1.0 | -- | covered |
| `zr_ultra` | `ace2` | mount evidence (dock polarity + hall band) | on-device 2026-09-18 (read-only, nothing moved): with tool 2 on the carriage `docked2.filament_detected` read False and `docked0/1/3` read True; the vendor's `_CHECK_AND_LOCK` refuses to lock when `docked<T>.filament_detected == False` ("tool is not properly placed on the mounting bracket"), so `docked<n>` True means IN ITS DOCK. `custom_hall.Raw` read 4532 with the tool latched; the vendor's `_check_hall_sensor` rejects `Raw > 6000 or Raw < 3450`. One defect: (D3) `ZrUltraPrinter` had the polarity inverted AND configured no dock sensor at all (`dock_sensor_default()` was never called), so `select_head` and the already-active shortcut refused every selection, and with a sensor configured a mounted head would have read "not mounted". Fixed in simulation at this branch: `dock_sensor` defaults to `filament_switch_sensor docked<n>`, `mount_hall` / `mount_hall_band` default to `custom_hall` / `3450, 6000`, and `snapshot`, selection and post-park all use the one predicate. **Hardware verification pending**: the row is filled when a selection on the fixed build reports h0 mounted with the evidence string, and a tool left in its dock is refused by name | hardware | -- | ACE 2 fw V1.1.31 | D3 found; fix pending hardware verification |
| `zr_ultra` | `ace2` | capture qualification (`capture:<head>:<step>`) | tests/coordinator/test_capture.py::test_capture_without_the_qualification_token_is_refused, ::test_a_configured_step_above_the_qualified_step_is_refused, ::test_a_configured_step_below_the_qualified_step_is_allowed, ::test_capture_mm_unset_is_refused_at_preflight_naming_the_option; tests/klipper/test_hw_fixes_2.py::test_an_unqualified_capture_step_is_refused_before_any_movement_through_the_extra, ::test_a_malformed_capture_token_refuses_the_adapter_by_name; the OPENACE_QUALIFY command itself: tests/coordinator/test_qualify.py (every row of the transition table, C1 revalidation, C4 accounting, recovery's one outcome, every exit), tests/klipper/test_qualify.py (adapter retract/at_park/preflight_qualify, the gate split by stage, the status object, the edit guards through the booted extra), tests/klipper/test_zr_ultra_macros.py::test_retract_* (`_OPENACE_ZRU_RETRACT` rendered) (the gate, not the physics: a load is refused before selection unless `verified_actions` carries `capture:h0:<step>` and the configured `capture_step_mm` is at or below it) | simulation | 0.1.0 | -- | covered |
| `zr_ultra` | `ace2` | capture qualification (`capture:<head>:<step>`) | Operator/Claude report 2026-09-18, h0 trial 3 on `7880d71`: begin selected T2 -> T0, parked, targeted 220 C and stopped edge feed on the inlet; advances 5x5 mm, observed buffer movement 1–2 mm at 25 mm; pair at 30 mm extended buffer about 5 mm on ACE half and retracted it on extruder half; cleanup retracted, inlet clear, operator resolved clear. `capture:h0:5` recorded; h0 capture_mm 35 / step 5. This qualifies capture only, not nozzle loading or assist | hardware | 7880d71 | ACE 2 fw V1.1.31 | PASSED h0, 5 mm step, 2026-09-18 |
| `zr_ultra` | `ace2` | first load to nozzle (`load_mm` qualification) | tests/coordinator/test_capture.py::test_capture_alternates_ace_step_confirmed_stop_extruder_step_with_the_remainder_last, ::test_the_encoded_lengths_on_the_emulators_wire_are_the_steps, ::test_readiness_is_rechecked_before_the_first_step, ::test_a_cold_first_load_passes_preflight_and_heats, ::test_a_target_below_min_extrude_temp_is_refused_before_selection, ::test_extruder_action_failed_on_a_middle_step_keeps_printer_motion_reserved; tests/klipper/test_hw_fixes_2.py::test_a_selection_through_the_whole_extra_captures_in_qualified_steps, ::test_purge_macro_carries_load_mm_as_a_documented_variable_and_purges_in_mm3, ::test_a_successful_bracket_extrudes_the_commanded_length_and_restores_the_callers_state (whole-millimetre alternating capture, ACE then confirmed stop then extruder, remainder last; then `_OPENACE_ZRU_PURGE` pushes `load_mm` plus the slicer flush volume inside a state bracket) | simulation | 0.1.0 | -- | covered |
| `zr_ultra` | `ace2` | first load to nozzle (`load_mm` qualification) | Operator/Claude report 2026-09-18 on `7880d71`: SELECT TOOL=0 completed in 65 s and recorded loaded(BOTH, verified), but NO filament extruded during the 100 mm push; extruder clicked/skipped and ACE buffer did not move. D9: idle ACE holds the filament, unlike capture where the ACE just supplied slack. Command completion was not physical loading. Correct the record with FORGET; qualify buffer assist and actual nozzle flow before retrying this row. D6 distances remain configured, not physically validated nozzle loading | hardware | 7880d71 | ACE 2 fw V1.1.31 | FAILED D9 (historical); assisted 100 mm qualified below |
| `zr_ultra` | `ace2` | unload prep clears the gear nip | Rendered vendor fixture and adapter tests: full `_TIP_SHAPE_RETRACT MATERIAL=` selects class and temperature; fresh result read after return; net 57 mm for pla/abs/soft, 27 mm for petg; remainder `load_mm + capture_mm + 10 - net`. Physical heater routing, waiting, failure/abort and modal restoration covered in test_hw_fixes_2.py and test_zr_ultra_macros.py | simulation | unload-tip | -- | covered |
| `zr_ultra` | `ace2` | unload prep clears the gear nip | Operator selected the full tuned `_TIP_SHAPE_RETRACT MATERIAL=` including its temperature table. Verify nozzle tip formation, nip clearance, ACE retract and subsequent load at step 4; user modifications to per-class extrusion nets need requalification. Assist is stopped before unload: verify the vendor's forward tip-shaping moves physically work under that condition | hardware | -- | -- | pending |
| `zr_ultra` | `ace2` | sensor quiet around filament motion | tests/coordinator/test_capture.py::test_the_sensor_is_quieted_after_park_and_restored_after_finish_load, ::test_a_quiet_that_fails_stops_the_operation_before_any_feed_and_still_restores, ::test_restore_runs_on_every_failure_path; tests/klipper/test_hw_fixes_2.py::test_quiet_disables_only_that_heads_sensor_and_restore_puts_back_what_the_vendor_set, ::test_quiet_cancels_a_scheduled_delayed_pause_when_the_object_exists, ::test_a_shutdown_leaves_the_sensor_disabled_with_a_status_note_and_never_raises (only the destination head's `filament<n>` runout sensor is disabled, after selection and park so the vendor's `_ENABLE_SENSOR` effects are already in place; a scheduled `delayed_pause<n>` is cancelled; the vendor's enabled state is restored on every exit) | simulation | 0.1.0 | -- | covered |
| `zr_ultra` | `ace2` | sensor quiet around filament motion | on-device 2026-09-18 (read-only): `filament0`'s `runout_gcode` schedules `PAUSE` through `delayed_gcode delayed_pause0` 2.5 s after the switch clears, and `delayed_pause0..3` are NOT in Moonraker's object list (the adapter finds them through `printer.lookup_object`). **Hardware verification pending**: filled when a retract past the inlet switch during step 4 queues no `PAUSE` and `OPENACE_STATUS` shows the sensor re-enabled as the vendor left it afterwards | hardware | -- | -- | pending |
| `zr_ultra` | `ace` | identification | tests/drivers/test_ace1_driver.py::test_the_v1_unit_is_identified_by_its_usb_serial_and_reports_firmware | simulation | 0.1.0 | -- | covered |
| `zr_ultra` | `ace` | identification | on-device sequence (see "The on-device sequence" below); no unit run yet | hardware | -- | -- | pending |
| `zr_ultra` | `ace` | unit identity across reconnect | tests/drivers/test_ace1_driver.py::test_a_different_v1_unit_on_the_same_binding_is_refused | simulation | 0.1.0 | -- | covered |
| `zr_ultra` | `ace` | unit identity across reconnect | on-device sequence (see "The on-device sequence" below); no unit run yet | hardware | -- | -- | pending |
| `zr_ultra` | `ace` | USB serial names the unit, not the cable | tests/drivers/test_ace1_driver.py::test_a_v1_unit_on_a_port_with_no_serial_number_is_refused; tests/klipper/test_review_signoff.py::test_a_serial_bound_unit_whose_serial_is_missing_is_still_refused, ::test_location_bound_unit_without_serial_or_uid_can_open (a `usb_path:` binding connects and reports what it cannot promise; see limitation 2 below) | simulation | 0.1.0 | -- | covered |
| `zr_ultra` | `ace` | USB serial names the unit, not the cable | on-device sequence (see "The on-device sequence" below); no unit run yet | hardware | -- | -- | pending |
| `zr_ultra` | `ace` | status polling | no V1-specific cadence test; V1 shares the ACE-2 poll contract (see zr_ultra/ace2 row) through the same coordinator | simulation | 0.1.0 | -- | covered |
| `zr_ultra` | `ace` | status polling | on-device sequence (see "The on-device sequence" below); no unit run yet | hardware | -- | -- | pending |
| `zr_ultra` | `ace` | slot insertion/removal | tests/drivers/test_ace2_driver.py::test_insertion_and_removal_are_reported_while_idle | simulation | 0.1.0 | -- | covered |
| `zr_ultra` | `ace` | slot insertion/removal | on-device sequence (see "The on-device sequence" below); no unit run yet | hardware | -- | -- | pending |
| `zr_ultra` | `ace` | bounded feed | tests/drivers/test_ace1_driver.py::test_a_bounded_feed_and_a_confirmed_stop_behave_as_they_do_on_ace_2 | simulation | 0.1.0 | -- | covered |
| `zr_ultra` | `ace` | bounded feed | on-device sequence (see "The on-device sequence" below); no unit run yet | hardware | -- | -- | pending |
| `zr_ultra` | `ace` | bounded retract | not separately exercised for V1; the coordinator-level retract test (see zr_ultra/ace2 row) does not vary by driver generation | simulation | 0.1.0 | -- | covered |
| `zr_ultra` | `ace` | bounded retract | on-device sequence (see "The on-device sequence" below); no unit run yet | hardware | -- | -- | pending |
| `zr_ultra` | `ace` | confirmed stop | tests/drivers/test_ace1_driver.py::test_a_bounded_feed_and_a_confirmed_stop_behave_as_they_do_on_ace_2 | simulation | 0.1.0 | -- | covered |
| `zr_ultra` | `ace` | confirmed stop | on-device sequence (see "The on-device sequence" below); no unit run yet | hardware | -- | -- | pending |
| `zr_ultra` | `ace` | uncertain stop on disconnect | tests/drivers/test_ace1_driver.py::test_a_v1_disconnect_reports_an_uncertain_stop | simulation | 0.1.0 | -- | covered |
| `zr_ultra` | `ace` | uncertain stop on disconnect | on-device sequence (see "The on-device sequence" below); no unit run yet | hardware | -- | -- | pending |
| `zr_ultra` | `ace` | feed assist | tests/drivers/test_ace1_driver.py::test_assist_is_refused_on_v1_too_until_its_capability_is_established | simulation | 0.1.0 | -- | covered |
| `zr_ultra` | `ace` | feed assist | on-device sequence (see "The on-device sequence" below); no unit run yet | hardware | -- | -- | pending |
| `zr_ultra` | `ace` | toolhead sensor semantics | tests/klipper/test_zr_ultra_printer.py::test_filament_arrival_reaches_openace_on_the_klipper_callback_not_on_a_tick (what the sensor callback carries is simulated, not verified against the real toolhead sensor; see open item 4) -- generation-agnostic: driven through the `Driver` interface (`openace/interfaces/types.py`), same evidence applies to either generation (note 5) | simulation | 0.1.0 | -- | covered |
| `zr_ultra` | `ace` | toolhead sensor semantics | on-device sequence (see "The on-device sequence" below); no unit run yet | hardware | -- | -- | pending |
| `zr_ultra` | `ace` | sensor mode is `event` rather than `sampled` | tests/klipper/test_zr_ultra_printer.py::test_filament_arrival_reaches_openace_on_the_klipper_callback_not_on_a_tick, ::test_a_sensor_with_no_callback_falls_back_to_sampling_only_when_it_is_configured, ::test_the_fallback_rate_is_capped_at_10_hz -- generation-agnostic: driven through the `Driver` interface (`openace/interfaces/types.py`), same evidence applies to either generation (note 5) | simulation | 0.1.0 | -- | covered |
| `zr_ultra` | `ace` | sensor mode is `event` rather than `sampled` | on-device sequence (see "The on-device sequence" below); no unit run yet | hardware | -- | -- | pending |
| `zr_ultra` | `ace` | sensor-guided load | tests/coordinator/test_contracts.py::test_sensorless_head_loads_with_length_only_evidence, ::test_sensorless_head_without_sensorless_load_mm_fails_at_feed -- generation-agnostic: driven through the `Driver` interface (`openace/interfaces/types.py`), same evidence applies to either generation (note 5) | simulation | 0.1.0 | -- | covered |
| `zr_ultra` | `ace` | sensor-guided load | on-device sequence (see "The on-device sequence" below); no unit run yet | hardware | -- | -- | pending |
| `zr_ultra` | `ace` | same-head swap | tests/coordinator/test_select.py::test_swap_between_units_on_one_head_retracts_from_old_unit -- generation-agnostic: driven through the `Driver` interface (`openace/interfaces/types.py`), same evidence applies to either generation (note 5) | simulation | 0.1.0 | -- | covered |
| `zr_ultra` | `ace` | same-head swap | on-device sequence (see "The on-device sequence" below); no unit run yet | hardware | -- | -- | pending |
| `zr_ultra` | `ace` | cross-head change | tests/klipper/test_zr_ultra_printer.py::test_selection_calls_change_tool_with_the_physical_index_exactly_once -- generation-agnostic: driven through the `Driver` interface (`openace/interfaces/types.py`), same evidence applies to either generation (note 5) | simulation | 0.1.0 | -- | covered |
| `zr_ultra` | `ace` | cross-head change | on-device sequence (see "The on-device sequence" below); no unit run yet | hardware | -- | -- | pending |
| `zr_ultra` | `ace` | already-loaded selection | tests/klipper/test_full_extra.py::test_selection_reads_the_active_head_fresh_not_from_a_stale_cache; tests/klipper/test_review_signoff.py::test_active_extruder_without_mount_evidence_must_not_feed (the shortcut needs the head's dock sensor, not just the active extruder) -- generation-agnostic: driven through the `Driver` interface (`openace/interfaces/types.py`), same evidence applies to either generation (note 5) | simulation | 0.1.0 | -- | covered |
| `zr_ultra` | `ace` | already-loaded selection | on-device sequence (see "The on-device sequence" below); no unit run yet | hardware | -- | -- | pending |
| `zr_ultra` | `ace` | direct-spool head | tests/klipper/test_zr_ultra_printer.py::test_selection_does_not_touch_box_modify_t -- generation-agnostic: driven through the `Driver` interface (`openace/interfaces/types.py`), same evidence applies to either generation (note 5) | simulation | 0.1.0 | -- | covered |
| `zr_ultra` | `ace` | direct-spool head | on-device sequence (see "The on-device sequence" below); no unit run yet | hardware | -- | -- | pending |
| `zr_ultra` | `ace` | different-head preheat | tests/klipper/test_full_extra.py::test_preheat_routes_through_the_same_seam_and_needs_no_motion_gate, ::test_preheat_uses_the_jobs_destination_not_the_default_map -- generation-agnostic: driven through the `Driver` interface (`openace/interfaces/types.py`), same evidence applies to either generation (note 5) | simulation | 0.1.0 | -- | covered |
| `zr_ultra` | `ace` | different-head preheat | on-device sequence (see "The on-device sequence" below); no unit run yet | hardware | -- | -- | pending |
| `zr_ultra` | `ace` | stock-profile print | tests/klipper/test_lifecycle.py (phase-2 stock-path regression set, carried forward unmodified) -- generation-agnostic: driven through the `Driver` interface (`openace/interfaces/types.py`), same evidence applies to either generation (note 5) | simulation | 0.1.0 | -- | covered |
| `zr_ultra` | `ace` | stock-profile print | on-device sequence (see "The on-device sequence" below); no unit run yet | hardware | -- | -- | pending |
| `zr_ultra` | `ace` | mapped start | tests/klipper/test_full_extra.py::test_a_mapped_selection_runs_end_to_end_through_the_command -- generation-agnostic: driven through the `Driver` interface (`openace/interfaces/types.py`), same evidence applies to either generation (note 5) | simulation | 0.1.0 | -- | covered |
| `zr_ultra` | `ace` | mapped start | on-device sequence (see "The on-device sequence" below); no unit run yet | hardware | -- | -- | pending |
| `zr_ultra` | `ace` | cancel mid-swap and recover | tests/klipper/test_full_extra.py::test_cancel_during_wait_moves_stops_the_change_before_any_purge, ::test_recover_reconciles_and_needs_a_destination_to_confirm; tests/klipper/test_review_signoff.py::test_a_macro_error_with_a_failed_barrier_keeps_the_printer_reserved, ::test_late_failed_barrier_keeps_reservations, ::test_shutdown_during_barrier_is_not_stop_evidence (a failed or shutdown-interrupted motion barrier holds the printer until another barrier returns, including when the action's waiter has already timed out or been cancelled) -- generation-agnostic: driven through the `Driver` interface (`openace/interfaces/types.py`), same evidence applies to either generation (note 5) | simulation | 0.1.0 | -- | covered |
| `zr_ultra` | `ace` | cancel mid-swap and recover | on-device sequence (see "The on-device sequence" below); no unit run yet | hardware | -- | -- | pending |
| `zr_ultra` | `ace` | unplug mid-print | tests/klipper/test_full_extra.py::test_a_shutdown_mid_change_stops_the_unit_and_requires_recovery (coordinator-level, generation-agnostic); tests/drivers/test_ace1_driver.py::test_a_v1_disconnect_reports_an_uncertain_stop (V1-specific driver-level evidence, see note 6) | simulation | 0.1.0 | -- | covered |
| `zr_ultra` | `ace` | unplug mid-print | on-device sequence (see "The on-device sequence" below); no unit run yet | hardware | -- | -- | pending |
| `zr_ultra` | `ace` | vendor macro names exist as configured (park, unload prep, purge, wipe) | tests/klipper/test_zr_ultra_printer.py::test_park_unload_prep_and_finish_load_call_the_configured_macros, ::test_a_missing_vendor_macro_is_a_named_refusal_not_a_silent_skip, ::test_preflight_names_everything_missing_before_a_change_begins -- generation-agnostic: driven through the `Driver` interface (`openace/interfaces/types.py`), same evidence applies to either generation (note 5) | simulation | 0.1.0 | -- | covered |
| `zr_ultra` | `ace` | vendor macro names exist as configured (park, unload prep, purge, wipe) | on-device sequence (see "The on-device sequence" below); no unit run yet | hardware | -- | -- | pending |
| `u1` | `ace2` | identification | no phase-3 simulation pairs an ACE driver with the U1 printer profile (`tests/klipper/test_u1_profile.py` covers only tool-command takeover and heater routing) | simulation | 0.1.0 | -- | pending |
| `u1` | `ace2` | identification | on-device sequence (see "The on-device sequence" below); no unit run yet | hardware | -- | -- | pending |
| `u1` | `ace2` | unit identity across reconnect | no phase-3 simulation pairs an ACE driver with the U1 printer profile (`tests/klipper/test_u1_profile.py` covers only tool-command takeover and heater routing) | simulation | 0.1.0 | -- | pending |
| `u1` | `ace2` | unit identity across reconnect | on-device sequence (see "The on-device sequence" below); no unit run yet | hardware | -- | -- | pending |
| `u1` | `ace2` | USB serial names the unit, not the cable | no phase-3 simulation pairs an ACE driver with the U1 printer profile (`tests/klipper/test_u1_profile.py` covers only tool-command takeover and heater routing) | simulation | 0.1.0 | -- | pending |
| `u1` | `ace2` | USB serial names the unit, not the cable | on-device sequence (see "The on-device sequence" below); no unit run yet | hardware | -- | -- | pending |
| `u1` | `ace2` | status polling | no phase-3 simulation pairs an ACE driver with the U1 printer profile (`tests/klipper/test_u1_profile.py` covers only tool-command takeover and heater routing) | simulation | 0.1.0 | -- | pending |
| `u1` | `ace2` | status polling | on-device sequence (see "The on-device sequence" below); no unit run yet | hardware | -- | -- | pending |
| `u1` | `ace2` | slot insertion/removal | no phase-3 simulation pairs an ACE driver with the U1 printer profile (`tests/klipper/test_u1_profile.py` covers only tool-command takeover and heater routing) | simulation | 0.1.0 | -- | pending |
| `u1` | `ace2` | slot insertion/removal | on-device sequence (see "The on-device sequence" below); no unit run yet | hardware | -- | -- | pending |
| `u1` | `ace2` | bounded feed | no phase-3 simulation pairs an ACE driver with the U1 printer profile (`tests/klipper/test_u1_profile.py` covers only tool-command takeover and heater routing) | simulation | 0.1.0 | -- | pending |
| `u1` | `ace2` | bounded feed | on-device sequence (see "The on-device sequence" below); no unit run yet | hardware | -- | -- | pending |
| `u1` | `ace2` | bounded retract | no phase-3 simulation pairs an ACE driver with the U1 printer profile (`tests/klipper/test_u1_profile.py` covers only tool-command takeover and heater routing) | simulation | 0.1.0 | -- | pending |
| `u1` | `ace2` | bounded retract | on-device sequence (see "The on-device sequence" below); no unit run yet | hardware | -- | -- | pending |
| `u1` | `ace2` | confirmed stop | no phase-3 simulation pairs an ACE driver with the U1 printer profile (`tests/klipper/test_u1_profile.py` covers only tool-command takeover and heater routing) | simulation | 0.1.0 | -- | pending |
| `u1` | `ace2` | confirmed stop | on-device sequence (see "The on-device sequence" below); no unit run yet | hardware | -- | -- | pending |
| `u1` | `ace2` | uncertain stop on disconnect | no phase-3 simulation pairs an ACE driver with the U1 printer profile (`tests/klipper/test_u1_profile.py` covers only tool-command takeover and heater routing) | simulation | 0.1.0 | -- | pending |
| `u1` | `ace2` | uncertain stop on disconnect | on-device sequence (see "The on-device sequence" below); no unit run yet | hardware | -- | -- | pending |
| `u1` | `ace2` | feed assist | no phase-3 simulation pairs an ACE driver with the U1 printer profile (`tests/klipper/test_u1_profile.py` covers only tool-command takeover and heater routing) | simulation | 0.1.0 | -- | pending |
| `u1` | `ace2` | feed assist | on-device sequence (see "The on-device sequence" below); no unit run yet | hardware | -- | -- | pending |
| `u1` | `ace2` | toolhead sensor semantics | phase 4 owns the U1 printer adapter; it registers no motion actions in phase 3 (`tests/klipper/test_u1_profile.py::test_the_u1_adapter_is_marked_unverified`) | simulation | 0.1.0 | -- | pending |
| `u1` | `ace2` | toolhead sensor semantics | on-device sequence (see "The on-device sequence" below); no unit run yet | hardware | -- | -- | pending |
| `u1` | `ace2` | sensor mode is `event` rather than `sampled` | phase 4 owns the U1 printer adapter; it registers no motion actions in phase 3 (`tests/klipper/test_u1_profile.py::test_the_u1_adapter_is_marked_unverified`) | simulation | 0.1.0 | -- | pending |
| `u1` | `ace2` | sensor mode is `event` rather than `sampled` | on-device sequence (see "The on-device sequence" below); no unit run yet | hardware | -- | -- | pending |
| `u1` | `ace2` | sensor-guided load | phase 4 owns the U1 printer adapter; it registers no motion actions in phase 3 (`tests/klipper/test_u1_profile.py::test_the_u1_adapter_is_marked_unverified`) | simulation | 0.1.0 | -- | pending |
| `u1` | `ace2` | sensor-guided load | on-device sequence (see "The on-device sequence" below); no unit run yet | hardware | -- | -- | pending |
| `u1` | `ace2` | same-head swap | phase 4 owns the U1 printer adapter; it registers no motion actions in phase 3 (`tests/klipper/test_u1_profile.py::test_the_u1_adapter_is_marked_unverified`) | simulation | 0.1.0 | -- | pending |
| `u1` | `ace2` | same-head swap | on-device sequence (see "The on-device sequence" below); no unit run yet | hardware | -- | -- | pending |
| `u1` | `ace2` | cross-head change | phase 4 owns the U1 printer adapter; it registers no motion actions in phase 3 (`tests/klipper/test_u1_profile.py::test_the_u1_adapter_is_marked_unverified`) | simulation | 0.1.0 | -- | pending |
| `u1` | `ace2` | cross-head change | on-device sequence (see "The on-device sequence" below); no unit run yet | hardware | -- | -- | pending |
| `u1` | `ace2` | already-loaded selection | phase 4 owns the U1 printer adapter; it registers no motion actions in phase 3 (`tests/klipper/test_u1_profile.py::test_the_u1_adapter_is_marked_unverified`) | simulation | 0.1.0 | -- | pending |
| `u1` | `ace2` | already-loaded selection | on-device sequence (see "The on-device sequence" below); no unit run yet | hardware | -- | -- | pending |
| `u1` | `ace2` | direct-spool head | phase 4 owns the U1 printer adapter; it registers no motion actions in phase 3 (`tests/klipper/test_u1_profile.py::test_the_u1_adapter_is_marked_unverified`) | simulation | 0.1.0 | -- | pending |
| `u1` | `ace2` | direct-spool head | on-device sequence (see "The on-device sequence" below); no unit run yet | hardware | -- | -- | pending |
| `u1` | `ace2` | different-head preheat | phase 4 owns the U1 printer adapter; it registers no motion actions in phase 3 (`tests/klipper/test_u1_profile.py::test_the_u1_adapter_is_marked_unverified`) | simulation | 0.1.0 | -- | pending |
| `u1` | `ace2` | different-head preheat | on-device sequence (see "The on-device sequence" below); no unit run yet | hardware | -- | -- | pending |
| `u1` | `ace2` | stock-profile print | phase 4 owns the U1 printer adapter; it registers no motion actions in phase 3 (`tests/klipper/test_u1_profile.py::test_the_u1_adapter_is_marked_unverified`) | simulation | 0.1.0 | -- | pending |
| `u1` | `ace2` | stock-profile print | on-device sequence (see "The on-device sequence" below); no unit run yet | hardware | -- | -- | pending |
| `u1` | `ace2` | mapped start | phase 4 owns the U1 printer adapter; it registers no motion actions in phase 3 (`tests/klipper/test_u1_profile.py::test_the_u1_adapter_is_marked_unverified`) | simulation | 0.1.0 | -- | pending |
| `u1` | `ace2` | mapped start | on-device sequence (see "The on-device sequence" below); no unit run yet | hardware | -- | -- | pending |
| `u1` | `ace2` | cancel mid-swap and recover | phase 4 owns the U1 printer adapter; it registers no motion actions in phase 3 (`tests/klipper/test_u1_profile.py::test_the_u1_adapter_is_marked_unverified`) | simulation | 0.1.0 | -- | pending |
| `u1` | `ace2` | cancel mid-swap and recover | on-device sequence (see "The on-device sequence" below); no unit run yet | hardware | -- | -- | pending |
| `u1` | `ace2` | unplug mid-print | phase 4 owns the U1 printer adapter; it registers no motion actions in phase 3 (`tests/klipper/test_u1_profile.py::test_the_u1_adapter_is_marked_unverified`) | simulation | 0.1.0 | -- | pending |
| `u1` | `ace2` | unplug mid-print | on-device sequence (see "The on-device sequence" below); no unit run yet | hardware | -- | -- | pending |
| `u1` | `ace2` | vendor macro names exist as configured (park, unload prep, purge, wipe) | phase 4 owns the U1 printer adapter; it registers no motion actions in phase 3 (`tests/klipper/test_u1_profile.py::test_the_u1_adapter_is_marked_unverified`) | simulation | 0.1.0 | -- | pending |
| `u1` | `ace2` | vendor macro names exist as configured (park, unload prep, purge, wipe) | on-device sequence (see "The on-device sequence" below); no unit run yet | hardware | -- | -- | pending |
| `u1` | `ace` | identification | no phase-3 simulation pairs an ACE driver with the U1 printer profile (`tests/klipper/test_u1_profile.py` covers only tool-command takeover and heater routing) | simulation | 0.1.0 | -- | pending |
| `u1` | `ace` | identification | on-device sequence (see "The on-device sequence" below); no unit run yet | hardware | -- | -- | pending |
| `u1` | `ace` | unit identity across reconnect | no phase-3 simulation pairs an ACE driver with the U1 printer profile (`tests/klipper/test_u1_profile.py` covers only tool-command takeover and heater routing) | simulation | 0.1.0 | -- | pending |
| `u1` | `ace` | unit identity across reconnect | on-device sequence (see "The on-device sequence" below); no unit run yet | hardware | -- | -- | pending |
| `u1` | `ace` | USB serial names the unit, not the cable | no phase-3 simulation pairs an ACE driver with the U1 printer profile (`tests/klipper/test_u1_profile.py` covers only tool-command takeover and heater routing) | simulation | 0.1.0 | -- | pending |
| `u1` | `ace` | USB serial names the unit, not the cable | on-device sequence (see "The on-device sequence" below); no unit run yet | hardware | -- | -- | pending |
| `u1` | `ace` | status polling | no phase-3 simulation pairs an ACE driver with the U1 printer profile (`tests/klipper/test_u1_profile.py` covers only tool-command takeover and heater routing) | simulation | 0.1.0 | -- | pending |
| `u1` | `ace` | status polling | on-device sequence (see "The on-device sequence" below); no unit run yet | hardware | -- | -- | pending |
| `u1` | `ace` | slot insertion/removal | no phase-3 simulation pairs an ACE driver with the U1 printer profile (`tests/klipper/test_u1_profile.py` covers only tool-command takeover and heater routing) | simulation | 0.1.0 | -- | pending |
| `u1` | `ace` | slot insertion/removal | on-device sequence (see "The on-device sequence" below); no unit run yet | hardware | -- | -- | pending |
| `u1` | `ace` | bounded feed | no phase-3 simulation pairs an ACE driver with the U1 printer profile (`tests/klipper/test_u1_profile.py` covers only tool-command takeover and heater routing) | simulation | 0.1.0 | -- | pending |
| `u1` | `ace` | bounded feed | on-device sequence (see "The on-device sequence" below); no unit run yet | hardware | -- | -- | pending |
| `u1` | `ace` | bounded retract | no phase-3 simulation pairs an ACE driver with the U1 printer profile (`tests/klipper/test_u1_profile.py` covers only tool-command takeover and heater routing) | simulation | 0.1.0 | -- | pending |
| `u1` | `ace` | bounded retract | on-device sequence (see "The on-device sequence" below); no unit run yet | hardware | -- | -- | pending |
| `u1` | `ace` | confirmed stop | no phase-3 simulation pairs an ACE driver with the U1 printer profile (`tests/klipper/test_u1_profile.py` covers only tool-command takeover and heater routing) | simulation | 0.1.0 | -- | pending |
| `u1` | `ace` | confirmed stop | on-device sequence (see "The on-device sequence" below); no unit run yet | hardware | -- | -- | pending |
| `u1` | `ace` | uncertain stop on disconnect | no phase-3 simulation pairs an ACE driver with the U1 printer profile (`tests/klipper/test_u1_profile.py` covers only tool-command takeover and heater routing) | simulation | 0.1.0 | -- | pending |
| `u1` | `ace` | uncertain stop on disconnect | on-device sequence (see "The on-device sequence" below); no unit run yet | hardware | -- | -- | pending |
| `u1` | `ace` | feed assist | no phase-3 simulation pairs an ACE driver with the U1 printer profile (`tests/klipper/test_u1_profile.py` covers only tool-command takeover and heater routing) | simulation | 0.1.0 | -- | pending |
| `u1` | `ace` | feed assist | on-device sequence (see "The on-device sequence" below); no unit run yet | hardware | -- | -- | pending |
| `u1` | `ace` | toolhead sensor semantics | phase 4 owns the U1 printer adapter; it registers no motion actions in phase 3 (`tests/klipper/test_u1_profile.py::test_the_u1_adapter_is_marked_unverified`) | simulation | 0.1.0 | -- | pending |
| `u1` | `ace` | toolhead sensor semantics | on-device sequence (see "The on-device sequence" below); no unit run yet | hardware | -- | -- | pending |
| `u1` | `ace` | sensor mode is `event` rather than `sampled` | phase 4 owns the U1 printer adapter; it registers no motion actions in phase 3 (`tests/klipper/test_u1_profile.py::test_the_u1_adapter_is_marked_unverified`) | simulation | 0.1.0 | -- | pending |
| `u1` | `ace` | sensor mode is `event` rather than `sampled` | on-device sequence (see "The on-device sequence" below); no unit run yet | hardware | -- | -- | pending |
| `u1` | `ace` | sensor-guided load | phase 4 owns the U1 printer adapter; it registers no motion actions in phase 3 (`tests/klipper/test_u1_profile.py::test_the_u1_adapter_is_marked_unverified`) | simulation | 0.1.0 | -- | pending |
| `u1` | `ace` | sensor-guided load | on-device sequence (see "The on-device sequence" below); no unit run yet | hardware | -- | -- | pending |
| `u1` | `ace` | same-head swap | phase 4 owns the U1 printer adapter; it registers no motion actions in phase 3 (`tests/klipper/test_u1_profile.py::test_the_u1_adapter_is_marked_unverified`) | simulation | 0.1.0 | -- | pending |
| `u1` | `ace` | same-head swap | on-device sequence (see "The on-device sequence" below); no unit run yet | hardware | -- | -- | pending |
| `u1` | `ace` | cross-head change | phase 4 owns the U1 printer adapter; it registers no motion actions in phase 3 (`tests/klipper/test_u1_profile.py::test_the_u1_adapter_is_marked_unverified`) | simulation | 0.1.0 | -- | pending |
| `u1` | `ace` | cross-head change | on-device sequence (see "The on-device sequence" below); no unit run yet | hardware | -- | -- | pending |
| `u1` | `ace` | already-loaded selection | phase 4 owns the U1 printer adapter; it registers no motion actions in phase 3 (`tests/klipper/test_u1_profile.py::test_the_u1_adapter_is_marked_unverified`) | simulation | 0.1.0 | -- | pending |
| `u1` | `ace` | already-loaded selection | on-device sequence (see "The on-device sequence" below); no unit run yet | hardware | -- | -- | pending |
| `u1` | `ace` | direct-spool head | phase 4 owns the U1 printer adapter; it registers no motion actions in phase 3 (`tests/klipper/test_u1_profile.py::test_the_u1_adapter_is_marked_unverified`) | simulation | 0.1.0 | -- | pending |
| `u1` | `ace` | direct-spool head | on-device sequence (see "The on-device sequence" below); no unit run yet | hardware | -- | -- | pending |
| `u1` | `ace` | different-head preheat | phase 4 owns the U1 printer adapter; it registers no motion actions in phase 3 (`tests/klipper/test_u1_profile.py::test_the_u1_adapter_is_marked_unverified`) | simulation | 0.1.0 | -- | pending |
| `u1` | `ace` | different-head preheat | on-device sequence (see "The on-device sequence" below); no unit run yet | hardware | -- | -- | pending |
| `u1` | `ace` | stock-profile print | phase 4 owns the U1 printer adapter; it registers no motion actions in phase 3 (`tests/klipper/test_u1_profile.py::test_the_u1_adapter_is_marked_unverified`) | simulation | 0.1.0 | -- | pending |
| `u1` | `ace` | stock-profile print | on-device sequence (see "The on-device sequence" below); no unit run yet | hardware | -- | -- | pending |
| `u1` | `ace` | mapped start | phase 4 owns the U1 printer adapter; it registers no motion actions in phase 3 (`tests/klipper/test_u1_profile.py::test_the_u1_adapter_is_marked_unverified`) | simulation | 0.1.0 | -- | pending |
| `u1` | `ace` | mapped start | on-device sequence (see "The on-device sequence" below); no unit run yet | hardware | -- | -- | pending |
| `u1` | `ace` | cancel mid-swap and recover | phase 4 owns the U1 printer adapter; it registers no motion actions in phase 3 (`tests/klipper/test_u1_profile.py::test_the_u1_adapter_is_marked_unverified`) | simulation | 0.1.0 | -- | pending |
| `u1` | `ace` | cancel mid-swap and recover | on-device sequence (see "The on-device sequence" below); no unit run yet | hardware | -- | -- | pending |
| `u1` | `ace` | unplug mid-print | phase 4 owns the U1 printer adapter; it registers no motion actions in phase 3 (`tests/klipper/test_u1_profile.py::test_the_u1_adapter_is_marked_unverified`) | simulation | 0.1.0 | -- | pending |
| `u1` | `ace` | unplug mid-print | on-device sequence (see "The on-device sequence" below); no unit run yet | hardware | -- | -- | pending |
| `u1` | `ace` | vendor macro names exist as configured (park, unload prep, purge, wipe) | phase 4 owns the U1 printer adapter; it registers no motion actions in phase 3 (`tests/klipper/test_u1_profile.py::test_the_u1_adapter_is_marked_unverified`) | simulation | 0.1.0 | -- | pending |
| `u1` | `ace` | vendor macro names exist as configured (park, unload prep, purge, wipe) | on-device sequence (see "The on-device sequence" below); no unit run yet | hardware | -- | -- | pending |

Notes:

1. **openACE version** is the version this evidence was collected against; it is the phase-3 HEAD until
   a release is tagged.
2. **Firmware** is left `--` for every simulation row (a simulation has no firmware) and is filled in on
   the hardware row only after that unit has actually been run, per its reported firmware string.
3. **Sensor semantics (bold row 1 of 2, open item 4).** `toolhead sensor semantics` covers what the
   configured sensor actually observes at the toolhead; it is unverified on real hardware and has its own
   row rather than being folded into `sensor-guided load` so the unknown cannot be signed off implicitly.
   It is qualified PER HEAD: an operator who has checked head `h0`'s sensor on the machine records
   `toolhead_sensor:h0` in `verified_actions`, and that says nothing about `h1`. A head whose sensor is
   not qualified reports `toolhead_sensor=False` and its selections fall back to length-only evidence.
4. **Sensor mode (bold row 2 of 2, open item 4).** `sensor mode is event rather than sampled` covers
   whether openACE receives arrival as a Klipper sensor callback or has to fall back to sampling; both
   paths are simulated, but which one a real ZR-Ultra sensor triggers is unverified.
5. **Identity in two parts (open item 2).** `unit identity across reconnect` covers whether the firmware
   UID follows the physical unit; `USB serial names the unit, not the cable` covers whether the USB
   serial number names the ACE or the modified cable in front of it. Both stay open until the task-5
   hardware step moves cables and units between ports.
6. **Generation-agnostic printer behaviour, and the one exception.** The coordinator and the
   printer-adapter layer are driven through the `Driver` interface (`openace/interfaces/types.py`) and
   never inspect which generation backs a unit; the printer-behaviour capabilities (same-head swap,
   cross-head change, already-loaded selection, direct-spool head, different-head preheat, stock-profile
   print, mapped start, cancel mid-swap and recover, vendor macro names, and both sensor rows) are
   exercised by the same simulated rig regardless of the generation column, so the `ace` (V1) row for
   these capabilities cites the same coverage as the `ace2` row rather than a V1-specific test that does
   not exist. **`unplug mid-print` is the exception**: a V1-specific test does exist
   (`tests/drivers/test_ace1_driver.py::test_a_v1_disconnect_reports_an_uncertain_stop`), because how a
   driver reports an uncertain stop on disconnect is itself driver-level, not just coordinator-level, so
   its `ace` row cites both the coordinator-level and the V1-specific evidence. The generation column
   still matters for the driver/protocol-level capabilities above it, where V1 and ACE 2 speak different
   wire protocols and have separate driver test suites (`tests/drivers/test_ace1_driver.py` vs
   `tests/drivers/test_ace2_driver.py`).
7. **`u1` rows.** Every `u1` capability is pending in both generation columns and both evidence kinds.
   `tests/klipper/test_u1_profile.py` exercises the U1 profile's tool-command takeover and heater-routing
   refusal (phase 2 scope), but no phase-3 test pairs an ACE driver with the U1 printer adapter, because
   the adapter registers no motion actions until phase 4 and is marked `verified: false` for exactly that
   reason (`tests/klipper/test_u1_profile.py::test_the_u1_adapter_is_marked_unverified`).

## Prerequisites audited on the machine (ZR-Ultra, 2026-09-18)

**Round-2 deployment (2026-09-18):** main `6038fc9` deployed over `/home/t13dp/openace`; the five `_OPENACE_ZRU_*` macro sections appended to `printer_data/config/openace.cfg` (backup kept); Klipper PROCESS restarted (pid 1271963 -> 1398785). Re-checked after the restart: unit `ace0` connected and ready with the same UID, `replacement_suspected: false`; all five macros registered; `OPENACE_RECOVER` read the four inlet switches fresh (all absent, heads empty) and asked the head questions; zero tracebacks since the restart. Not configured on the printer yet, by design: `capture_mm`, every `verified_actions` token, `motion_enabled`, wiring, tool map, filament identity.


**Qualification-command deployment (2026-09-18):** main `289768f` deployed over `/home/t13dp/openace`; the appended `_OPENACE_ZRU_*` block in `printer_data/config/openace.cfg` replaced with the current six macros (park now declares `park_x`/`park_y`; `_OPENACE_ZRU_RETRACT` added), backup kept; `[openace_head h0]` carries `capture_mm: 35` (operator-measured 25 mm + 10) and `capture_step_mm: 5`; wiring slot n -> hn, the default map and the slot-0 identity (PLA+, 220 C) are persisted. Klipper PROCESS restarted (pid 1398785 -> 1433365). Re-checked: unit ready with the same UID; `OPENACE_QUALIFY` and all six macros registered; `openace.qualification` reports no open trial; recovery reads the inlet switches fresh; zero tracebacks. Still off, awaiting the operator's rows: `motion_enabled`, every `verified_actions` token.
Every name the zr_ultra adapter uses was checked against the live registry (297 registered commands,
203 objects) before the first load; the same table lives in the round-2 plan
(`docs/superpowers/plans/2026-09-18-openace-phase3-hw-fixes-2.md`, "Live audit"). A missing
prerequisite is a NAMED preflight refusal before anything moves, so this table says what preflight
will find on this unit, not what has been exercised. The facts behind it are in
`docs/research/target-environments.md`, "Motion prerequisites (read 2026-09-18)".

| Name | Used for | On the ZR-Ultra |
|---|---|---|
| `_CHANGE_TOOL`, `PARK_CURRENT_TOOL`, `WIPE_NOZZLE`, `_TIP_SHAPE_RETRACT` | vendor actions | registered macros |
| `SM_UNLOAD_PREP`, `SM_PURGE`, `CLEAN_NOZZLE` | the defaults before this branch | MISSING (D4); replaced by `_OPENACE_ZRU_UNLOAD_PREP`, `_OPENACE_ZRU_PURGE`, `WIPE_NOZZLE` |
| `_OPENACE_ZRU_PARK`, `_OPENACE_ZRU_EXTRUDE`, `_OPENACE_ZRU_PURGE`, `_OPENACE_ZRU_UNLOAD_PREP`, `_OPENACE_ZRU_UNLOAD_CLEAR` | openACE's own macros | shipped in `config/openace-zr_ultra.cfg`; present only once the template is installed, and preflight names each missing one |
| `M104`/`M109` with `rename_existing` -> `M99104`/`M99109` | heater primitive | registered, "Renamed builtin" |
| `SET_FILAMENT_SENSOR`, `UPDATE_DELAYED_GCODE`, `SAVE_GCODE_STATE`, `RESTORE_GCODE_STATE`, `M83`, `G92`, `M400`, `M220` | new macros / sensor quiet | native, registered |
| `M221` | state bracket | VENDOR MACRO (`rename_existing: M99221`); native effect when called without `T` |
| `SDCARD_PRINT_FILE`, `CANCEL_PRINT` | lifecycle wraps | registered, already openACE-wrapped |
| `T0`..`T3` | ownership scan | `gcode_macro`s |
| `toolhead`, `configfile`, `virtual_sdcard`, `print_stats`, `extruder`..`extruder3`, `save_variables`, `webhooks` | lookups | objects |
| `custom_hall` | mount evidence, hall band 3450..6000 | object (`Raw`, `Raw_smooth`, `last_toolhead_position`) |
| `filament_switch_sensor filament0..3`, `docked0..3` | presence (inlet switch), mount evidence (`docked<n>` True = in its dock) | objects |
| `delayed_gcode delayed_pause0..3` | pause cancellation | configured, but NOT in Moonraker's object list (no `get_status`); the adapter checks with `printer.lookup_object`, never the Moonraker list |
| `mmu` | Happy Hare detection in lifecycle | absent, expected |

## Known limitations carried forward from the ledger

These were parked during phase 3's review rounds rather than resolved; they are limitations of this
release, not defects, and stay out of the matrix above because no capability row would make them
disappear:

1. **The publisher's timer is not confirmed to survive `M11` (Klipper's firmware-restart command).**
   Publication resuming after an `M11` that does not also restart the Python process is unverified.
2. **A `usb_path:` binding names a PLACE, and openACE cannot tell one unit in that port from another.**
   The approved location-only fallback (Global Constraint 6) now connects rather than being refused at
   identification, on both generations: an operator who chose it has already said the unit exposes no
   serial number, and refusing it left the documented fallback unusable. What openACE gives up is real
   and is reported rather than hidden -- `identity_distinguishable` is `false` in `OPENACE_STATUS` and
   the unit's `action` says a different unit plugged into that port would satisfy the same binding and
   go unnoticed. A `usb_serial:` binding keeps every strict check
   (`tests/klipper/test_review_signoff.py::test_a_serial_bound_unit_whose_serial_is_missing_is_still_
   refused`).

Three limitations carried here through phase 3's review rounds were resolved by the final-review fix
round and are no longer limitations of this release:

* **R35(a), the id allocator's lifetime across a reconnect.** One allocator per unit, built once and
  handed to every session that unit opens, so an id is issued once across reconnects and renewals too.
  Pinned by `tests/klipper/test_full_extra.py::test_the_id_allocator_survives_the_reopen_an_accept_
  performs` and `tests/transport/test_session_pty.py::test_the_id_allocator_belongs_to_the_unit_not_to_
  a_session`.
* **Sensor modes in `OPENACE_STATUS`.** `devices.sensors.modes` reports `event`, `sampled` or `none` per
  head, and `devices.sensors.action` says what to do when any head is sampled
  (`tests/klipper/test_full_extra.py::test_status_says_whether_arrival_is_event_driven_or_sampled`).
* **Per-head sensor qualification.** The token is now `toolhead_sensor:<head>`, one per head, so
  verifying one head's sensor no longer vouches for another's
  (`tests/klipper/test_zr_ultra_printer.py::test_one_heads_sensor_verification_does_not_qualify_another
  _heads`).

## Open items this document does not resolve

The following are carried from the plan's own open-items list (`docs/superpowers/plans/
2026-09-16-openace-phase3-drivers.md`) because they gate what a hardware row in this matrix can claim,
not because this document is where they get decided:

1. An independently written ACE 2 emulator is still owed; until one exists or hardware captures do, ACE 2
   protocol evidence is the phase-1 byte fixtures alone.
2. The ACE 2's identity story (item 5 above) is unverified in both directions.
3. No ACE V1 hardware exists for this project.
4. The ZR-Ultra's sensor semantics are unverified on hardware (items 3 and 4 above). The four macro
   names were audited on the machine on 2026-09-18 (D4/D5: the phase-3 defaults did not exist, and the
   park default unlocked the tool); the defaults now name macros that exist, but running them is still a
   pending hardware row.
5. Motion timing constants are multiACE's U1 defaults, not measured device behaviour, on either unit.
6. **Stock `CANCEL_PRINT` cannot interrupt a tool change -- pending the user's decision** (see the plan's
   open items). `openace/abort` is a real interrupt; whether Moonraker, Orca and the touchscreen get
   pointed at it is a release decision, not an engineering one, and this document does not make it.
7. `third_party/aceresearch/` must be vendored (phase 3 task 3) before the three upstream-baseline tests
   run; `make test` now requires them rather than skipping on their absence (`OPENACE_REQUIRE_UPSTREAM_
   EMULATOR=1`), so a missing vendor checkout fails the gate instead of silently passing.

## D8 / D9 and buffer-assist follow-up (operator reports 2026-09-18)

The original unassisted first load failed (D9): no nozzle flow despite a loaded record. That
record was forgotten and the path cleared under supervision. The follow-up results below are the
operator/Claude reports from **2026-09-18, main b35d623, Klipper PID 1481892**, ACE2 ace0 firmware
V1.1.31, h0 / slot 0 / PLA+ at 220 C. Trial 4 repeated begin, five advances and the capture pair
before assist testing. The assisted 100 mm pull qualifies that length on this setup; it does not
retroactively pass the failed unassisted SELECT or the still-unrun full swap.

| Printer / generation | Capability or defect | Evidence / required check | Result |
| --- | --- | --- | --- |
| ZR-Ultra / ACE2 | D8 active-head authority after restart | Operator observed Klipper active extruder default to `extruder` despite another mounted head. Mount guard refused; vendor T for the actually mounted head reconciled it. D11 follow-up: vendor startup after RESTART and/or G28 also re-mounts T0 and resets saved current_extruder to 0, per operator report. The exact trigger is not isolated; saved current_extruder alone is therefore not a reliable fix. Follow the restart procedure below | OPEN; adapter authority fix separately reviewed |
| ZR-Ultra / ACE2 | D9 wrong loaded record / idle ACE blocks pulling | Original unassisted 100 mm push skipped with no nozzle flow. FORGET followed by supervised clearing; assisted pull below produced flow | Found; assisted load_mm=100 qualified; normal SELECT rerun pending |
| ZR-Ultra / ACE2 | assisted idle 60 s | Trial 4: ACE pushed once, then held full buffer extension; slot reported assisting throughout; no continuing creep reported | PASSED ace0:0, 2026-09-18 |
| ZR-Ultra / ACE2 | assisted 100 mm pull | Trial 4, assist_pull MM=100 (16 s): actual nozzle extrusion, buffer refilled as needed, no clicking; PLA+ at 220 C | PASSED h0; load_mm 100 qualified |
| ZR-Ultra / ACE2 | USB loss during assist | openACE reported unit disconnected while trial still displayed assisting. Operator then commanded a raw 20 mm extrusion: buffer did not refill; observed assist stopped with USB loss, no runaway. Operator accepted outcome with pause-print-on-ACE-disconnect policy | PASSED observed ace0 / V1.1.31 outcome; no universal disconnect guarantee |
| ZR-Ultra / ACE2 | recover after USB loss | Replug, assist_end / stop / abort / recover closed trial cleanly; operator confirmed filament at nozzle and h0 recorded loaded. No automatic motion restart reported | PASSED trial exit / operator assessment |
| ZR-Ultra / ACE2 | normal persistent assist policy | Active loaded head: retain while idle/paused/print complete; stop before unload/select-away; restart on return; cancel/abort/shutdown stop | Select-away/return ownership PASSED h0/h1 below; idle/paused/print-complete and unload checks still pending |
| ZR-Ultra / ACE2 | supervised clearing of unknown inlet-present path | Two separately authorized 40 mm clears: first inlet still present, second clear. Operator manually parked and heated first. Clear retains these explicit prerequisites; unlike begin, it never selects, parks or heats | PASSED bounded attempts; not a measured path length |

Trials 1–2 closed via recovery. One long edge feed stopped at the ACE's remembered path length short
of the inlet; another feed reached the switch. That observation does not authorize automatic retries.
Restart also loses homing and loaded-state verification; re-establish prerequisites explicitly.

### Supervised procedure (results above; preserve prerequisites on repeat)

Deploy the code and the current template macro block, including `_OPENACE_ZRU_ASSIST_PULL`, then
PROCESS restart and verify PID/revision. `assist_mode: buffer` is an ACE2 unit opt-in; it does not
set `assist_device_bounded` or `stop_survives_disconnect`. Keep the production
`assist_buffer:ace0:0` token absent until the device rows and USB-loss outcome are accepted.
The operator accepted this source on 2026-09-18 and requested the token. Buffer regulation remains
neither a length bound nor a portable disconnect-stop guarantee; capability flags are unchanged.
The requested pause-on-disconnect policy still needs its active-print hardware row; this idle trial
does not demonstrate a print pause. Select-away/return assist ownership passed on h0/h1 below; paused/print-complete retention and unload remain pending.

1. FORGET today's incorrect h0 record. To use the new clearing path, the operator establishes h0
   mounted, homed/purge position and the frozen identity temperature (220 C). Then
   `OPENACE_QUALIFY UNIT=ace0 SLOT=0 STAGE=clear CONFIRM=1 MM=40` explicitly authorizes up to 40 mm
   of extruder retract, followed by the configured bounded ACE retract. It never repositions or
   reheats an uncertain path. Record the fresh inlet result and downstream assessment separately;
   `TRIAL=<reported> STAGE=resolve CONFIRM=1 RESULT=clear` requires a fresh clear inlet and the
   operator's assessment. Unknown/failure uses stop/abort/recovery; no automatic empty inference.
2. Use **two separate trials per newly qualified head**: close the capture trial via its stop /
   cleanup / resolve (or abort / recover) exits, record `capture:<head>:<step>` in config, reload,
   and follow the restart procedure below. From verified empty, begin a NEW trial and repeat
   supervised begin/advance/pair to establish the nip. `assist_begin` requires that head's capture
   token already loaded into configuration; it cannot extend the initial tokenless capture trial. At `paired`, issue `TRIAL=<n> STAGE=assist_begin` and observe
   for 60 s with no extruder command. The head stays UNKNOWN and resources remain held.
3. `TRIAL=<n> STAGE=assist_pull MM=100`: observed temperature, mount, park and session are rechecked;
   record buffer and nozzle behaviour. Pull distance is separate from capture accounting.
4. `TRIAL=<n> STAGE=assist_end` confirms off, restores sensor scope and leaves a stopped trial.
   Automatic capture cleanup is refused after any assist trial: 40 mm is not a hotend-unload recipe.
   Abort/recover closes the trial after its obligations are resolved, with operator assessment and
   physical clearing as needed. Test USB loss in a separately supervised trial and record what the
   device actually does before production qualification. Never infer a disconnect stop from buffer
   regulation or simulator results.
5. Only after operator acceptance, add the per-source production token and re-run the failed nozzle
   loading row. Software has no nozzle-flow/stall sensor; the token records evidence, not detection.


## h1 qualification, cross-head selection, and D10–D12 (2026-09-18)

Evidence: operator/Claude report following the macro-loader deployment correction. The exact
running code revision/PID and trial numbers were not supplied with this report; `d06025e` is the
repository baseline for recording it, not an asserted printer revision. ACE2 ace0 / V1.1.31,
h1 wired to slot 1, configured PLA+ / 220 C, capture_mm 35 / capture_step_mm 5.
These results qualify only the named head/source/capabilities; h2/h3 remain unqualified.

| Capability or defect | Observed evidence | Result / remaining work |
| --- | --- | --- |
| h1 capture | Buffer extended during ACE half, feeder stopped, extruder half taken; operator recorded `capture:h1:5` | PASSED h1, 5 mm commanded step |
| h1 buffer assist idle / pull | Idle hold, then 100 mm assisted pull produced nozzle extrusion with buffer refilling; operator recorded `assist_buffer:ace0:1` | PASSED source ace0:1; assisted 100 mm nozzle delivery qualified; idle duration not supplied |
| h1 loaded assessment | Operator confirmed filament at nozzle and h1 recorded loaded | PASSED operator-confirmed state; not an automated fresh-load SELECT test |
| Already-loaded cross-head selection | `OPENACE_SELECT TOOL=1` completed in 26 s; pure tool change with h1 already loaded, no filament motion. `TOOL=0` return completed in 29 s | PASSED h0 -> h1 -> h0; zero tracebacks reported; no same-head swap/unload exercised |
| Assist ownership on select-away / return | Ownership followed active head; after return slot 0 assisting and slot 1 idle | PASSED on these two sources; does not qualify print pause on disconnect |
| D10 temperature revalidation refusal mid-pair | h1 overshot to 226–227 C at target 220 with ready_band_c 2 between the confirmed ACE half and extruder submission; trial became stopped. Operator set ready_band_c 5 (reported swings 217–225 C); PID tune suggested | OPEN usability issue; no retry semantics changed here. Band 5 is a machine setting, not a new project default or a waiver for 226–227 C |
| D11 restart / homing head authority | Vendor startup after RESTART and/or G28 re-mounts T0 and resets saved current_extruder to 0. Operator must reconcile with vendor T<n> before openACE work after reload; recovery verification and homing are lost | OPEN vendor-authority issue; workaround below. Trigger not isolated; do not trust saved index alone |
| D12 docked-head temperature | After SELECT TOOL=0, departed h1 remained at 220 C in its dock | Operator chose configured standby_temp (default 0) outside prints, slicer ownership during prints; implementation and pending hardware recheck below |

### D10 retry boundary — proposed follow-up, not implemented

A refusal **before any motion in the invocation** could preserve the previous stage only after
proving no submission, no abort, no unresolved ACE stop or printer-motion uncertainty and preserving
the trial's reservations/sensor scope. That does not cover the observed failure: its ACE half
already completed. Returning to `positioned` and retrying `pair` would push a second ACE half.
A safe retry for that case needs an explicit pending-extruder-half state: retain the completed ACE
length, accept only the matching remainder, revalidate all guards before the extruder submission,
and never repeat the ACE half. It needs its own stop/abort/recovery and stale-command tests and
cross-review. Until then, preserve the current stopped-trial exits; do not retry by resetting state,
bypass readiness or grant tokens to escape a refusal.

### Restart / reload procedure (D8 + D11)

1. Close any trial before changing tokens/config. Code deployment needs a PROCESS restart and PID
   check; a config-only reload still invalidates loaded-state verification and homing.
2. With the operator present, re-establish homing as required, observe which head is actually mounted
   after startup/homing, and run the vendor `T<n>` for that mounted head before openACE work. This
   is a physical command, not a harmless status refresh. Recheck mounted evidence afterwards.
   Do not assume saved current_extruder survives vendor startup/homing unchanged.
3. Run `OPENACE_RECOVER` for fresh inlet observations. For each physically loaded head, assess the
   source and nozzle state, then use the head/destination-bound `CONFIRM=1` recovery path. A present
   inlet alone cannot establish filament identity or nozzle loading. Empty heads use fresh qualified
   inlet evidence; ambiguities remain unknown. Do not automatically re-confirm old records.
4. For a new assist trial, begin again from verified empty with the capture token now configured.
   For a loaded-head select check, first restore its loaded record via the explicit assessment above.

Verified loaded state is deliberately **not persisted as verified across restart**: hardware may
have moved while software was down, and this printer resets head-selection state. Persisting a
candidate for later reconciliation would be separate design work, not a substitute for fresh evidence.
D12's subsequent operator decision and software change are recorded in the follow-up below.


## First two-tool print and D12/D13 follow-up (2026-09-18)

Operator/Claude report: printer code `3a00d12` plus config-loader fixes, reported runtime equivalent
to main `2bf6336`. File `2squares_PLA_5m39s.gcode`, 8 T0 + 8 T1 commands,
`START_PRINT INITIAL_TOOL=0`, `M109 S220 T0`. `own_tool_commands: true` forced ownership;
four vendor `_CHANGE_TOOL` macros recognized; heater routing routed, no conflicts or declined
commands. Started through Moonraker with the default map frozen, both heads already loaded.

| Check | Evidence | Result |
| --- | --- | --- |
| Step 10: default-mapped print through openACE T ownership | All 16 T commands became approximately 12 s selections, pure tool changes; assist moved to the destination slot within 2 s and prior slot went idle. Operator observed buffer refill on both heads | PASSED two-tool print; no fresh load, unload, same-head swap or explicit override exercised |
| Errors | Zero openACE errors. Only reported traceback was Klipper `_respond_raw` EAGAIN at startup, attributed by the reporter to Klipper | PASSED openACE error check; does not claim all printer errors absent |
| Assist after completion | Active loaded h1 remained assisted after print end | PASSED post-print retention on h1 |
| Vendor touchscreen start | Screen refused with “Busy, please retry” while Klipper/Moonraker were idle; vendor current_extruder was 99 after PID tuning. Moonraker start succeeded | OPEN vendor/UI issue; correlation recorded, root cause not established |
| D13 lifecycle | Vendor ended in print_stats standby rather than complete; job remained established/default_frozen | FOUND on device; software now treats standby as terminal outside start transactions. Hardware recheck pending |
| D12 idle standby | Operator decision: outside a print, successful cross-head selection sets only the departed head to configured standby_temp, default 0; during printing leave that head's temperature to the slicer | Implemented in post-print worktree; hardware acceptance pending |

D13 regression checks cover direct reconciliation and polling after standby, and vendor reset to
standby inside a yielding start transaction without erasing the new map. Completion clears job
mapping/expectations through the existing clear/sync path; it does not stop loaded-head assist.

D12: `[openace] standby_temp: 0` disables the departed heater after a successful idle cross-head
selection; a finite nonnegative operator setting requests warm standby. Klipper's verified physical
heater handler enforces heater limits. Same-head/alias selection, failed selection, unknown previous
head, shutdown, and selections begun in a print do not apply standby. Lifecycle is checked again
following selection so a newly detected print also suppresses it. No vendor/logical heater mapping
is applied twice. An unavailable primitive is reported without an unverified fallback; a heater
error explicitly says selection succeeded but standby failed. This is not an end-of-print cooldown:
the active head is unchanged, and Klipper idle timeout remains responsible for later idle shutdown.

### D14 assist reservation and new slot-3 path (operator report)

Persistent owner `buffer-53` on ace0 for active loaded h1 holds a unit reservation. Wiring/map
edits (`OPENACE_UNMAP_TOOL`, `MAP_DEFAULT`) refused as an operation in progress; there is no dedicated
operator assist-off command, and the operator used RESTART to edit. D14 is OPEN, no code change here.
Preferred follow-up: explicit `OPENACE_ASSIST_OFF` with confirmed stop, retaining unresolved-stop
obligations on failure, preserving loaded identity and making assist-off status visible. Selections
must re-enable qualified assist before any further extrusion. Define print/qualification guards and
re-enable behavior before implementation; do not infer that stopping assist makes every edit safe.
Narrowing the unit reservation to a slot is a separate transport/device-concurrency review, not a
trivial edit-guard bypass.

New physical wiring reported: ace0:3 feeds h0's existing hub alongside ace0:0. Slot 0 is green PLA+;
slot 3 is blue Polymaker matte PLA, 220 C. This enables a future same-head swap test; it is not a
passed swap row. Requires qualified unload preparation and slot-3 assist authorization.
Slots 0/1 provide unit-mechanism evidence but do not constitute a performed slot-3/path trial.
Agreed supervised procedure: since h0 is loaded from slot 0, an empty-head assist trial cannot run
first. The planned slot-3 token is explicitly labeled “operator-accepted extrapolation from
ace0:0/ace0:1 (same unit and buffer).” The load half of the supervised same-head swap is the slot-3
hub-path check, with nozzle/buffer observation by the operator; withdraw that token if loading fails.
The actual outcome must be recorded separately when reported. Existing unit-wide USB-loss evidence
may be referenced without claiming it was rerun. No passed slot-3 hardware row is asserted here.

## D15 blocked same-head swap and reverse-feed qualification (2026-09-18)

Operator/Claude report on deployed b17183d: `OPENACE_SELECT TOOL=1` on h0, ace0:0 green PLA+
to ace0:3 blue matte PLA, ran 84 s then refused at feed: inlet already triggered with no known
filament. Slot-0 assist had been stopped before unload. Vendor tip-shaping temperature reached
250 C for PLA; nominal tip shaping, an 88 mm nip-clear retract and a bounded 900 mm ACE retract
were commanded. Inlet remained present; operator reported green filament still in T0 and no apparent
ACE pull. MOTION_DONE is not evidence of filament travel; the precise failed physical step is unknown.

| Check | Result |
| --- | --- |
| Vendor full tip-shaping unload-temperature path | PASSED 250 C setting/wait behavior; actual waveform travel and nip clearance NOT qualified |
| Same-head unload / inlet clearance | FAILED D15; head remains unknown, no loaded confirmation |
| Slot-3 load half / hub-path assist check | NOT RUN: correctly refused before new feed. Slot-3 token remains extrapolation, not a passed source check |
| Reverse compliance and explicit clearing stages | Implemented for supervised qualification in reverse-feed worktree; hardware PENDING |

Use `docs/superpowers/plans/2026-09-18-openace-reverse-feed.md` for prerequisites and exits.
With the operator establishing correct mount, homing, purge position and approved temperature:
`OPENACE_QUALIFY STAGE=unload_begin UNIT=ace0 SLOT=0 TEMP=250 LIMIT=145 CONFIRM=1` opens from
unknown + qualified inlet-present. TEMP is separate from the configured 220 C filament identity.
No automatic select/park/heat or tip shaping occurs. Start `STAGE=unload_pair TRIAL=<id> MM=1`;
observe each extruder/ACE half before authorizing another pair (up to min(capture_step_mm,5)).
Each successful ACE half has ONE confirmed stop. Motor totals count submitted uncertainty and take
no nominal tip-shaping credit. On skipping, excessive tension, unavailable inlet or LIMIT with inlet
still present, stop/abort. At clear inlet, cease pairs but retain reverse_ready for unload_finish;
STAGE=stop cancels continuation and instead requires abort/recovery.
When inlet is clear AND the operator assesses the tip clear of the gears,
`STAGE=unload_finish TRIAL=<id> CONFIRM=1` allows the bounded ACE return; then use existing resolve
with fresh inlet and downstream assessment. No command asserts physical slot arrival from completion.
Failures retain trial reservations/uncertainty and use stop/abort/recovery; no partial-pair retry.
No automatic unload change, D10 resume, D14 assist-off or new qualification token is implemented here.

## D16 rollback endpoint and additional ACE-only retract (2026-09-18)

Reported on 7996f80 / PID 1721789: reverse trial 1 on h0/ace0:0 at TEMP=220 LIMIT=145 used
3 x 1 mm then 6 x 5 mm pairs. At 33 mm per motor the inlet cleared; operator observed the
extruder retract without skipping and ACE take-up after each half-step. Reverse compliance PASSED.
`unload_finish` then commanded 900 mm (21 s), inlet stayed clear, but green filament remained in
h0's hub, obstructing slot 3. Hub clearance FAILED D16; no slot-3 load pass. The operator attributes
this to the ACE's remembered rollback endpoint; that mechanism is not independently verified.

Trial 1 was intentionally left cleaned/reserved. Deployment drops it: historical commanded totals
are ext 33 / ACE 33 + finish 900, NOT measured tube travel. Recovery may mark the head empty from
the clear inlet while the hub remains occupied. After recovery, explicitly
`OPENACE_RECOVER HEAD=h0 FORGET=1`, then enter with the operator's known-source/hub-occupancy assessment:
`OPENACE_QUALIFY STAGE=unload_begin UNIT=ace0 SLOT=0 TEMP=220 LIMIT=145 ACE_LIMIT=1000 CONFIRM=1`.
All existing mount/park/temperature prerequisites still apply; no entry motion/heating. Clear qualified
inlet lands in cleaned. ACE_LIMIT defaults to 200, allowed 1..1000; it is frozen and separate from
pair LIMIT and historical finish travel. It cannot be changed mid-trial or automatically rolled over.

`OPENACE_QUALIFY STAGE=unload_more TRIAL=<new id> MM=5` commands ONE ACE-only retract plus confirmed
stop. Observe actual motion first; a repeated rollback might do nothing. Only authorize another
explicit command if the operator sees useful progress; MM is 1..200 and fits remaining ACE_LIMIT.
Submitted uncertain attempts count, definite non-submission does not. Fresh clear inlet is required
before and after; present/unavailable afterward stops the trial and retains resources/budget.
Head remains unknown until existing resolve/operator assessment, including shared hub/tube clearance.
No distance or MOTION_DONE response proves slot arrival. Hardware verification of this stage PENDING.

Additional hub-sensor evidence: operator reports path_0..3 switch objects and per-source tube location;
all read present, including path_2 despite an empty slot 2. Mapping/polarity/retained filament remains
unverified. Sensor-seeking retract + measured clearance margin is a proposed extension in the D16 plan,
not implemented or qualified by this manual-fallback patch. No source sensor token is granted here.


Path-sensor follow-up (operator/Claude, 2026-09-18): path_0..3 were observed for 75 seconds while
the operator repeatedly inserted and removed filament at side inlet 0. All four remained present.
The cause (bypassed switches versus non-reporting signals) is unresolved; these readings are NOT
usable evidence on this machine. No source path-sensor implementation/token/automatic termination
is enabled. The documented extension remains unqualified design only.

Agreed deployment procedure: process restart drops trial 1; OPENACE_RECOVER, then
OPENACE_RECOVER HEAD=h0 FORGET=1; unload_begin on the clear inlet with CONFIRM=1 and ACE_LIMIT=1000
(and the operator-established mount/park/TEMP prerequisites). Operator authorizes individual
unload_more MM=50 commands while watching the hub, stopping if no useful movement or budget exhausted.
Resolve clear only after their observation that filament is back at the slot and the shared path is
unobstructed, with the fresh clear inlet corroborating the head-side assessment. This is the next
procedure, not a passed hardware row; no loop or automatic budget extension.

### Post-D16 swap and next-round contracts (operator report, 2026-09-18)

On ab7ccae / PID 1733176, h0's green source ace0:0 was cleared with the supervised reverse path:
FORGET, clear-inlet unload_begin (ACE_LIMIT=1000), unload_more 50 mm (movement observed, approximately
180 mm still needed), then D17: the printer's 600 s idle_timeout set the heater target to zero and
thermal revalidation stopped trial 1. Abort/recover/FORGET/reheat and trial 2's explicit 200 mm
unload_more let the operator judge the shared hub clear. Resolve recorded empty USER_CONFIRMED.
These commanded lengths are not a measured inlet-edge-to-hub distance.

Automatic load of ace0:3 first stopped short of the inlet (third observed first-feed occurrence,
D18). Recovery observed h0 empty; the second OPENACE_SELECT TOOL=1 loaded Polymaker blue to h0 in
41 s, BOTH evidence, verified, with slot 3 assisting. The operator subsequently confirmed blue
Polymaker extrusion at the h0 nozzle during the load push. **Same-head swap PASSED end to end as
manual reverse unload + automatic load + nozzle colour confirmation.** It is not yet a passed fully
automatic unload/swap. Slot 3's assist now has direct supervised buffer/load evidence, not only the
earlier operator-accepted extrapolation.

| Contract | Hardware evidence / remaining qualification |
| --- | --- |
| D17 ACE-only thermal independence | Idle-timeout refusal reproduced above; corrected software needs next-session recheck with heater target zero. Extruder moves must still refuse cold. |
| D18 bounded edge continuation | Three first-feed stop observations; firmware explanation remains unproven. New one-continuation behavior needs supervised first-feed/second-edge check, no fault retries. |
| D10 pending extruder resume | Software tests only; supervised overshoot/resume must show no duplicate ACE push. |
| D14 assist-off | Software tests only; confirm idle slot, released assist lease, unchanged load record, then same-loaded select re-enables assist. |
| h0 PLA tip shaping | Prior failed swap ran the operator's full `_TIP_SHAPE_RETRACT MATERIAL=PLA+` through openACE at its vendor 250 C unload target, assist stopped, operator watching; it executed cleanly. The subsequent long clearing retract failed (D15). The operator may record `tip_shape:h0:pla` from that existing observation; no mandatory repeat of that row. |
| h0 reverse pairing | Prior trial observed compliance at 3 x 1 mm + 6 x 5 mm; inlet clear at 33 mm. Operator may use this evidence for `unload_reverse:h0:5`; software never writes the token. |
| Source path clearance | Still UNQUALIFIED. Measure/qualify each source's `path_clear_mm` from the toolhead inlet-clear edge, including repeated bounded command behavior at the remembered endpoint. Manual totals do not supply this distance. `path_clear:<unit>:<slot>` records the qualified recipe, not slot arrival detection. |
| Fully automatic unload/swap | PENDING independent of the successful manual-unload/automatic-load row. Missing source recipe/tokens must refuse before heating or moving. |

Path_0..3 remain unusable evidence after the earlier 75 s insertion/removal observation with all
four stuck present. No path-sensor implementation or qualification was added. During automatic
clearance a fresh clear inlet plus completion of the explicitly qualified source recipe permits
empty state; status calls it a commanded recipe and never claims measured slot arrival. If firmware
short-stops make clearance nonrepeatable, keep the source unqualified and use supervised D16.


## Rollback assist and stop-race qualification (next operator session)

Design: [approved rollback-assist plan](../superpowers/plans/2026-09-18-openace-rollback-assist.md).
Source: [pinned firmware review](../research/ace2-firmware-assist-review.md). The new source's
V1.1.31 observations motivate these checks; they do not qualify our printer, cable or unit. The original rows below describe required evidence; the subsequent dated update records
the scoped stop-race pass. Remaining cases are **PENDING hardware acceptance**. Earlier feed-assist and reverse-pair results remain valid
only for their recorded procedures; none grants rollback-assist qualification.

Complete the stop rows first, with the operator present and an agreed way to interrupt motion.
Record the deployed revision, process ID, unit UID/firmware, source, strand restraint, timestamps,
raw slot states, submitted commands, observed physical motion and retained recovery obligations.
A submitted/written/accepted stop is not confirmed stopped. The initial 300 ms setup guard and
multiple fresh idle observations are software qualification parameters, not a proven firmware bound.
An immediate safety/sensor stop must still be sent; the guard governs follow-up and confirmation,
not permission to delay that stop. Never clear uncertainty from one early idle sample.

| ZR-Ultra × ACE 2 capability / case | Hardware acceptance evidence required | Status |
| --- | --- | --- |
| Recent-start stop: ACK before actual motion | Supervise stops near start; record start delivery, immediate stop, any follow-up stop, fresh ready observations and actual cessation. No delayed motion may be silently treated as completed. | PENDING |
| Recent-start stop: motor setup race | Repeat at different startup offsets; an early ready sample must not release ownership before the stop protocol completes. Unexpected motion retains/faults the source and requires recovery. | PENDING |
| Sensor edge / abort during setup guard | Immediate stop still reaches the wire; confirmation remains guarded. No extra commanded motion after cancellation; report physical stopping separately. | PENDING |
| Shutdown during start/stop | Shutdown remains bounded and reactor-responsive. Record written/failed/timed-out separately from physical stop confirmation; uncertain motion is retained for recovery. | PENDING |
| Reverse assist with strand held in nip, idle | First establish the strand is restrained by the gears. Observe take-up/hold without a free strand; stop and confirm. No inferred finite movement bound. | PENDING |
| Reverse assist, bounded extruder retract | First 1 mm, then operator-authorized steps no larger than the qualified limit (at most 5 mm). Observe reverse compliance, no skipping, take-up and the stop after each stage. | PENDING |
| Reverse assist at inlet-clear / nip release | Observe the fresh inlet-clear edge, actual strand behavior as it leaves restraint, extruder barrier and confirmed assist-off. Record hub position; never infer slot arrival. | PENDING |
| Reverse assist abort / shutdown / USB loss | Record physical behavior and slot state separately for each case. Disconnect must not resume motion on reconnect; interrupted state requires recovery. Existing feed-assist USB evidence is not a reverse-assist guarantee. | PENDING |
| Opposite-direction and conflicting operation refusal | No forward extrusion/feed or second owner while rollback assist is armed; direction change requires confirmed off before a new start. | PENDING |
| Extended feed-assist idle / 0x83 | Observe several minutes with raw slot states and buffer behavior. Prior 60 s idle was successful; reconcile the source's 0x83 warning on this hardware. Keep the operator's whenever-loaded policy unless they choose a change. | PENDING |
| Automatic rollback-assist unload | After the preceding rows, record the explicit per-source token and mode. Tip shaping runs assist-off; monotonic reverse follows; fresh inlet-clear plus confirmed off precedes bounded path clearance. No automatic switch to pairs on failure. | PENDING |

Only the operator records `rollback_assist:<unit>:<slot>` after the required source-specific rows.
Protocol support and software tests do not grant that token. Pairs remain the explicit default and
retain their own qualification requirements. Do not authorize rollback-assist motion until the
new stop behavior is accepted on the actual hardware.

### Path-distance calibration boundary

At the rollback-assist round, the proposed collision-based `measure_path` stages were
**not implemented**. The later inlet-reference supervised design and its pending rows
are recorded below and in the measurement worksheet (removed with the measurement tool, AUD-04). A physical
datum after source A is cleared and source B's buffer relaxes has not been established or reviewed;
commanded travel from a compressed buffer cannot establish hub-to-inlet distance. The two-source
reservation/continuation model also needs its separate cross-review before any calibration motion
command is added. No estimate, configuration or qualification token is written automatically.

Use [direct physical path measurement and validation](path-clearance-measurement.md) instead. Its
worksheet distinguishes geometry, uncertainty, configured distance and the supervised result for
each source. Measurement alone does not qualify firmware rollback behavior or a shared merger path.

## ACE 2 read-only motion telemetry (systematic qualification pending)

Use the [marked-filament telemetry worksheet](motion-telemetry.md) after the stop-race hardware row.
The reference is the pinned firmware source linked there; simulation is not physical qualification.
No calibration algorithm, automatic collision probe or SET_FEED_CHECK change is included. Per-slot
status captures firmware-reported signed `steps`, `length` and `decoder` with validity, units and
move/session provenance before another same-slot start can reset the counters. A diagnostic read
uses at most 0.5 s within the existing deadline; immediate safety stops never wait for it.

| ZR-Ultra × ACE 2 telemetry case | Hardware evidence required | Status |
| --- | --- | --- |
| Marked free travel, feed and rollback | Physical datum, raw siblings, sign/reset behavior, repeats and measurement error; commanded length kept separate. | PENDING |
| Buffer take-up | Buffer and tip observations against motor/encoder values; no assumption that encoder displacement equals hub-tip displacement. | PENDING |
| Operator-observed obstruction | Separately authorized short finite move; independent physical observation, no deliberate repeated slip, no inferred hub blocked/clear. | PENDING |
| Completion/stop attribution | Capture before next-move reset, whether STOP changes counters, request/receipt times and stale-session behavior. | PENDING |
| Assist-stop observation | Qualified assist only; firmware counter sample at confirmed stop, no whole-session displacement or finite-bound claim. | PENDING |

The only telemetry classifications are `motion_observed`, `insufficient_movement` and `indeterminate`.
They neither authorize coordinator actions nor establish a stop, loaded identity or hub clearance.
The physical path-clearance worksheet remains the fallback. The systematic worksheet rows
above remain pending; incidental live samples are recorded below separately.


## 2026-09-18 — stop-race pass, live telemetry and D19

Operator-session report, deployed **07b276d**, process **1800660** at deployment; ZR-Ultra
with ACE 2 ace0 (firmware V1.1.31). The observations below were relayed by the agent running
the live session; software tests and the forthcoming measurement implementation do not
supply additional hardware evidence.

**Recent-start abort row PASSED for the three observed cases.** On slot 2 into the empty
h2 path, the operator/agent sent `openace/abort` through `klippy.sock` at 8, 108 and 309 ms
after the slot reported `feeding`. The operator observed approximately 5 mm travel each
time, slot idle within 0.5 s, and no restart. Abort/recover closed the trials. The operator
recorded `stop_race:ace0`. These offsets are relative to observed status, not measured
firmware setup entry; they do not establish a universal stopping-distance/time bound or
qualify every sensor-arrival envelope. Shutdown/restart remains a separate row.

| Live telemetry sample | Reported result | Scope |
| --- | --- | --- |
| 309 ms abort | decoder 5 mm, motor length 4 mm; `motion_observed` | Incidental sample during the accepted abort row, not marked-filament odometry qualification. |
| 8 ms abort | 12 motor steps, 0 mm; `insufficient_movement` | Preserve the counter/sample distinction; neither empty path nor hub location inferred. |
| Green slot-0 probe after blue withdrawal | motor length 195 mm, decoder 1 mm; `indeterminate`; no inlet arrival within the 200 mm edge-feed budget | Operator observed the buffer take the push and feeder slip. Motor/encoder disagreement is observational obstruction evidence, not proof of where obstruction occurred or that the merger was reached. |

The green probe followed blue's 66 mm of coordinated reverse pairs, a 900 mm commanded
finish and 100 mm additional rollback. Those are command totals, not measured blue tip
position or a calibrated inlet-to-hub distance. No sensor arrival means an unsuccessful
probe; it must not automatically become a negative hub-clearance boundary. A complete
marked-filament session must still establish reset behavior, sign, repeatability, buffer
contribution and measurement error. SET_FEED_CHECK remains untouched.

**D19 — unresolved stop admitted at trial entry (found; live recheck pending).** A config
RESTART after the abort row logged `ace0:shutdown_stop:0:followup=timed out`. The next
`unload_begin` was accepted, as was a 1 mm reverse pair; the second pair refused with
"ACE reverse stop unconfirmed; an earlier stop on ace0 is still unconfirmed". Recovery
cleared the obligation. The delivery timeout, retained stop obligation and late admission
refusal are distinct observations; the causal hardware reason for the follow-up timeout
is not yet established. The implementation must refuse begin and every motion stage when
any involved unit has unresolved stop obligations. It must neither erase obligations nor
extend the shutdown budget solely to conceal a timeout.

| Case | Acceptance status |
| --- | --- |
| Three recent-start aborts on ace0:2 / h2 | PASSED, scoped observations above; token recorded by operator. |
| Shutdown/restart follow-up timing | D19 observed; timing diagnosis and supervised recheck PENDING. |
| D19 trial-entry and per-stage refusal | Software regression required before measurement; hardware recheck PENDING. |
| Systematic marked-filament telemetry | PENDING; incidental samples above are not a substitute. |
| Supervised inlet-reference two-source measurement | PENDING; use measure-path worksheet (removed with the measurement tool, AUD-04). |
| Bisection with independently observed boundaries | PENDING; no automatic blocked inference or physical-accuracy claim. |
| Source candidate validated by separate unload | PENDING; physical worksheet and existing qualified source recipe remain fallback. |

The revised supervised design establishes A's reference at an observed inlet-clear edge,
with bounded/repeatable post-stop overshoot included in the margin. It requires per-source,
head and speed arrival qualification (`probe_arrival:<unit>:<slot>:<head>:<feed_speed>`),
explicit B withdrawal confirmation between probes, and non-resetting absolute travel
budgets. Refinement is allowed only within an independently observed blocked/arrived
bracket. A candidate is not automatically written to configuration, does not establish a
loaded/empty record, and is not an automatic swap algorithm. All new measurement rows
remain pending regardless of simulator/test results.

The optional telemetry field `motor_encoder_pattern: motor_advance_with_little_encoder_advance`
labels a valid, per-move motor magnitude of at least ten encoder quanta with an encoder
magnitude at most 1 mm. The observed 195/1 mm case retains classification `indeterminate`.
This diagnostic neither locates an obstruction nor supplies a measurement bracket boundary;
out-of-envelope or otherwise invalid samples receive no such label.

## 2026-09-18 — measurement reference/withdrawal findings

Live session: **154aaf4**, process **1827603**. The trial failed to produce a qualified
clearance result. These are reported observations, not measured current tip positions:

| Observation | Meaning / limitation |
| --- | --- |
| Reference attempted with PROBE_LIMIT 250 and 450 on an approximately 890 mm full path | The old reference shared B's short probe bound and could not reach the inlet. A full ACE-to-inlet reference envelope must be independent of B's stress-limited probe bound and subsequent A search allowance. |
| Manual green rollback 900 mm, decoder -889 mm | Command and encoder observation recorded separately; neither supplies a new inlet-edge datum. |
| Blue 200 mm probe reported decoder 80883 | Implausible/torn-looking sample, not physical travel or withdrawal credit. |
| Repeated blue probes reported motor length about 196..200 mm, decoder 0 or 1 mm | Motor advance without useful encoder advance; do not infer merger collision, successful B seating, an empty spool, or the cause of the disagreement. |
| Requested 200 mm blue withdrawals reported -204/-205 mm | Actual reported reverse values differ from requests. Repeating these accumulated approximately 1200 mm of reported net reverse; commanded forward bounds did not justify that withdrawal. |
| A's 50 mm search retractions reported decoder -46..-48 mm | Command-grid q and encoder displacement differ; neither is automatically tip motion. |
| Search exhausted at q=300; trial aborted | h0 remains unknown; green was reported approximately 300 mm above the inlet, not a restored coordinate or qualified clearance. |
| Latest blue diagnostic: motor 199 mm / decoder 0; rollback -205 mm | Operator reports blue roughly 200 mm short of the hub and still gripped. Motor 199 / decoder 0 again shows no useful forward travel in this observation, while rollback reports -205. Ground filament at the feeder is suspected, not proven; operator plans to pull, cut and reinsert. Do not carry this reported position forward after that intervention. |

The [approved fix plan](../superpowers/plans/2026-09-18-openace-measure-fixes.md) separates
`REFERENCE_LIMIT` (forward/reverse A reference envelopes, default configured
`feed_to_sensor_mm`) from `PROBE_LIMIT` (B only) and `ACE_LIMIT` (subsequent absolute A
search travel). Reference submissions remain recorded separately, with no re-reference
or budget replenishment. `path_clear_mm` is not an ACE-to-inlet length.

Every B feed segment must supply its own fresh, plausible, signed and correlated telemetry
before any D18 continuation. Zero/one-mm encoder advance or invalid/un-attributed evidence
halts the trial; motor advance alone grants no withdrawal, blocked boundary or result.
For a usable completed probe, withdrawal credit is the sum of
`floor(max(0, decoder_mm - 3))` per feed segment. The 3 mm allowance is an initial
conservative command-admission policy, **not a validated physical accuracy bound**.
Submitted withdrawal consumes credit provisionally; validated reverse magnitude plus 3 mm
is charged when larger than the request. Invalid reverse evidence or an overrun halts the
trial rather than authorizing another move. Per-probe credit and global budgets cannot
be bypassed by repeated calls, short firmware rollbacks, faults or a forced retry.

| Fix qualification | Hardware status |
| --- | --- |
| Independent full-path reference with short B probe | PENDING |
| Invalid / non-advancing segment halts before continuation or withdrawal | PENDING |
| Cumulative withdrawal credit and reverse telemetry charging | PENDING |
| Inspection/recovery and fresh reference after failed search | PENDING operator session |
| Repeatable clearance candidate validated by a separate unload | PENDING; no candidate qualified by this session |

Use the revised measurement worksheet (removed with the measurement tool, AUD-04). If the credit cap cannot
withdraw B clear, stop/abort/recover and use a separately supervised clearing procedure;
never add an automatic reverse margin or keep retracting through the cap. Operator
confirmation of B's merger clearance is still required. No configuration or token is
written automatically, and no live position is reconstructed from the failed trial totals.


### Follow-up: observed spool interference, D22 and D24

The operator subsequently found the **blue spool jammed against the ACE lid**, rather
than establishing filament damage. This supersedes the earlier damage hypothesis.
The motor/encoder disagreement remains observational evidence only: an obstruction at
the hub can produce the same signature. **Obstruction location is not established by
telemetry.** Do not generalize this inspection into an automatic lid-jam diagnosis.

| Finding | Reported evidence | Status |
| --- | --- | --- |
| D22 source identity lost | Configured filament identity for ace0:3 vanished while ace0:0, ace0:1 and ace0:2 remained intact. Code tracing found SLOT_REMOVED pops the shared configured-identity dictionary, so a subsequent edit can persist that deletion. The exact live triggering event remains unproven. | Policy fix DEFERRED: separate retained filament profile from inventory that is currently usable; no retention fix claimed. |
| D24 late-motion abort latch persists | Recovery resolved unit stop obligations but did not clear the late-motion abort latch; unrelated head recovery questions remained, and RESTART was needed to proceed. Software now ends a resolved synthetic abort scope independently of those head questions. | Software fix implemented; hardware recheck PENDING. |

Neither report qualifies a measurement or restores the abandoned bracket. Preserve the
separation between cleared device stop obligations, coordinator abort state and head
filament assessment when diagnosing D24; a remaining question about another head is not
itself evidence of unresolved motion.

D24 diagnostics now expose `devices.abort`, retaining the bounded latest observation per
slot with source, session, sequence, reason and resolved state. This separates a historical
late-motion report from current unresolved obligations. A resolved synthetic abort scope
may end while unrelated head-assessment questions remain; this does not mark those heads
loaded or empty. The no-restart recovery outcome still requires a hardware recheck.


## Supervised assist probing — hardware pending

The assist-probe worksheet (removed with the measurement tool, AUD-04)
adds one owned forward-assist session per `measure_probe`. Omitted MODE selects assist;
legacy bounded probing requires `MODE=feed`. Missing assist prerequisites refuse rather
than falling back. PROBE_TIME_S bounds host intervention, not device distance; PROBE_LIMIT
is an after-stop acceptance cap only. Time expiry is not proof of buffer settling or a
hub obstruction. Existing stop-race and source-assist observations do not qualify assist
arrival at a particular head or multicycle encoder credit.

| Qualification | Status / scope |
| --- | --- |
| `probe_assist_arrival:<unit>:<slot>:<head>` | PENDING. One explicit `QUALIFY_ASSIST_ARRIVAL=1` attempt per trial permits the supervised first arrival without this token; other prerequisites/counters still apply. Operator records token afterwards. |
| `probe_assist_telemetry:<unit>:<slot>` | PENDING. Marked-filament multicycle/reset/sign/stop evidence required; absent token means zero automatic credit; D25 permits separately confirmed withdrawal only from valid positively advancing observations, as recorded below. |
| Buffer hold/free advance and inlet stop | PENDING; record physical travel, fresh sensor edge and actual stop short of gears. |
| Obstruction observation and credited withdrawal | PENDING; no timer/telemetry-only location claim; existing conservative credit cap and reverse checks retained. |
| Fault/abort/shutdown and confirmed off | PENDING; unresolved stops retain reservations; no automatic continuation/rearm. |

No hardware pass is implied by implementation tests. No preload, RFID/printer-status or
SET_FEED_CHECK writes are introduced. Direct physical measurement remains the fallback.


## D25 — supervised assist observation and withdrawal

Live session on **6e9e984**, process **1851636**: A's reference with a 700 mm envelope
reached its datum on the first attempt. At commanded search coordinate q=100, B's 20-second
assist probe reported motor length 96 mm and decoder 96 mm without an inlet arrival.
The operator reported contact independently and observed no grinding. The two counters
and elapsed time alone establish neither merger contact nor its location, buffer settling,
or physical displacement accuracy.

The [approved D25 change](../superpowers/plans/2026-09-18-openace-measure-assist-credit.md)
keeps a confirmed-off, valid positively advancing unqualified assist observation in
`measure_probed`, with **zero automatic credit** and separately published authorizable
allowance. For this sample the conservative formula yields **93 mm**. Every supervised
withdrawal requires literal `CONFIRM=1`; confirmation does not refill the allowance or
override attribution, sign, stop, session or inlet-evidence failures. Submitted debit is
provisional and cumulative, reconciled against actual reported reverse magnitude plus
3 mm when larger than the request. No extra corrective withdrawal is automatic. A failure
invalidates the remaining allowance; restart never restores it.

| D25 case | Hardware status |
| --- | --- |
| 700 mm A reference / q100 assist observation | Reported sample above; not counter or clearance qualification. |
| Valid unqualified assist -> measure_probed, automatic 0 / authorizable 93 | Software change; hardware recheck PENDING. |
| Confirmed capped withdrawal and repeated-confirmation debit | Hardware recheck PENDING; marked-filament and reverse-travel evidence still required. |
| Invalid evidence / missing confirmation / stale session refusal | Hardware recheck PENDING; no override permitted. |
| Abort/recovery/reverse-stop follow-up | Under investigation. No causal attribution, stale-event diagnosis or stop-clearing fix claimed from the report alone. |

`probe_assist_telemetry:<unit>:<slot>` remains operator-written only after the marked-filament
multicycle, reset/sign/attribution row. Neither 96/96 agreement nor the D25 confirmation
path grants it. The arrival exemption remains once per trial; arrival qualification and
independent B withdrawal/merger observations remain separate requirements. See the revised
measurement worksheet (removed with the measurement tool, AUD-04).


D25 recovery investigation (software harness, hardware cause unproven): aborted assist,
abort/recover, then a 100 mm reverse has no residual stop obligation in the healthy case.
A new feed_error on a previously stopped peer slot during the reverse reproduces the
reported refusal and is cleared by subsequent recovery. No production stop semantics
were weakened. Capture devices.abort.observations (source/slot/session/seq/resolved),
stop_pending and unit slot/stop diagnostics before and after the next failure, before
recovering again, to distinguish an old obligation from a new observation.

### Adaptive swap implementation — awaiting hardware acceptance

The ordinary `OPENACE_SELECT` now owns hub discovery and retry. Existing manual
measurement commands remain diagnostic tools; they are not prerequisites for a
swap. With unknown source positions and a clear inlet, the operation advances one
source in finite mode-0 chunks of at most 50 mm, validating motor/decoder telemetry
after every stop. Healthy chunks continue on that source; slip backs it clear before
another source may advance.
Once the occupying source is identified, it receives its normal long rollback before
the requested source is retried. Contact then causes B backoff and a 100 mm A correction. Fresh telemetry checks every retract;
no/short forward movement does not identify where an obstruction lies.

Pending supervised rows: known loaded source / unknown hub; both sources ahead
positions unknown; successful retry and cache reuse; configuration invalidation;
short retract stop (field example motor 148 / decoder -41); retry exhaustion with
spool drag; abort during either source's movement. Persisted learned clearance
uses the inlet-clear reference and is committed only after successful load.

Field evidence supplied by the operator: mode-2 assist restored the lane's remembered
withdrawal and then held (36→36, 100→96, 106→102, 116→111 mm); a freshly fed green
source restored 0 mm. It is therefore not a resistance probe. Plain bounded feed plus
the existing slip comparison is the probe: a slipped chunk establishes contact or an
obstruction, never its location. A source is backed off by the configured measured
distance before another source advances; two distinct slipped sources stop the run.
Hardware qualification of this corrected automatic sequence is pending.

Live-entry qualification note: the current empty h0 / two present source state uses discovery and does not tip-shape a known load. A later swap from a verified loaded source still requires `unload_reverse:h0:5` and the existing tip-shape qualification. These were absent at this review; record the accepted hardware evidence before attempting that path.

## D27 — adaptive hub loop on h0

Hardware run on **9538dca + 85a3296**, 2026-09-19, exercised the corrected finite-feed
probe and guarded-idle stop path. Blue advanced 33 mm, contacted and backed off 18 mm.
Green advanced 46 mm to the inlet and established its clear reference with seven 5 mm
backoffs. Eight correction rounds then each observed blue contact/backoff followed by a
50 mm green clearance command; measured green reverse travel was 43, 45, 46, 45, 47,
46, 46 and 37 mm (**355 mm total**). The ninth clearance command reported motor 49 mm
and decoder 0 mm. openACE stopped for operator inspection and did not feed through that
disagreement. The operator found that blue contacted at the same position throughout,
independent of green's position, and that green stopped retracting around the hub.

| D27 case | Hardware status |
| --- | --- |
| Finite mode-0 probe, contact detection and measured backoff | **PASS** |
| Healthy-source inlet arrival and clear-edge reference | **PASS** |
| Repeated requested-source contact / occupying-source correction | **PASS through 8 rounds / 355 mm observed** |
| Reverse telemetry disagreement stops automatic motion | **PASS**: 49 mm motor / 0 mm decoder stopped for inspection |
| Complete adaptive swap and learned-clearance commit | **NOT REACHED**: physical obstructions require operator inspection |

D27 follow-up makes this terminal reason source-specific (`ace0:0 clearance retract 50 mm
moved 0 mm; inspect spool/hub`) and applies configured `standby_temp` to the working head
after a failed or aborted selection outside a print. During a print the slicer remains the
temperature authority.

### D27 structural follow-up — hardware recheck pending

Normal rollback now precedes B probing: default 900 mm in consecutive 150 mm commands,
measured and confirmed stopped per command, with no interleaved B probes. This applies
both after a known load clears the gears and after discovery finds A at the inlet.
A valid previously executed clearance is reused. Corrections are measured 100 mm moves.
After healthy full reverse chunks, a partial terminal observation (for example motor 148 /
decoder -41, slot still present and idle) ends further A retraction as a **possible park
or obstruction**. It is not proof of park. B may be probed once; continued contact stops
with both paths named for inspection. Slot becoming empty remains a fault. Successful
load is required before recording the summed observed rollback as learned clearance.
These software changes have not yet been qualified on hardware.

### Standalone supervised ACE retract — hardware recheck pending

`OPENACE_UNIT_RETRACT UNIT=ace0 SLOT=3 MM=50 CONFIRM=1` retracts only the named
ACE slot. MM is an integer in 1..200; CONFIRM=1 and motion_enabled are required.
It refuses an active print, operation/trial, unresolved stop, occupied unit/slot
reservation, non-idle slot or missing telemetry. The head inlet may be present,
clear or unavailable: no toolhead motion, homing, temperature or mounted-head
prerequisite is introduced. Stop assist and resolve existing trial/stop obligations
before running it.

One plain bounded rollback is followed by guarded stop confirmation and correlated
reverse telemetry validation. Decoder + 3 mm below half motor travel is a slip
refusal naming the source. Missing/invalid telemetry also refuses. An unconfirmed
stop retains only unit/slot resources for OPENACE_RECOVER. Any wired head is marked
unknown; measured ACE travel does not establish hub clearance (including its
approximately 30 mm spring travel), slot parking, or loaded state. This command
does not feed another source. No standalone forward command is introduced in this
urgent retract patch.
