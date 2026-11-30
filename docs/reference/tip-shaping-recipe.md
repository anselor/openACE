# Tip-shaping and purge recipe

| | |
|---|---|
| Recipe version | **v1** |
| Date | 2026-11-30 |
| Source | Wondermaker_plus `r5/rebuild` at `53d7bbe`: `config/live/macros.cfg` (`_TIP_SHAPE_RETRACT`, `_TIP_SHAPE_MOVES`), `klipper_extras/wmp_filament_service.py`, `klipper_extras/wmp_filament_types.py`, `klipper_extras/wm_material.cfg` |
| Status | v1 is exactly the WM+ recipe as shipped at that commit. Nothing is changed. |

Owner decision (TIP-01, 2026-11-30): WM+ and openACE keep parallel tip-shaping implementations,
but every refinement produces one shared recipe. This document is that recipe. WM+ mirrors its
version tag and carries a machine-readable copy; both repositories run a drift test that parses the
JSON block in section 6 and compares it with their implementation.

All E distances are mm of 1.75 mm filament, relative (`M83`, `G92 E0` first). Feedrates are mm/min
as written in the macros (mm/s in brackets). Positive E feeds toward the nozzle; negative retracts.
The moves contain no fan, temperature or dwell commands: temperature is set once before the moves
(section 3), and `M400` barriers are the only waits.

## 1. Moves per class

### pla (default class)
| # | E (mm) | F (mm/min) | Note (from the macro) |
|---|---|---|---|
| 1 | +20 | 400 (6.7) | purge slow: fresh, uniform melt in the nozzle |
| 2 | +10 | 1500 (25) | purge fast |
| 3 | -35 | 3000 (50) | fast pull out of the melt zone |
| 4 | -5 | 50 (0.83) | very slow pull: draws the molten tail into a thin cone |
| 5 | +25 | 1000 (16.7) | re-plunge: re-melt and round off the tip |
| 6 | +15 | 1500 (25) | |
| | M400 | | phase report `before_final_pull`; openACE rollback assist on |
| 7 | -35 | 3300 (55) | second fast pull |
| 8 | -5 | 25 (0.42) | second slow pull, finishes the cone |
| 9 | -100 | 1500 (25) | final extraction: "net -110, with extra travel to clear the gears" |

Forward 70, reverse 180, **net -110**.

### abs
| # | E (mm) | F (mm/min) | Note |
|---|---|---|---|
| 1 | +20 | 400 (6.7) | purge slow |
| 2 | +10 | 1500 (25) | purge fast |
| 3 | -35 | 3000 (50) | fast pull |
| 4 | -5 | 50 (0.83) | very slow pull |
| 5 | +25 | 400 (6.7) | re-plunge (slower for ABS) |
| 6 | +15 | 900 (15) | |
| | M400 | | `before_final_pull`; assist on |
| 7 | -35 | 3300 (55) | second fast pull |
| 8 | -5 | 50 (0.83) | second slow pull |
| 9 | -47 | 1500 (25) | final extraction ("net -57 = stock") |

Forward 70, reverse 127, **net -57**.

### soft (TPU/TPE)
| # | E (mm) | F (mm/min) | Note |
|---|---|---|---|
| 1 | +5 | 600 (10) | small purge |
| | M400 | | `before_final_pull`; assist on |
| 2 | -27 | 2700 (45) | fast pull out of the melt zone |
| 3 | -5.5 | 40 (0.67) | very slow pull draws the cone |
| 4 | -29.5 | 1500 (25) | final extraction |

Forward 5, reverse 62, **net -57**.

### petg (Prusa `*PETPG*`)
Macro variables: `cooling_moves` 3, `cooling_len` 10, `cooling_speed_list` [300, 240, 150],
`stamp_len` 35.

| # | E (mm) | F (mm/min) | Note |
|---|---|---|---|
| 1 | +15 | 400 (6.7) | purge slow |
| 2 | +25 | 1050 (17.5) | ram ("skips a few steps here") |
| | M400 | | `before_final_pull`; assist on |
| 3 | -40 | 3600 (60) | single fast pull |
| 4 | +10 | 300 (5) | cooling move 1 |
| 5 | -10 | 300 (5) | |
| 6 | +10 | 240 (4) | cooling move 2 |
| 7 | -10 | 240 (4) | |
| 8 | +10 | 150 (2.5) | cooling move 3 |
| 9 | -10 | 150 (2.5) | |
| 10 | +35 | 1590 (26.5) | stamping: push the stub back |
| 11 | -35 | 3600 (60) | and pull again |
| 12 | -27 | 1500 (25) | final extraction |

Forward 105, reverse 132, **net -27**.

After the last move every class ends with `M400`, a `done` phase report (forward/reverse as above)
and openACE rollback assist off. With `ACE_ASSIST=0` (direct-spool withdrawal) the assist calls are
skipped; the moves are identical.

## 2. Net retract cross-check

| Class | v1 net (recomputed above) | openACE `NET_RETRACT_MM` (`klipper/extras/openace_printer_zr_ultra.py:137`) | |
|---|---|---|---|
| pla | **110** | **57** | **MISMATCH** |
| abs | 57 | 57 | match |
| soft | 57 | 57 | match |
| petg | 27 | 27 | match |

The openACE comment (`openace_printer_zr_ultra.py:131-133`) derives pla as
`20+10-35-5+25+15-35-5-47 = -57`, "as read on the ZR-Ultra on 2026-09-18". That is today's **abs**
branch; the shipped pla branch ends with `-100` (and re-plunges at F1000/F1500, second slow pull at
F25). WM+'s own header comment says "Net retraction -110 mm PLA". openACE under-states the pla net by
53 mm, which over-states its unload remainder (`auto_unload_recipe`, `total - net`) for pla by 53 mm.
To be fixed in openACE (not in this document): `NET_RETRACT_MM["pla"] = 110`, with its comment, and a
re-check of the pla remainder against `max_extrude_only_distance`.

## 3. Unload temperature

Applied once by `_TIP_SHAPE_RETRACT` before the moves (`M109 S<t> T<slot>`), only when it differs from
the current target by more than 1 °C:

1. Start from `unload_temp_min` = **250**.
2. If a material is known: key = first word of the material name, upper case ("PLA Silk" -> `PLA`).
   If the key is in `unload_temps`, use that value:

   | Key | °C |
   |---|---|
   | PLA, PVA, MARBLE, WOOD | 250 |
   | PETG, PET | 235 |
   | ABS, ASA, HIPS, PA | 280 |
   | PC | 300 |
   | TPU, TPE | 250 |

   Keys not in the table (for example PCTG, PA6, PA12, PP, "UNKNOWN") keep 250.
3. If no material is known and the class is abs: max(250, 280) = 280.
4. `unload_temp_min` <= 0 disables the step (temperature 0 = not set).
5. `TEMP_MIN=` on the call overrides the result.
6. Capped at the heater's `max_temp` - 5.

`CLASS=` called directly skips this whole step and runs the moves at the prepared temperature.

## 4. Class assignment

Material source, in order: `MATERIAL=` parameter; else `wm_material` slot material (the logical slot
mapped to the active physical head; `T=` overrides the slot); else none.

With a material that is not empty and not `Unknown`, by upper-case prefix:

| Rule | Class |
|---|---|
| starts with TPU or TPE | soft |
| starts with PETG or PCTG, or equals PET | petg |
| starts with ABS, ASA or HIPS, or equals WOOD | abs |
| anything else | pla |

Without a material (or `Unknown`), from the active heater's target temperature `t`:

| Rule | Class |
|---|---|
| 225 <= t <= 235 | soft |
| t >= 255 | abs |
| otherwise | pla |

openACE's `_tip_classes` (`openace_printer_zr_ultra.py:485-496`) uses the same prefixes; for
`Unknown` it returns every class (it cannot know the temperature fallback in advance) and treats their
nets as bounds.

## 5. Load purge and material transitions

| Item | v1 value | Source |
|---|---|---|
| Load feed (gear to nozzle) | 55 mm at F400 | `[wm_material] load_feed_mm`, default 55 |
| Load purge, same family | **50 mm** at F400 | `load_purge_mm`, default 50 (1-300) |
| Cross-material purge | **50 mm** at F400 (inherits `load_purge_mm` when not set) | `cross_material_purge_mm`; replaces, does not add to, the load purge (1-300) |
| Hand-fed unload clearance | 50 mm | `HANDFED_UNLOAD_CLEARANCE_MM` |

**Which purge** (`cross_family_purge`): the cross-material purge is used when the previous nozzle
material is unknown, marked `unknown_residue`, has no recorded materials, or any recorded residue is
of a different family. Family (`material_family`): "MATTE PLA" and "PLA+" are PLA; otherwise the first
word of the upper-case name (PLA/PLA Matte/PLA Silk share PLA; PETG and PCTG, ABS and ASA, PA6 and
PA12 stay distinct). A slicer-supplied transition purge takes precedence when present (WM+ docs); v1
has no slicer handoff yet.

**Load temperature on a transition** (`transition_temperature(identity, previous, default_target)`):
1. Previous material unknown: the incoming filament's temperature.
2. Every residue has the same material and temperature fields as the incoming: unchanged.
3. Otherwise take each material's range (`GENERIC_NOZZLE_RANGES`, else the recipe temperature as a
   one-point range, else the spool's min/max): shared range = [max of lows, min of highs].
   - No overlap: target = max(incoming target, the highest low among the residues) ("loading at
     ... with a longer purge").
   - Some residue has no recorded temperature: target = shared low.
   - Every residue's temperature is above the incoming target: shared high.
   - Every residue's temperature is below the incoming target: shared low.
   - Otherwise: incoming target clamped into the shared range.

Generic ranges (°C): PLA, PLA SILK, PLA MATTE, PLA METAL, PVA 190-240; ABS, ABS MATTE, ASA 240-280;
PETG, PETG MATTE, PCTG 220-260; TPU 200-250; HIPS 220-270; PA, PA6, PA12 260-300; PC 260-290;
PP 220-250. Recipe (screen) temperatures: PLA 220, PLA Silk 220, ABS 250, PETG 250, PLA Matte 220,
PLA Metal 220, ABS Matte 250, PETG Matte 250, PVA 220, TPE 230, Marble 220, HIPS 250, TPU 230,
PET 300, Wood 220, ASA 260, PA 260, PC 270, PCTG 260, PA6 260, PA12 260, PP 240.

## 6. Machine-readable recipe

Both repositories' drift tests parse this block. Moves are `[E_mm, F_mm_per_min]`; `"M400"` marks a
barrier (with the `before_final_pull` report and assist-on).

```json
{
  "recipe_version": "v1",
  "source": {"repo": "Wondermaker_plus", "branch": "r5/rebuild", "commit": "53d7bbe"},
  "classes": {
    "pla":  {"moves": [[20, 400], [10, 1500], [-35, 3000], [-5, 50], [25, 1000], [15, 1500], "M400",
                       [-35, 3300], [-5, 25], [-100, 1500]],
             "forward_mm": 70, "reverse_mm": 180, "net_retract_mm": 110},
    "abs":  {"moves": [[20, 400], [10, 1500], [-35, 3000], [-5, 50], [25, 400], [15, 900], "M400",
                       [-35, 3300], [-5, 50], [-47, 1500]],
             "forward_mm": 70, "reverse_mm": 127, "net_retract_mm": 57},
    "soft": {"moves": [[5, 600], "M400", [-27, 2700], [-5.5, 40], [-29.5, 1500]],
             "forward_mm": 5, "reverse_mm": 62, "net_retract_mm": 57},
    "petg": {"moves": [[15, 400], [25, 1050], "M400", [-40, 3600],
                       [10, 300], [-10, 300], [10, 240], [-10, 240], [10, 150], [-10, 150],
                       [35, 1590], [-35, 3600], [-27, 1500]],
             "forward_mm": 105, "reverse_mm": 132, "net_retract_mm": 27,
             "parameters": {"cooling_moves": 3, "cooling_len": 10, "cooling_speed_list": [300, 240, 150],
                            "stamp_len": 35}}
  },
  "class_by_material_prefix": [
    {"prefixes": ["TPU", "TPE"], "class": "soft"},
    {"prefixes": ["PETG", "PCTG"], "equals": ["PET"], "class": "petg"},
    {"prefixes": ["ABS", "ASA", "HIPS"], "equals": ["WOOD"], "class": "abs"}
  ],
  "default_class": "pla",
  "class_by_target_temp": [
    {"min_c": 225, "max_c": 235, "class": "soft"},
    {"min_c": 255, "class": "abs"}
  ],
  "unload_temp_min_c": 250,
  "unload_temps_c": {"PLA": 250, "PVA": 250, "MARBLE": 250, "WOOD": 250, "PETG": 235, "PET": 235,
                     "ABS": 280, "ASA": 280, "HIPS": 280, "PA": 280, "PC": 300, "TPU": 250, "TPE": 250},
  "unload_temp_abs_without_material_c": 280,
  "unload_temp_max_temp_margin_c": 5,
  "load_feed_mm": 55,
  "load_feed_f": 400,
  "load_purge_mm": 50,
  "cross_material_purge_mm": 50,
  "purge_f": 400,
  "handfed_unload_clearance_mm": 50,
  "family_aliases": {"MATTE PLA": "PLA", "PLA+": "PLA"},
  "generic_nozzle_ranges_c": {
    "PLA": [190, 240], "PLA SILK": [190, 240], "PLA MATTE": [190, 240], "PLA METAL": [190, 240],
    "ABS": [240, 280], "ABS MATTE": [240, 280], "ASA": [240, 280], "PETG": [220, 260],
    "PETG MATTE": [220, 260], "PCTG": [220, 260], "TPU": [200, 250], "PVA": [190, 240],
    "HIPS": [220, 270], "PA": [260, 300], "PA6": [260, 300], "PA12": [260, 300], "PC": [260, 290],
    "PP": [220, 250]
  },
  "recipe_temps_c": {
    "PLA": 220, "PLA Silk": 220, "ABS": 250, "PETG": 250, "PLA Matte": 220, "PLA Metal": 220,
    "ABS Matte": 250, "PETG Matte": 250, "PVA": 220, "TPE": 230, "Marble": 220, "HIPS": 250,
    "TPU": 230, "PET": 300, "Wood": 220, "ASA": 260, "PA": 260, "PC": 270, "PCTG": 260, "PA6": 260,
    "PA12": 260, "PP": 240
  }
}
```

## 7. Planned v2 (not yet adopted)

Proposals from WM+'s research note
(`/home/anselor/source/Wondermaker_plus-archive/research-20261130/tip-shaping-and-purge.md`).
**None is adopted. Each needs printer trials on the ZR-Ultra first**; a change becomes v2 only when
the owner accepts it, and then both implementations and this JSON change together.

- **PETG tip** (research "PETG recommendation"): drop the 15 mm pre-purge; ram about 20 mm (v1: 40 mm
  total, with skipped steps); 3 cooling moves, with the stamp moved between them or removed so the
  sequence ends on a cooling move (v1 ends on a hot stamp, the research's most likely cause of
  stringing, untested); unload at 225-235 °C; part fan 255 during the cooling moves. Not 190 °C until
  tested.
- **PLA unload temperature lowered**: v1's 250 °C is above every other source surveyed (210-225 °C);
  NatureWorks/TAPPI advise keeping PLA melt below 250 °C.
- **Owner's purge/temperature transition plan** (research "Owner's plan against the sources",
  "Suggested numbers", partly inferred): overlapping ranges -> the midpoint (PLA/PETG 230 °C), never
  starting below the old material's minimum; no overlap -> start at the hotter material's minimum; keep
  purging while the temperature changes, as small extrusion chunks (Klipper's M109 blocks the queue);
  cold -> hot: push the low-temperature residue out first, extruding slowly once past its minimum.
  Suggested: hot start 40-50 mm, then 5 mm chunks at about 3 mm/s until within ±5 °C of the target
  (cap about 100 mm), then 15-20 mm at the target. The ZR-Ultra hotend's cooling rate is unknown and
  must be measured.
- **Classification fixes** (agreed with WM+ 2026-11-30):
  - With no material set, the temperature fallback classifies a 230 °C PETG print as `soft`; it should
    classify it as `petg`.
  - PCTG uses the `petg` moves but unloads at the 250 °C default because it is missing from
    `unload_temps`; add it with PETG.
  - `recipe_temps_c` PET is 300 °C (inherited from the stock material table); PET belongs with PETG
    (about 250 °C).

The WM+ side tracks these on its R5 item R5-TIP-SHAPE-PER-MATERIAL. WM+ mirrors the v1 JSON at
`docs/reference/tip-shaping-recipe.json` on r5/rebuild, with a drift test (`tests/test_tip_shaping_recipe.py`).
