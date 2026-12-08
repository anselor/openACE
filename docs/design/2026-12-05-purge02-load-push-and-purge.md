# PURGE-02: a measured load push, and a purge that fits the change

Status: design, revision 10 (final cuts after the rev-9 review, 2026-12-05). Docs only.
Base: `wip/int-3` at 8886f9a. Revisions 1-9 are in git history.

## Owner decisions (2026-12-05)

1. The load push is only the minimum length that reaches the nozzle tip, measured on each head.
2. A load or swap in a print purges what the slicer set for that change.
3. A load or swap outside a print works out its purge from old vs new material and colour.
4. "You and I are going to measure the distance. That's our default distance. Users will not do
   this." The owner and Claude measure each ZR-Ultra head once; the values ship as defaults.
5. G1: 3 runs within 3 mm, keep the largest; every load purges at least 15 mm³.
6. G2: measure from the head sensor's trigger to first plastic.
7. G3: Orca's own colour formula, ported faithfully, plus an openACE material term.
8. G4: the purge compares the filament last through the head (colour, material) with the new one; the
   print's flush table when it has an entry for that change, else the colour/material rule.
9. G5: a print with no readable flush table uses the colour/material rule.
10. G6: everything printer-specific lives in the printer's target layer, never core.
11. G7: WM+ uses the same rule and ships the same measured numbers in its own config, by coincidence of
    co-development, not a dependency. No shared keys.
12. G8: after a hotter material, purge at the higher temperature, then step down to the new one.
13. G9: on a toolchanger the slicer's flush is not in the prime tower, so purging at the wiper doubles
    nothing.

**For the owner:** the colour port equals Orca's formula, but Orca first uses a measured table for its
own palette colours, so Orca's number can be lower than openACE's (up to 350 mm³ lower) for those
colours; openACE errs on purging more.

Choices not made by the owner are marked **Lead default (2026-12-05; the owner may override)**.

## 0. Today

- `_OPENACE_ZRU_PURGE` (`config/openace-zr_ultra.cfg:273`) pushes `load_mm: 100` (the vendor length,
  never measured, one value for all heads), then `PURGE` mm³ / 2.405.
- The purge is `matrix[from][to] x flush_multiplier` (`openace/coordinator/select.py:2228-2245`);
  preflight uses a second path without the multiplier (`_purge_for`, `select.py:1374`). With no `from`
  tool, or no matrix (always outside a print), the purge is 0. `_flush_multipliers` is never reset
  between jobs (`klipper/extras/openace_lifecycle.py:610`).
- The 100 mm push already shows on screen as "Purging".

## A. The push length

**What is measured:** for each head, the length from the head sensor's trigger edge to the first
plastic at the nozzle, starting from the state every real load starts from (empty after a normal
tip-shaped unload, residue in the melt zone, nozzle at print temperature, at the purge position
X-13 Y285). The sensor edge is the one point every loader detects; the gear nip is not detectable.

**How we measure (owner and Claude, once per head on the ZR-Ultra):** feed until the sensor trips (by
hand, square-cut end), then push the extruder in 1 mm moves at 1 mm/s from the console while the owner
watches the nozzle (the camera cannot see the wiper position); record the total at first plastic.
3 runs, accepted when they lie within 3 mm; the value is the largest. One extra run per head through
the ACE (openACE feed and capture, then the same 1 mm pushes; value = measured travel past the sensor +
capture + pushed) confirms the hand value within 3 mm. Values, date and spread go into the shipped
config with a comment.

**Where it lives (G6):** a printer-neutral head setting, `sensor_to_nozzle_mm`, in `[openace_head hN]`
(read like `capture_mm`; valid 10..150 and within `max_extrude_only_distance`). The ZR-Ultra value
ships in its printer target (`SENSOR_TO_NOZZLE_MM` = `DIRECT_PRIME_MM`, 80 mm); a person may override it in `openace.cfg` like any setting.
Absent: the purge macro's `load_mm` (100), logged once per head ("Head 2: load length not measured;
using 100 mm").

**ZR-Ultra value:** 80 mm for every head: WM+ 55 mm default + 25 (openACE DIRECT_PRIME_MM), confirmed by
the 2026-12-05 Head 4 measurement (~78 mm sensor to first plastic).

**Per load:** `push_mm = sensor_to_nozzle_mm - captured_mm`, where `captured_mm` is the capture's
commanded travel. Lead decision (build, 2026-12-05): the ACE's overrun past the trip (about 5 mm) is
not measured anywhere, so it counts as 0 and the push errs a few mm long (a little extra plastic, never
short). Below 1 mm: `load_mm`, logged.

`load_mm` (100) stays the preflight extrude-only bound and the unload pull-back length
(`tip_recipe.py:373`); the measured value changes only the push.

**Old or custom macros:** Klipper ignores unknown parameters, so separate push and purge calls are used
only when the configured purge macro is openACE's own and declares `variable_openace_push_mm` (rev 2).
Otherwise one call as today, with `load_mm`, at `T_high` with no step-down, logged once.

WM+ ships the same measured numbers in its own config for its own loads (G7).

## B. The purge amount: one resolver

`resolve_purge(head, new_filament, in_print) -> (mm3, T_high, T_new, rule)` replaces `_purge_for` and
`select.py:2228-2245`, is used by preflight and the load alike, and runs once per selection. It compares
**the filament last through the head** (`last_through`, §D) with **the new filament** (G4).

**A slicer tool change in a print:**

1. **The print's flush table**, from the head's filament to the new one: the head's last-through
   filament is found among the print's filaments by material and colour (if two share both, the
   largest entry counts); the entry x the slicer's own `flush_multiplier` from the file: the slicer's
   purge as is (owner, 2026-12-05), never scaled by openACE's `purge_multiplier`. The table comes from
   Orca's header, read as today.
2. **Else the colour/material rule** (§D) x openACE's `purge_multiplier`: the head's filament is not one
   of the print's, or the print has no readable table (G5; an unreadable header is logged).

**Any other load** (outside a print; a spool change while paused; a load from the screen): the
colour/material rule x openACE's `purge_multiplier`.

**Minimum prime (G1):** at least **15 mm³** on every load, unscaled; never 0, so the `Purging` step
always shows.

**Multipliers:** the slicer's `flush_multiplier` belongs to the job's expectations, so it never
outlives its job. openACE's `purge_multiplier` (default 1) scales only openACE's own computed purge.

The load log names the rule ("Head 2: purge 343 mm³, colour formula, same PLA"). No rule pauses.

## C. Purge temperature (G8)

`T_old` = last-through nozzle temperature; `T_new` = the new filament's (the slicer's for that tool in a
print). `T_high = max(T_old, T_new)`, capped at heater max - 5; `T_old` unknown -> `T_high = T_new`,
logged.

1. The selection's own heat step, before capture (`select.py` about 912 and 1190), heats to `T_high`.
2. Capture, the push and the **whole computed purge** run at `T_high`.
3. If `T_high > T_new`: set `T_new`, wait for the ready band, then purge the **15 mm³ minimum prime**
   at `T_new` so the nozzle holds the new filament at its own temperature.

Only capture and purge need heat; the feed never checks temperature. A heater that misses the band is
the existing heat failure (pause in a print, never cancel).

## D. The filament record and the colour/material rule

**`last_through`** (per head, persisted): material, colour, additional colours, appearance and nozzle
temperature of the last filament through the nozzle. Set at every verified load commit from
`HeadLoad.identity` and by `OPENACE_LOADED_DIRECT` (whose identity is the head's, set beforehand with
`OPENACE_SET_FILAMENT HEAD=n`); kept through unload, because the residue is still in the nozzle.
Written in the same persisted edit as the load commit; a failed save aborts the commit as today and
leaves the in-memory value unknown, never stale. Unknown also after an occupant openACE did not load.
Status: `openace_ui.heads[].last_through = {material, color ("#RRGGBB"), additional_colors,
appearance, nozzle_temp, known}`, all null and `known: false` when unknown; JSON only. Accepted limit:
identity is the slot's typed identity (no RFID in R1); a spool swapped without editing it can
under-purge.

**One colour normalisation point:** every colour, from slot identities, `OPENACE_SET_FILAMENT`, AFC
`SET_COLOR`, and the Orca header's filament colours, is normalised once before the rule: strip `#`,
upper-case, must be bare `RRGGBB`, else unknown. Status alone shows `#RRGGBB`. (COLOR-01, 2026-12-08:
also `RRGGBB00` for clear filament, flushed as white as in Orca; see
`2026-12-08-color01-clear-filament.md`.)

**Colour (G3):** a port of OrcaSlicer `src/libslic3r/FlushVolCalc.cpp`
`FlushVolCalculator::calc_flush_vol()` / `calc_flush_vol_rgb()`, with `RGB2HSV` from
`src/slic3r/Utils/ColorSpaceConvert.cpp` (commit 45a1499):

1. HSV of r, g, b / 255 (`h` in degrees, 0 when max - min < 0.001; `s = (max - min)/max`; `v = max`).
2. Distance between `(cos h * s * v, sin h * s * v)` of the two colours, capped at 1.2.
3. Luminance `0.3 R + 0.59 G + 0.11 B`. New at least as bright: `(L_new - L_old)^0.7 * 560`; darker:
   `(L_old - L_new) * 80`, with the distance capped at `0.67 V_new + 0.33 V_old`.
4. `hs = 230 * distance`; combine `sqrt(hs² + lumi² + hs*lumi)` (120 degrees), floor 60, round to 4
   decimals then truncate, add `min_flush_vol`, clamp to 20000.

The 4-decimal rounding makes double arithmetic match Orca's float32 on exact cases (black -> white is
560, not 559). Not ported: Orca's measured lookup tables (`resources/flush/flush_data_*.txt`), the x1.3
factor of non-zero flush datasets, support rules, and alpha (the wire format has none; COLOR-01 later
ports Orca's alpha 0 = white for clear filament).

Lead defaults around the port: `min_flush_vol` 0 on the ZR-Ultra (no cutter; the push fills the
nozzle); an identical filament (same material, same colour set) gets the minimum prime only, as Orca's
zero diagonal; unknown old colour = black, unknown new = white; multi-colour = the worst (old, new) pair.

**Material:** +150 mm³ when the material differs or either is unknown (case-insensitive). Orca has no
material term; this is an openACE addition (Lead default for the value).

**Scale (owner, 2026-12-05):** openACE's computed purge (formula + material term) is multiplied by
openACE's `[openace_head] purge_multiplier`, then the 15 mm³ minimum applies. Unset, the printer target's
default applies (1.0 for a target that states none). The ZR-Ultra target's is 0.38, from the owner's FastPurge
calibration on 2026-12-05 (Head 4, black -> clear PLA clean after 5-6 lines of 24.4 mm³ plus the ~30 mm³
already purged, ~176 mm³; x1.2 margin / 560); the fixture is the rule at 1.

Examples: black -> white 560; white -> black 80; red -> blue 237; blue -> yellow 653; same colour, other
material 210; nothing known 710 mm³ (295 mm; within `max_extrude_only_distance` 1000 with push and
capture, even x1.5).

**Fixture:** `docs/contracts/purge-rule-v1/vectors.json` (schema `openace.purge-rule.v2`, 27 vectors,
`purge_mm` half-even to 2 places), generated by `generate_vectors.py` beside it. WM+ may copy it to test
its own implementation; nothing requires it to.

**`%` in saved text:** a lone `%` breaks Klipper's `save_variables`; that fix is tracker PERSIST-01,
not this spec.

## E. Push, purge and the "Purging" label

`finish_load(head, push_mm, purge, op_id, on_step)` stays one coordinator action under one
load-verification window; the nozzle is already at `T_high` (§C):

1. `on_step("push")`; `_OPENACE_ZRU_PURGE PUSH=<push_mm> PURGE=0`; read P.
2. `on_step("purge")`; `_OPENACE_ZRU_PURGE PUSH=0 PURGE=<computed>`; if stepping down, set `T_new`,
   wait, `_OPENACE_ZRU_PURGE PUSH=0 PURGE=15`.
3. The wipe, once.

Every purge call passes `PUSH=0`. The macro's envelope check becomes `PUSH + purge <=
max_extrude_only_distance`. The reported extrusion is the sum of the calls. A stop after the push
reports `pushed_mm = P` (one `G1`, so 0 or P). Not built (lead decision, 2026-12-05): a resume skipping
a finished push; resume reloads as today. A refusal mid-print pauses, never cancels.

Screen: a new `push` step, "Pushing A2 to the nozzle of Head 2", then `purge`, "Purging". The phase name
stays `purge`; one new step value in `docs/contracts/openace-status-v1`, with a fixture example. WM+
shows `step_message` as-is and relabels its two fixed purge labels.

## F. Tests and hardware checks

Tests:

- `resolve_purge` is the only purge path; preflight and load agree, with multiplier and minimum.
- In a print: table lookup by the head's filament; two print filaments alike -> largest entry; no match,
  no table or an unreadable header -> rule x multiplier (logged); outside a print -> rule unscaled;
  multiplier reset between jobs.
- `sensor_to_nozzle_mm`: config validation; absent -> `load_mm` with one log line; `push_mm` uses the
  capture's commanded travel; preflight bound and pull-back still use `load_mm`.
- Macros: every purge call has `PUSH=0`; an old or custom macro gets one call at `T_high`, logged.
- Colour normalisation: `#ff8000`, `ff8000` and an Orca header `#FF8000` all reach the rule as
  `FF8000`; status shows `#FF8000`; anything else is unknown.
- Purge rule: the fixture; `generate_vectors.py` reproduces it byte for byte.
- Temperature: heat step targets `T_high`; whole purge at `T_high`, then 15 mm³ at `T_new` only when
  stepping down; unknown `T_old` -> `T_new`; the cap.
- `last_through`: set on commit and on `LOADED_DIRECT`; kept through unload; persisted; unknown after a
  failed save or an unattributed occupant; status JSON (`allow_nan=False`).
- Progress: `push` then `purge`; "Purging" never during the push; 1-based labels.
- Core stays neutral: no product names (`wmp_`, WM+, ZR-Ultra) in core modules.

Hardware (purges only at X-13 Y285; report every purge and whether the waste was cleared):

1. Measure Heads 1-4 as in §A; one ACE run per head agrees with the hand value within 3 mm.
2. With the values shipped: reload the same filament: the push ends within 2 mm of first plastic, then
   15 mm³ under "Purging".
3. Black -> white PLA out of print: push, then 560 mm³; then a hotter -> cooler material swap purges at
   the higher temperature, then 15 mm³ at the lower.
4. Dry-run print (camera bed check first): a slicer change uses the table; a head preloaded with another
   filament uses the table or the rule, never 0.

## G. Core vs printer target (G6)

| Item | Lives in |
|---|---|
| `resolve_purge`, colour/material rule, colour normalisation, temperature steps, `last_through`, `sensor_to_nozzle_mm` as a setting | core, printer-neutral |
| The measured `sensor_to_nozzle_mm` values, minimum prime 15, `min_flush_vol` 0, 2.405 mm³/mm | ZR-Ultra target (`config/openace-zr_ultra.cfg`, adapter `TargetDefaults`) |
| `load_mm`, PUSH/PURGE macro, envelope, wipe, purge position X-13 Y285 | ZR-Ultra purge macro and printer layer |

## Revision 10 changes (rev-9 review)

1. `FLUSH_MM=` and the slicer `flush_length` path cut; in a print: table by filament, else the rule.
2. `T_high` is reached in the selection's heat step before capture, not inside `finish_load`.
3. Every purge call passes `PUSH=0`; an old or custom macro runs once at `T_high`, logged.
4. One colour normalisation point (strip `#`, upper-case, bare `RRGGBB`), Orca header included; tested.
5. `path_mm` dropped; `load_mm` stays the preflight bound and pull-back; old hardware check 4 dropped.
6. G8 simplified: whole purge at `T_high`, then the 15 mm³ minimum at `T_new`; no 60/40 split.
7. Single-extruder prime-tower branch and `k*n²` header support cut (R1 is ZR-Ultra only).
8. `%` handling moved to tracker PERSIST-01.
9. Table lookup: two print filaments with the same material and colour -> the largest entry.
10. Owner note on Orca's measured table (Orca can be up to 350 mm³ lower for its palette colours).
