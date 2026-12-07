# PURGE-03 / PURGE-04: read Orca's per-extruder flush blocks; compare materials by base type

Status: spec revision 4 (re-check: BUILD after the F-first block rule, test 5/5b identities, §6 shared-T note). Nothing is built yet. Tracker: PURGE-03, PURGE-04. Base: `wip/unload01` 7eb49d8.
Builds on `2026-12-05-purge02-load-push-and-purge.md` §B; it changes only how the in-print table entry
is found and what counts as "the same filament".

## 1. What is wrong

**PURGE-03.** On a multi-extruder printer Orca writes `flush_volumes_matrix` as one F x F block per
extruder (F = filaments in the project). The FastPurge calibration file (ZR-Ultra, 4 heads,
3 filaments) has 36 values = 4 x 3x3. `parse_orca_flush_header`
(`openace/binding/start_parsers.py:111-139`) takes `sqrt(36)` and reads one 6x6 table, so in-print
purges come from the wrong cells. With the head holding black and a change to T0 (black), the
resolver (`openace/coordinator/purge.py:61-75`) matches the head's black against filaments 0 and 2,
and cell [2][0] of the 6x6 misread is 280. That is the 280 mm³ black->black purge.

A second fault: the header values **already include** `flush_multiplier`. openACE multiplies them
again (`purge.py:74`, `ExpectationSet.flush_multiplier`, `openace/model/expectations.py:69-74`).

**PURGE-04.** openACE records "PLA Matte"; Orca writes `filament_type = PLA`. `_same_filament`
(`purge.py:22-26`) compares materials exactly, so the head's filament never matches a print filament
and an in-print change uses the colour rule instead of the sliced purge.

## 2. What Orca writes (OrcaSlicer checkout `~/source/OrcaSlicer`, 7b1a3d26f2)

- **Layout.** `get_flush_volumes_matrix` (`src/libslic3r/PrintConfig.hpp:2389-2396`): block `e` is
  `values[e*F*F : (e+1)*F*F]`; inside a block the entry is `[from*F + to]`, indexed by **filament id**
  (`GCode.cpp:9601`, `flush_matrix[old_filament_id * number_of_extruders + new_filament_id]`). The
  header writer keeps the matrix in filament space even when it remaps other keys (`GCode.cpp:7017-7024`).
- **Block count.** The header writer (`GCode::append_full_config`, `GCode.cpp:6985-7004`) splits the
  matrix by the length of the multiplier list: `F*F*len(flush_multiplier) == len(matrix)`, else one
  block when F is 1, else Orca refuses to slice.
- **Multiplier.** That same writer multiplies each block by its extruder's multiplier and rounds it
  before writing (`GCode.cpp:6999-7001`). The FastPurge file shows it: `flush_multiplier = 0,1,1,1`
  and block 0 is all zeros while blocks 1-3 are 280.
- **Fast purge mode.** In Fast mode the writer scales by `flush_multiplier_fast` and splits by *its*
  length (`GCode.cpp:6987-6993`). That key is kept out of the header (`GCode.cpp:7052-7054`), so in a
  Fast-mode file the `flush_multiplier` line's values are not the factors applied, and its length is
  only assumed to match. Both lists are per extruder, so `len(nozzle_diameter)` is the fallback block
  count (§3.1).
- **Which block.** At a tool change Orca reads the block of the **destination filament's extruder**
  (`GCode.cpp:9566`, `new_extruder_id`), row = the filament last in that extruder, column = the new
  filament. The extruder of filament `f` is `filament_map[f] - 1` (1-based list; `get_extruder_index`,
  `PrintConfig.cpp:102-108`, extruder 0 when `f` is past the list).
- **Sliced tool -> filament.** Without filament mapping, `T<n>` is filament `n`
  (`GCodeWriter.cpp:739`). With `enable_filament_mapping = 1` (and 2+ nozzles, not SEMM),
  `T<n>` is the physical tool `physical_extruder_map[filament_map[f] - 1]` (identity past the list;
  `GCodeWriter.cpp:740-742`, `PrintConfig.cpp:110-114`). Several filaments can share one T
  (manual swaps; no T is emitted between them).
- **Filament list.** With mapping on, no manual tools and a non-identity `filament_map`, Orca rewrites
  `filament_type` / `filament_colour` into tool space (`GCode.cpp:7025-7039`), so they no longer have
  F entries.

## 3. Behaviour

### 3.1 Reading the header (PURGE-03)

`parse_orca_flush_header` returns a flush table, or none with a reason:

1. Read `flush_volumes_matrix` (n values), `flush_multiplier` (E = its length, 1 when absent),
   `filament_map`, `physical_extruder_map`, `enable_filament_mapping`, `nozzle_diameter`,
   `single_extruder_multi_material`.
2. F first: `len(filament_map)` when that line is present, else `len(filament_colour)`. Neither line:
   malformed. Then blocks = n / F², which must be a whole number. It is accepted when it equals
   `len(flush_multiplier)`, `len(nozzle_diameter)` or 1. With 1 block, every extruder shares it
   (single-extruder files; older files with one multiplier, e.g. `orca_manual_T3_F2_F1`). Anything
   else is malformed, and so is more than one block without a usable `filament_map` (missing or empty):
   every filament would otherwise read block 0 (code review, 2026-12-06).
   F stays within `MAX_SLICER_TOOLS` (`start_parsers.py:11`). Values must be finite and >= 0.
   The diagonal is zeroed as today.
3. The values are used **as written**: the multiplier is already in them. `flush_multiplier` is read
   only to count blocks; its values are never applied.

### 3.2 Finding the entry for a change (in a print)

For a slicer change to sliced tool T (the logical tool, before OPENACE_MAP routing), with the head's
last-through filament `old` and the incoming identity `new`:

1. **Same filament.** If `old` and `new` are the same filament (`_same_filament`, §3.3), the purge is
   the minimum prime. The table is not read (Orca's diagonal is 0). This is a deliberate deviation
   from "in a print, the slicer's purge" (§7, D1).
2. **Destination filament.** Without mapping, filament = T. With mapping, the filament is the one
   filament whose physical tool is T. If none or several, there is no table entry.
3. **Block.** The block of extruder `filament_map[filament] - 1` (block 0 when the table has one
   block). If that extruder has no block, there is no table entry. The purging head's own index is not
   used: openACE heads and Orca extruders differ under mapping and OPENACE_MAP.
4. **Row.** As today: every print filament that matches `old` (§3.3); the largest entry counts.
   The print filament list is used only when it has F entries; otherwise there is no table entry.
5. **Result.** The entry, with no multiplier from Orca or openACE, then the minimum prime.
   Otherwise the colour rule x openACE's `purge_multiplier`, as in PURGE-02 §B.

### 3.3 Material equivalence (PURGE-04)

Materials compare by **base type** in both purge comparisons, through one helper
`material_base()` in `openace/domain/purge_rule.py` (lead, Q1: "PLA Matte" to "PLA" is not a material
change). Base type: upper case, split on whitespace and `+` only, keep the first token. This is
`material_key`'s first word with `+` also a separator. "PLA Matte", "PLA+", "PLA Silk" -> PLA;
"PETG HF" -> PETG. Hyphenated names stay distinct: "PLA-S", "PLA-CF", "PA-CF" are their own types and
never equal "PLA" or "PA". Empty or "Unknown" never matches. The two uses:
- `_same_filament` (`openace/coordinator/purge.py:22-26`): base types equal and colours equal.
- `purge_rule` (`openace/domain/purge_rule.py:96-115`): `_material` returns the base type, so the
  "identical" case and the +150 mm³ material term both use it. "PLA Matte" -> "PLA" in the same colour
  is "identical" (minimum prime); in another colour it is the colour formula with no material term.

Recorded and displayed materials, tip-profile keys (`material_key`, `openace/model/tip_profiles.py:19`) and drying families are
unchanged. This rule has no table. A type-last name ("Matte PLA") gives the wrong base. It then fails
to match: the change uses the colour rule, with the material term. Every miss purges more, never less.

### 3.4 Malformed or mismatched header: never halt

The print always continues; nothing raises.
- **At job start.** The header has a matrix but no usable table (wrong count, non-numeric values,
  a `filament_map` of the wrong length). Log it and post one console line:
  `openACE: this print's purge table could not be read (36 values for 5 filaments); tool changes
  use openACE's colour rule.`
  No matrix line at all: log only, as today.
- **Per change.** No table entry (2-4 above): use the colour rule. The load log says why, e.g.
  `colour formula, PLA to PLA (T3 shares a tool with other filaments)`.

## 4. Where each change lives

| Change | Place |
|---|---|
| Header -> flush table (blocks, `filament_map`, tool -> filament map, reason when unusable) | `openace/binding/start_parsers.py:111-139` |
| `FlushTable` (pure) on the job's expectations: `set_flush_table`, `destination(tool)`, `entry(block, from_f, to_f)`. Declared `PURGE_VOLUMES` becomes a one-block table with filament = tool. Remove `flush_multipliers` / `flush_multiplier()` | `openace/model/expectations.py:37-83` |
| Store the table, log it, post the console line | `klipper/extras/openace_lifecycle.py:569-620` |
| Same-filament check before the table; destination block; no slicer multiplier; reason in `words` | `openace/coordinator/purge.py:52-99` (table branch 61-75) |
| `material_base()`; `_material` returns it, so `purge_rule`'s identical case and material term use it | `openace/domain/purge_rule.py:91-115` |
| `_same_filament` uses `material_base` | `openace/coordinator/purge.py:22-26` |
| Contract bumped to **purge-rule-v2**: `docs/contracts/purge-rule-v2/` (generator + vectors = v1's plus the new ones). `docs/contracts/purge-rule-v1/` stays unchanged as history. The fixture test and the `purge_rule.py` docstring point at v2. At build time openACE tells WM+ the contract moved to v2 (the lead sends the message; WM+ shares the rule, PURGE-02 decision 6) | `docs/contracts/purge-rule-v2/`, `tests/contracts/test_purge_rule_fixture.py`, `openace/domain/purge_rule.py:6-7` |

## 5. Tests

Fixtures are real headers. Copy each file's `; CONFIG_BLOCK_START` .. `; CONFIG_BLOCK_END` verbatim
into `tests/binding/fixtures/`. Check that no host or key lines are in them (Orca bans those).
The `tests/klipper/fixtures/*.gcode` sources are untracked in the main checkout
(`/home/anselor/source/openACE/tests/klipper/fixtures/`).
- `orca_zru_fastpurge_4x3x3.txt`: `/mnt/c/Users/ansel/Downloads/FastPurge 2-color_OrcaSlicer_ZRU_PLA_3m35s.gcode`.
  4 blocks, F=3, `flush_multiplier = 0,1,1,1`, `filament_map = 1,2,3`, no mapping.
- `orca_single_extruder_4x4.txt`: `/mnt/c/Users/ansel/Downloads/PSYCHOMASK_SROUB_PLA_9h38m.gcode`.
  One extruder, `flush_multiplier = 0.3`, no `filament_map` line (F checked against `filament_colour`).
- `orca_mapped_T3_F2_F1.txt`: `orca_manual_T3_F2_F1_20261020.gcode`. Mapping on, 9 values,
  `flush_multiplier = 0.3` (1), 2 nozzles, `filament_map = 1,2,2`, `physical_extruder_map = 0,3`: one block.
- `orca_zr_h3_shared_t0.txt`: `orca_zr_h3_manual_change_20261029.gcode`. Mapping on, 4 blocks x 5x5,
  `filament_map = 1,1,1,1,1`, `physical_extruder_map = 0`: all five filaments on T0.
- `orca_preview_50_shared_tools.txt`: `orca_preview_50_manual_changes_20261027.gcode`. Mapping on,
  5 blocks x 5x5, `filament_map = 2,2,1,1,1`: T0 has filaments 2-4, T1 has filaments 0-1.

Parser (`tests/binding/test_start_parsers_flush.py`):
1. FastPurge: 4 blocks of 3x3; block 0 all zero; block 1 [0][1] = 280.
2. Single extruder: one 4x4 block, [0][1] = 187 (as written, no x0.3).
3. Mapped T3_F2_F1: one block; T0 -> filament 0, extruder 0, block 0; filament 1's extruder (1) also
   resolves to block 0 (one-block rule); T3 -> two filaments -> no single filament.
3b. zr_h3: 4 blocks of 5x5; T0 -> five filaments -> no entry. preview_50: 5 blocks of 5x5; T0 and T1
   each shared -> no entry. Neither raises.
3c. Block count falls back to `nozzle_diameter`: the FastPurge header with its `flush_multiplier` line
   cut to one value still reads 4 blocks.
4. Malformed: 35 values, `filament_map` of the wrong length, `filament_colour` of the wrong length
   with no `filament_map`, a negative value, a non-numeric value. Each gives no table and a reason,
   and none raises.

Resolver (`tests/coordinator/test_purge02.py`, tables built from the fixtures):
5. FastPurge, head black PLA, incoming identity black PLA, change to T0: minimum prime, not 280.
   This is the regression.
5b. FastPurge, head black PLA, incoming identity black PLA, change to T2 (block 2): minimum prime. Here only the step-1
   same-filament check prevents 280 ([0][2] of block 2 is 280).
6. FastPurge, head black, change to T1 (white): 280 from block 1 (filament_map[1] = 2), no multiplier.
7. FastPurge, head white, change to T0: block 0 entry 0 -> minimum prime. Orca's multiplier 0 is honoured as written.
8. Mapped, change to T3: no single filament -> colour rule x `purge_multiplier`, with the reason in the log.
8b. Mapped T3_F2_F1, head holding filament 1's identity, change to T0: 84 from block 0, as written (no x0.3).
8c. zr_h3 and preview_50: a change to a shared T uses the colour rule, logs the reason, and the selection succeeds.
9. The header's `flush_multiplier` is never applied. This replaces
   `test_in_a_print_the_flush_table_by_the_heads_filament_times_the_multiplier`.
10. PURGE-04: head "PLA Matte" #000000 matches print filament "PLA" #000000; "PLA+" and "PLA Silk"
    match PLA; "PETG", "PLA-S" and "PLA-CF" do not match "PLA"; "Unknown" and empty never match.
    Recorded material stays "PLA Matte" (`last_through` unchanged).
10b. purge-rule-v2 vectors: "PLA Matte" -> "PLA", same colour -> identical, minimum prime;
    "PLA+" -> "PLA Silk", black -> white -> formula, `material_mm3` 0; "PLA" -> "PETG" still +150;
    negatives: "PLA-S" -> "PLA" and "PLA-CF" -> "PLA", same colour -> formula with +150.
    The v1 vectors carry into v2 with their values; the v1 directory is unchanged.

Lifecycle (`tests/klipper/test_purge_header.py`):
11. A malformed header posts exactly one console line and the job starts. A header with no matrix
    posts nothing.
12. The table belongs to the job: the next job without a header has no table.

## 6. Out of scope

- Orca's `grab_length x 2.4` reduction (`GCode.cpp:9589`); the ZR-Ultra writes `grab_length = 0`.
- Choosing among several filaments on one mapped T. Those are manual-swap tools, which WM+ owns.
- `flush_length` from `change_filament_gcode` (cut in PURGE-02).
- The load push is unchanged. Out-of-print purges **do** change, through `purge_rule` (§3.3): a
  base-type match no longer adds the 150 mm³ material term.
- Unused filaments in `filament_map`. If Orca rewrites the filament list into tool space (mapping on,
  no manual tools, non-identity map), it has fewer than F entries. F is still known from
  `filament_map`, but the rows can't be matched by identity, so every change falls back to the colour
  rule (§3.2 step 4). Rebuilding filament-space rows from the tool-space list is not done.
  Also, a filament that is listed in `filament_map` but never printed still counts as mapped to its T.
  It can make a T look shared (§3.2 step 2), and that change then falls back to the colour rule.

## 7. Decisions and notes

- **D1. Deviation: identical filaments skip the slicer's purge.** PURGE-02 says "in a print, the
  slicer's purge". §3.2 step 1 departs from that for one case: when the head's last-through filament
  and the incoming identity are the same filament (`_same_filament(old, new)`: base type and colour
  equal), the purge is the minimum prime even if the table has a non-zero entry. The 280 mm³ case has
  two parts. For a change to T0, reading the right block fixes it: block 0 is all zeros. For a change
  to T2 (also black), it is fixed only by this comparison, `_same_filament(old, new)`. The right
  block 2 has [0][2] = 280, because the print's two black filaments are distinct filament ids.

- **Q1 (lead, 2026-12-06): yes.** `purge_rule`'s material term uses the same base-type rule, through
  the one helper (§3.3).
- **Q2 (lead, 2026-12-06): note only.** In Fast purge mode Orca scales the blocks by
  `flush_multiplier_fast`, which it keeps out of the header, so the file's `flush_multiplier` line is
  not the factor applied (§2). openACE reads that line only to count blocks, and falls back to
  `nozzle_diameter` when its length doesn't fit (§3.1). Its values are never used.
