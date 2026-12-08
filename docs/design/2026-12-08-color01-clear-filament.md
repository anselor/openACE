# COLOR-01: clear (transparent) filament has a colour value

Status: 2026-12-08, revision 2: built on wip/color01; Q1 decided by the owner (clear purges like white), Q2 follows it. Rev 2 takes the lead's review (approve after
fixes; see §11). Branch `wip/color01` from `wip/rb32` (949fa9b).
Tracker: COLOR-01 (EP-01, R1). RFID is R2 and is out of scope.

## 1. Problem

Slot B1 holds transparent PLA. openACE can record its colour only as `#FFFFFF`, so clear and white
are the same filament to every part of openACE:

- `OPENACE_SET_FILAMENT ... COLOR=FFFFFF00` and AFC `SET_COLOR ... COLOR=FFFFFF00` are **accepted
  today and silently stored as `#FFFFFF`**: `_COLOR` in `openace/binding/commands.py:38` matches an
  optional alpha byte and `normalize_color` throws it away.
- `normalise_colour` (`openace/domain/purge_rule.py:18`), the one colour normalisation point, also
  drops the alpha byte, so Orca's own `#RRGGBBAA` header colours lose it too
  (`parse_orca_filaments`, `openace/binding/start_parsers.py:190`).
- So a white residue followed by clear (same material) is the "same filament": the purge is the
  15 mm³ minimum prime (`purge_rule` case `identical`, and PURGE-03 D1 `_same_filament` in a print).
  A white tail in a clear print is visible.
- Endless spool (`same_filament_source`, `openace/binding/ui_status.py:108`) would continue a clear
  print on a white spool of the same maker and material.
- The screen shows clear as a white swatch; Orca, syncing from `lane_data`, shows it as white.

## 2. What Orca does (evidence)

Read in `~/source/OrcaSlicer` at 7b1a3d26f2 (2026-08-08):

- **Representation.** Orca carries transparency as the alpha byte of the colour. `wxColour.Alpha()
  == 0` is "transparent"; any other alpha is drawn as an ordinary colour
  (`src/slic3r/GUI/FilamentBitmapUtils.cpp:50`, `AmsMappingPopup.cpp:290`,
  `AMSMaterialsSetting.cpp:1511`). The RGB of a transparent colour is not used for drawing.
- **Flush.** `FlushVolCalculator::calc_flush_vol` (`src/libslic3r/FlushVolCalc.cpp:105`):
  *"Transparent materials are treated as white materials"*: alpha 0 on either side replaces that
  side's RGB with 255,255,255 before the formula. Partial alpha is ignored. Every caller
  (Plater flush matrix, wipe tower dialog, calibration) passes the alpha.
- **Printer sync.** `MoonrakerPrinterAgent` reads `lane_data` `color`
  (`src/slic3r/Utils/MoonrakerPrinterAgent.cpp:897`) and `normalize_color_value` (:785) keeps an
  8-digit value as is (a 6-digit value gets `FF`). Syncing writes
  `wxColour("#" + tray.color).GetAsString(wxC2S_HTML_SYNTAX)` into `filament_colour`
  (`Plater.cpp:4247`); wx 3.3 writes `#RRGGBBAA` when the colour is not opaque
  (`colourcmn.cpp:258`). So a lane published as `#FFFFFF00` syncs into Orca as a transparent
  filament, Orca computes its flush as white, and the G-code header then says
  `; filament_colour = ...;#FFFFFF00;...`.
- **Orca's other spellings.** An empty `filament_colour` entry in the G-code header is not
  transparent: `normalise_colour` reads it as unknown and openACE's unknown rule applies (unknown old
  = black, unknown new = white), as today. An empty `lane_data` `color` (a lane with no colour) is
  turned into `00000000` by `normalize_color_value` (it is not 8 hex digits), so Orca already shows
  such a lane as transparent today; this spec does not change that (the same function also writes
  `00000000` for an empty tray, `MoonrakerPrinterAgent.cpp:552`).
- **Not found:** Orca's own AFC renderer that sends `SET_COLOR` is not in the OrcaSlicer sources here
  (no `SET_COLOR`/`LANE=` hit), so whether it ever sends an alpha byte is **unknown**. The design
  accepts it either way.

Conclusion: the alpha byte is Orca's native representation, and Orca's flush for clear is the white
flush. No evidence was found that clear needs more or less than a light colour.

## 3. Representation (decision)

**Internally one string, Orca's form: `#RRGGBB` for an opaque colour, `#RRGGBB00` for clear.**
Nothing else changes in the record: no new identity field, no persistence migration (an old
`#RRGGBB` record is already canonical), and every identity comparison that compares the colour
string now tells clear from white for free.

Normalisation, at the existing single points (`normalize_color` for commands, `normalise_colour` for
the rule, the header and persistence):

| Input (either case, `#` optional) | Stored | Why |
|---|---|---|
| `RRGGBB` | `RRGGBB` | opaque, as today |
| `RRGGBB00` | `RRGGBB00` | clear (Orca: alpha 0) |
| `RRGGBBFF` or any other alpha `01`-`FE` | `RRGGBB` | Orca treats only alpha 0 specially; partial alpha is drawn and flushed as the opaque colour |
| anything else | refused (commands) / unknown (rule) | as today |

The RGB of a clear colour is kept (it is what an old screen shows and what a tint was recorded as)
but **nothing computes with it** (section 5). The recommended spelling for plain clear is
`FFFFFF00`, so a screen that does not know `transparent` draws white, the nearest honest colour.

**At every boundary the string is split:** status objects publish `color` as `#RRGGBB` (exactly as
today) plus a new boolean `transparent`. Only `lane_data` publishes the 8-digit form, because its
consumer is Orca, which reads it natively (section 4).

Rejected: an explicit `transparent` identity field (touches the frozen `FilamentIdentity`
constructor at 17 call sites, the persistence schema and every command, for the same result);
putting `#RRGGBB00` into the status `color` field (the screen's swatch parser accepts only 7
characters and would draw grey; it changes the field's meaning, which the v1 rules forbid without a
schema change); a "Clear" colour name (free text, not comparable).

## 4. Consumers touched

| # | Consumer | File | Change |
|---|---|---|---|
| C1 | Command colour normaliser | `openace/binding/commands.py:78` `normalize_color` | Keep alpha `00`, drop any other alpha (table in §3). Refusal text: `COLOR must be RRGGBB, or RRGGBB00 for clear filament, got ...`. Used by `set_filament` and `patch_filament`, so `OPENACE_SET_FILAMENT` and AFC `SET_COLOR` both gain clear. |
| C2 | Rule normaliser | `openace/domain/purge_rule.py:18` `normalise_colour` | Same table, bare form (`FFFFFF00`). New helpers next to it, the only place that knows the form: `is_clear(c)` (false for unknown), `opaque_part(c)` (drops the clear byte, keeps `""`) and `colour_text(c)` (`clear` in replies). `status_colour` returns the `#RRGGBB` part only. |
| C3 | Purge rule | `purge_rule.py` `_rgb`, `_colours`, `purge_rule` | See §5. |
| C4 | Purge resolver | `openace/coordinator/purge.py` `_same_filament`, `resolve_purge` | No code change: it already compares `normalise_colour` strings, which now differ for clear and white. Log text names clear (§7). |
| C5 | Orca header | `start_parsers.py` `parse_orca_filaments`; `model/expectations.py:113` | No code change: both call `normalise_colour`, which now keeps alpha `00`, so the print's clear filament matches a clear head residue when the slicer's flush table row is picked. |
| C6 | Last-through record | `model/loaded.py` `last_through_record`, `last_through_status`; `model/persistence.py:462` `last_through_from` | Record keeps the 8-digit bare form. Status adds `transparent` (bool; null when unknown). `color` stays `#RRGGBB`. `appearance` is untouched and stays null: it is reserved for finishes (silk, matte) and is not the place for clear. |
| C7 | `openace_ui` filament summary (every `_filament` use: lines 190, 231) | `binding/ui_status.py:138` `_filament` | `color` = `#RRGGBB` part; add `transparent` (false for an empty summary). |
| C8 | Endless spool | `ui_status.py:108` `same_filament_source` | No code change: the signature compares the colour string; clear and white no longer match. Test only. |
| C9 | `openace_editor` filament | `klipper/extras/openace.py:2774` `filament()` | Split as C7. |
| C10 | `printer.openace` inventory and loads | `binding/status.py:18` `_ident` | Split as C7 (`color` `#RRGGBB` + `transparent`), so no status object ever carries 8 digits. |
| C10a | Unknown colour | C6, C7, C9, C10 | `transparent` is `false` whenever the colour is `""` or unreadable (inventory, editor, `_ident`, summaries). It is null only in `last_through` when the whole record is unknown (`known` false, where every field is already null); a known record with an unknown colour has `transparent` false. |
| C11 | `lane_data` | `model/lane_data.py:42` | Publish the stored string: `#FFFFFF00` for clear. Orca keeps it (§2). AFC itself writes `#RRGGBB`; an 8-digit value is valid for Orca's reader, the only `lane_data` consumer of colour we found. |
| C12 | Console and help text | `openace.py:4650` (`OPENACE_STATUS` lines); `set_filament` / `patch_filament` replies; the `RRGGBB` help and refusal strings at `openace.py:3174` (`OPENACE_SET_FILAMENT` help), `:8380` (`SET_COLOR` help), `:8393` (`SET_COLOR` COLOR required), `commands.py:317` and `:346` (refusals) | Show `clear` instead of the hex, e.g. `B1 = Generic PLA clear 210C` (labels, never ids). Help and refusals name both forms: `RRGGBB, or RRGGBB00 for clear filament`. The `OPENACE_STATUS` line also changes from `filament ace1:0:` to `filament B1:`: an intended change under the labels rule, not a side effect. |
| C13 | Docs | `docs/commands.md` (inventory, `lane_data`, `SET_COLOR`, `OPENACE_SET_FILAMENT`), `docs/contracts/openace-status-v1/README.md`, the PURGE-02 design note (§D, "alpha (the wire format has none)") | Updated to this spec. |

Not touched: RFID (`unit_identity.py`, `drivers/status.py`; R2), `additional_colors` (always empty;
a multi-colour clear is not a case), the protocol layer.

## 5. Purge behaviour

**Rule: clear purges as white, on either side, exactly as Orca's `calc_flush_vol`.** In
`_colours`, a clear colour becomes RGB 255,255,255 whatever its recorded RGB. The formula, the
material term, `min_flush_vol`, the multiplier and the minimum prime are unchanged.

**The `identical` test compares normalised colour strings, not RGB tuples.** Today it compares the
sorted RGB lists; with clear mapped to white, that would make white -> clear "identical" again. So:
identical when both materials are known and equal and both colour sets are known and equal as
normalised strings (`FFFFFF00` != `FFFFFF`). The rule normalises its own inputs before comparing
(`normalise_colour` on `color` and each `additional_colors` entry inside `purge_rule`), because
callers and vectors pass raw spellings: the existing vector "identical, material case and spaces
ignored, lower-case hex" compares `1a1a1a` with `1A1A1A` and must stay identical.

Effect, same material, `min_flush_vol` 0, before the openACE multiplier (rule volumes):

| From -> to | Today (clear stored as white) | After |
|---|---|---|
| clear -> clear | 15 (identical) | 15 (identical) |
| white -> clear | 15 (identical, wrong) | 60 (formula white -> white) |
| clear -> white | 15 (identical, wrong) | 60 |
| black -> clear | 560 | 560 (unchanged) |
| clear -> black | as white -> black | unchanged |
| red-tinted clear (`FF000000`) -> white | red -> white (formula on the tint) | 60 (treated as white, as Orca) |

So the only volumes that change are clear against white (15 -> 60) and a tinted clear, which now
follows Orca.

**On the owner's printer.** The ZR-Ultra adapter sets `purge_multiplier` 0.38, `min_flush_vol` 0 and
the 15 mm³ minimum prime (`klipper/extras/openace_adapter_zr_ultra.py:119`). Outside a print the
loaded purge is `max(rule x 0.38, 15)`, so:

| From -> to, same material | Today | After |
|---|---|---|
| white -> clear, clear -> white | 15 mm³ (identical) | 22.8 mm³ (60 x 0.38), about 9.5 mm of 1.75 mm filament |
| clear -> clear | 15 mm³ | 15 mm³ |
| black -> clear | 212.8 mm³ | 212.8 mm³ (unchanged; the owner's calibration case) | In a print, PURGE-03 D1 (`_same_filament`) no longer short-cuts white <-> clear; the
slicer's own table entry is used, and Orca computed that entry with the alpha, i.e. as white -> white
plus Orca's `min_flush_vol` for that filament.

Out-of-print text for the load log (§7) says `colour formula, clear` when either side is clear, so a
person reading it sees why a clear load purged as white.

**Contract fixture.** The rule's input gains a colour form, so the vectors change. Following the
PURGE-03 precedent (directory `purge-rule-v2/` carries schema `openace.purge-rule.v3`), this adds a
new directory `docs/contracts/purge-rule-v3/` with schema `openace.purge-rule.v4`: the v3 vectors plus
the clear vectors of §8 T3. `purge-rule-v2/` stays byte-for-byte as history. WM+ keeps its own copy
of the v2 file (`tests/fixtures/openace/purge-rule-v2/vectors.json` in its repo) and uses only the
material test, so this change cannot break it; it may move to v3 when it next syncs.

`generate_vectors.py` is a separate implementation of the rule (its own `colours`/`rule`, the
`identical` test at `:74`), not an import of `purge_rule.py`. The clear rule is written there as
well: alpha `00` parsed as clear, clear flushed as white, `identical` on normalised strings. The
script's notes change: `colour_format` becomes "bare RRGGBB, either case, or RRGGBB00 for clear (Orca
alpha 0 = transparent, flushed as white); any other alpha byte is dropped"; `not_ported` drops
"Alpha 0 = white has no input here: the wire format has no alpha" and says instead "Alpha 0 = white
is ported (clear); partial alpha is ignored, as in Orca."

## 6. Screen contract (`openace-status-v1`)

Additive only; `schema` stays 1 (a new key, no changed meaning: the v1 rule "changes only when a
field's meaning changes").

- `color` keeps its meaning everywhere: `#RRGGBB` or `""` (or null where it is null today). It is
  never 8 digits in any status object. For clear it is the recorded RGB (normally `#FFFFFF`).
- New `transparent` (bool) beside every filament `color`: every `openace_ui` filament summary (`units[].slots[]` and the other `_filament` rows),
  `openace_editor` `filament`, `printer.openace` `inventory` and `loaded[].identity`,
  and `heads[].last_through` (null when `known` is false).
- Commands: `OPENACE_SET_FILAMENT ... COLOR=RRGGBB00` and `SET_COLOR LANE=... COLOR=RRGGBB00`
  record clear; any 6-digit `COLOR` records an opaque colour (and so un-clears the slot).

**What WM+ must render (WM+ work, not openACE):**

1. Where `transparent` is true, draw the swatch as clear, never as solid white: e.g. the panel
   background with a light outline and a diagonal stripe or checker, the way Orca draws its
   transparent bitmap. Today the native swatch (`lvgl_surface.hpp` `parse_color`) takes `color`
   alone.
2. Where text shows the colour (`openace_view.hpp:142`, `[PLA #FFFFFF]`), show `Clear`.
3. The colour picker (`unified-ui/screens.hpp:117`, 12 presets) adds a **Clear** choice that sends
   `COLOR=FFFFFF00`; the hex entry (`management_commands.hpp:140`, six digits) is unchanged and
   records opaque colours.
4. The status projection (`unified-ui/native/projection.hpp:194-198`, `identity()`) copies only
   `brand`, `material` and `color`. It must copy `transparent` too, or no screen ever sees it.
5. The identity picker's save path (`unified-ui/standalone_backend.hpp:142` and `:487-493` ->
   `WMP_SET_FILAMENT` -> `klipper_extras/wmp_filament_profiles.py:32`) rejects anything but
   `#RRGGBB` ("Color must be #RRGGBB"). It must accept clear (or carry `transparent` beside the
   colour) wherever it writes to openACE.
6. **Resend hazard.** Any client that reads the 7-character status `color` and sends it back
   (an edit that keeps the other fields, a re-save of an unchanged identity) turns a clear slot white.
   WM+ must send `FFFFFF00` (the recorded RGB + `00`) whenever `transparent` is true and the person
   did not pick a new colour.

**Backward compatibility.** A screen that ignores `transparent` sees exactly today's values: `color`
`#FFFFFF`, a white swatch. It stays valid; it only cannot tell clear from white. No status field
is removed or reformatted. Fixtures are regenerated by the code as today; `openace_ui.idle.json` and
`openace_editor.live.json` gain one clear slot so the screen has an example.

No legacy code: old `#RRGGBB` records are already canonical; there is no conversion path.

## 7. User text

Labels only (`B1`, `ACE B`, `Head 4`), never `ace1:0`.

- Command reply: `B1 = Generic PLA clear 210C`; console status line `filament B1: PLA clear 210C`.
- Refusal: `COLOR must be RRGGBB, or RRGGBB00 for clear filament, got 'xyz'`.
- Load log, white -> clear on the ZR-Ultra: `openace: head 4: purge 23 mm3, colour formula, clear, same PLA x0.38`
  (22.8 mm³ printed with the log's `%.0f`).
- No new question, measurement or calibration step for the person.

## 8. Tests

T1 `normalise_colour` / `normalize_color`: `ffffff00` -> `FFFFFF00` / `#FFFFFF00`; `#FFFFFFFF`,
`FFFFFF80` -> 6 digits; `FFFFFF` unchanged; 5, 7, 9 digits and non-hex refused / None. This rewrites
`tests/contracts/test_purge_rule_fixture.py:50-53` (`test_orcas_rrggbbaa_drops_the_alpha_byte`): its
`FF800000` case now keeps the alpha (clear); `#FF8000FF` and `#ff800080` still drop it.
T2 `is_clear`, `status_colour`, `opaque_part`, `colour_text`: 8-digit in, `#RRGGBB` + true out; None or "" in, not clear.
T3 `purge_rule` (new vectors, in both `purge_rule.py` and `generate_vectors.py`): `1a1a1a` vs
`1A1A1A` stays identical; clear -> clear identical 15; white -> clear 60 formula; clear -> white
60; black -> clear = black -> white; `FF000000` -> white = white -> white; clear old with a different
material adds 150; unknown old -> clear = black -> white.
T4 `resolve_purge`: in a print, white head residue + clear sliced filament does not take D1; the
slicer entry is found when the header colour is `#FFFFFF00` and the slot is clear.
T5 `parse_orca_filaments`: `; filament_colour = #FFFFFF00;#ff0000` -> `FFFFFF00`, `FF0000`.
T6 Commands: `OPENACE_SET_FILAMENT UNIT= SLOT= COLOR=FFFFFF00` stores `#FFFFFF00`; `SET_COLOR` with
`FFFFFF00` on a slot keeps every other field; then `COLOR=FFFFFF` makes it opaque; reply text uses
the label and `clear`.
T7 Persistence round trip of a clear identity and a clear `last_through`; an old `#FFFFFF` record
loads unchanged.
T8 Status contract test: walk every status object built in the fixture tests and assert every
`color` matches `^(#[0-9A-F]{6})?$` (or null where allowed) and every filament object with `color`
also has `transparent`; clear slot shows `#FFFFFF` + true; every `""`, null or unreadable colour has
`transparent` false, except an unknown `last_through` (`known` false), where it is null.
T9 `lane_data`: a clear slot publishes `color` `#FFFFFF00`; opaque stays 7 characters.
T10 Endless spool: a white slot and a clear slot of the same maker and material on one head are not
a continuation pair.
T11 Purge vectors: `purge-rule-v2/` byte-for-byte unchanged; `purge-rule-v3/vectors.json` (schema
`openace.purge-rule.v4`) generated, and its vectors pass against `purge_rule`.
T12 Text: help and refusal strings (C12) name `RRGGBB00`; `OPENACE_STATUS` prints `filament B1:`.

## 9. Acceptance

- A1 `OPENACE_SET_FILAMENT` on B1 with `COLOR=FFFFFF00`: `printer.openace` shows B1 `color`
  `#FFFFFF`, `transparent` true; the reply says `B1 = ... clear ...`; it survives a Klipper restart.
- A2 `lane_data` row for B1's tool has `color` `#FFFFFF00`; after an Orca printer sync the filament
  shows Orca's transparent swatch.
- A3 Head with white PLA last through, load B1 out of a print: the log says `colour formula, clear`
  and 23 mm³ (22.8 = 60 x 0.38; about 9.5 mm of filament), not `same filament` and not 15.
- A4 Load B1 again on the same head: `same filament`, minimum prime.
- A5 A WM+ build without this change still renders B1 (white swatch), with no error; a WM+ build
  with it draws a clear swatch and offers Clear in the picker.
- A6 Full gate passes; `purge-rule-v2/` is byte-identical; `purge-rule-v3/` exists with schema
  `openace.purge-rule.v4`.

## 10. Open questions

- **Q1: decided by the owner (2026-12-08): clear purges like white, as Orca does.** On the ZR-Ultra
  white -> clear is 22.8 mm³ (about 9.5 mm) instead of today's 15; black -> clear stays 212.8 mm³.
  The openACE purge multiplier remains the lever if clear prints show tails.
- **Q2: follows Q1.** A tinted clear (e.g. `FF000000`) purges as white, as in Orca; its recorded RGB is
  kept for display only. A person who wants the tint to count records it as an opaque colour.
- Q3 (purge vectors) is settled by the review: new `purge-rule-v3/` with schema v4, v2 kept (§5).

## 11. Revision 2 changes (lead review, approve after fixes)

1. Vectors: new `purge-rule-v3/` (schema v4) after the PURGE-03 precedent, v2 kept as history; WM+
   keeps its own copy, so no WM+ breakage rationale; `generate_vectors.py` gets the clear rule too;
   `not_ported` text updated.
2. Real ZR-Ultra figures (x0.38, min 0, prime 15): white -> clear 15 -> 22.8 mm³ in §5, §7, A3, Q1.
3. WM+ list: projection copy, picker save path, resend hazard.
4. `transparent` false for an unknown colour; null only for an unknown `last_through`; T8 asserts it.
5. §2: Orca's empty-colour spellings.
6. `identical` normalises inside the rule (`1a1a1a` vs `1A1A1A`).
7. T1 rewrites the existing alpha test; C12 lists the help and refusal strings; the `filament B1:`
   relabel is intended.
