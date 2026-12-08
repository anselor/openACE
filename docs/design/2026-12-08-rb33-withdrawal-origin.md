# RB-33: where a withdrawal starts — a far origin at the sensor, a near origin that survives a retry

Status: proposed, rev 2 (tracker RB-33, RB-25C spec §9 R7; 2026-12-09): rev 1 plus rb34-review's blockers B1-B3 and
its low item; rev 2b folds in the approval's low notes (f, the far ends as lo x f, the profile's net); rev 2c is the review's
ruling (c) on the far origin (ACE-counted post-clear reverse is credited); rev 2d caps take-home pulls (code
review B1); rev 2e parks a selection-localized slot behind the hub (ruling (d) on N1). Base: `wip/int21` at
`e23428a`. Positions only: no change to how far anything is withdrawn.

## The measurement (int-21, 2026-12-09, Head 2, A1)

Procedure: Unload Head 2, then T1, reading the log (klippy from line 1553).

| step | reading |
|---|---|
| clear edge (head sensor True → False) | extruder travel since tip shaping began −110.0 mm |
| unload try after the edge | extruder 25 mm (ACE encoder 3 / motor 9) |
| ACE withdrawal (plan "clear", stopped at U 1500 by the larger count) | W = 1473 by the smaller count |
| T1 run from where the Unload left A1 to the sensor's trip (`run_mm`, `_rb25c_forward`, smaller count) | F = 1511 |

`F − W = 38 mm`: when the ACE withdrawal started, A1's tip was about 38 mm behind the head sensor. That is the
25 mm post-edge extruder pull plus about 13 mm of count and sensor-hysteresis error.

## The cause

`_withdrawal_origin` (`slot_distances.py:362-372`) puts the tip at the start of the withdrawal at
`head + capture − before`, where `before` (`_reverse_before_clearance`, `:556-562`) is tip shaping's net pull
plus every extruder reverse attempt: 110 + 25 = 135, with capture 35 (`openace.cfg` `[openace_head h1]`). That is
head − 100, against the real head − 38.

`before` counts the extruder's whole reverse since tip shaping began, but most of it happens while the tip is
still past the sensor, between the nozzle and the sensor. Only the travel after the clear edge moves the tip
behind the sensor.

So the model is a valid **near (lower) bound**: the tip cannot be further back than all the reverse taken from
where the capture left it. But it is wrong as a **far (upper)** estimate. It places the tip about 62 mm nearer
rest than it is, and that is the unsafe direction for every far-end record and hub point built on it.

## Target

### 1. Two origins

**f** is `self._fraction()`: the config `rest_withdraw_fraction`, default 0.90, the f every RB-34 bound uses. It is
not `COUNTS_RULE_F`, which only converts persisted records.

- **Near origin (eject side):** `origin_near = head_mm + capture − before`. This is today's
  `_withdrawal_origin(a, head_mm, recipe)`, with `head_mm` the smaller-count route (RB-34 N2). It is a lower
  bound on where the tip is, so anything that commands toward rest from it ends short of rest. The
  `before` term must include the tip shaping's net pull of THIS filament (§2).
- **Far origin (hub side), rev 2c (ruling (c)):**
  `origin_far = head_hi_mm − f x Σ lo(r)`, summed over every ACE-counted reverse `r` since the head sensor last
  went present → clear.
  - `lo` is RB-34's smaller usable count. A reverse with no usable measurement, including a torn encoder count,
    credits 0.
  - The sum restarts at 0 whenever the sensor reads present again (a re-seat).
  - Extruder-only travel credits nothing. `before` (tip net plus extruder attempts) is NOT added back: past the
    edge the tip may have left the extruder gears.
  - An unload try whose ACE assist ran after the clear credits its ACE `lo`: the smaller of its encoder and motor
    lower bounds, both from a clean window. A try that started with the sensor still present (the edge fell
    inside it, or its ACE part ran before the clear) credits nothing.
  - Implementation, in memory only, with no persisted field:
    - the inlet clear edge (the `clear_edge` callback, `unload.py:580-610`) sets `recipe["clear_since"] = True`
      and `recipe["post_clear_lo"] = 0`;
    - each unload try (`_record_try`) that ran wholly after it adds its `lo`;
    - a try that starts with the sensor present clears both.
  - When `head_hi_mm` is absent, `origin_far = head_mm / f − f x Σ lo(r)` (the low item).
  - The far end of every record built on it is `origin_far − W_lo x f`.
  - The near origin, the to-rest command and the hub correction (`origin_near − max(W_hi, W_lo / f) + margin`)
    are unchanged.

In the replay with no post-clear ACE reverse, `origin_far` = 1577 and `origin_near` = 1477, which bracket the real
1539. With the try's ACE 3 / 9 after the edge, `origin_far` = 1577 − 0.9 x 3 = 1574.3.

### 2. The tip shaping's net after a retry (rev 2, B2)

On a UX-07 pause → RESUME, or a dropped link (`unload.py:487-497`, `retry=True`), tip shaping does not run
again. So `recipe["tip_net_mm"]` (set only by `tip_shaping.py:179`) is missing from the new recipe, and
`_reverse_before_clearance` (`slot_distances.py:556-562`) undercounts `before` by ~110 mm, leaving
`origin_near` ~110 mm too far out (the eject-unsafe direction).

- The `_tip_shaped` memory (`unload.py:649-650`, `(old, target, e_position)`) also keeps the shape's
  `net_mm`. When a retry picks the shaped tip up (`unload.py:489-495`), `recipe["tip_net_mm"]` is restored from it.
- When the memory lacks the net, it is taken from the frozen profile: `recipe["tip"]["net_mm"]`
  (`tip_shaping.py:84`, the recipe's own `tr.totals(profile).net_retract_mm`, which the retry carries with its
  frozen `tip`).
- Only when both are missing (no memory and no frozen tip) is the net unknown. The hub correction then learns
  nothing from that withdrawal (§3), and the near-rest uses have no origin.

### 3. Per site

| site | use | origin | route count | effect |
|---|---|---|---|---|
| `slot_distances.py:580-581` `_record_withdrawal` plan "hub" | parked range after a hub-plan withdrawal | upper `origin_far + error − W_lo x f` (RB-34 §3.1); lower `origin_near − max(W_hi, W_lo / f)` | `head_hi_mm` (else `head_mm / f`) / `head_mm` | far end moves out to the truth's side; near end unchanged |
| `slot_distances.py:595-599` plan "rest" record | near-rest record | `from_mm` = `origin_near`; `from_hi_mm` = `origin_far` | `head_mm` / `head_hi_mm` | `_rest_upper` (`:737`) reads `from_hi_mm`, so it moves out |
| `unload.py:836` to-rest command | how far to command home | `origin_near`, then `_rest_command_mm` (x f) | `head_mm` | unchanged when the net is known; after an unknown-net retry, shorter (§2): ends short of rest |
| `adaptive_flow.py:694-698` hub correction | measured hub point | B3: `origin_near − max(W_hi, W_lo / f) + margin`, where W is the occupant's withdrawal (`clearance_observed_mm` lo, `clearance_high_mm` hi). A lower bound on where the tip was for any count error up to f, so the hub is learned short (safe). Not learned when the net is unknown (§2) | `head_mm` | hub point moves toward rest |
| `slot_distances.py:2046-2047` hub correction's parked record | the occupant's range at the commit | far end `origin_far − W_lo x f`, near end `origin_near − max(W_hi, W_lo / f)` (`_set_parked_from_reverse(d, from_mm, back_lo, back_hi, from_lo)`) | `head_hi_mm` / `head_mm` | far end moves out |

The pending correction tuple carries `(source, measured, origin_near, origin_far, W_lo, W_hi)`.

### 3a. Take-home pulls are capped (rev 2d, code review B1)

`_pull_home` takes a parked slot home in three places:
- the REST branch (`slot_distances.py:946-951`): `(upper − hub) / f`;
- EXACT `behind_hub_only` (`:966-972`): `upper − (hub − margin)`;
- BOUNDED `behind_hub_only`: `high − (hub − margin)`.

All three pull `full=True` by the smaller count, sized from the FAR end. With the far origin now honest (at the
sensor), that size can exceed what is out. Head 2 replay, rest plan: `_rest_upper` 381 against a real tip at
≤ 210 from rest gives a 244 mm pull, leaving the tip ≤ −34, out of the ACE (before RB-33 it was 133).

Rule: every take-home pull is capped by the smaller of
- **the record's near end:** for a near-rest record `from_mm − max(back_hi_mm, back_mm / f)`; for EXACT or
  BOUNDED its `low_mm` / `low`. Commanded by the smaller count, so the pull never takes the slot past rest by
  more than the reading error, as the plain "home" pull already does.
- **U on the larger count (RB-34 §6.3), when the record carries how far it was withdrawn from the sensor**
  (`back_hi_mm`): the pull stops when that plus this pull's larger count reaches U, and each command is sized
  as §6.4 (S1).

If after the capped pull the far end is still past the hub, the slot is not taken further blind: it is localized
(`_localize`, as a record too wide to pull on is). A cap of 0 goes straight to localizing.

### 3b. A slot a selection finds at the sensor parks behind the hub (rev 2e, ruling (d) on N1)

After rev 2d, a slot that a selection's hub-jam check (`_clear_path_for`, `home=False`) localized to the head's
sensor went home by `head_mm` (`_home_from_sensor`, `slot_distances.py:1140`). Its rest record's far end is
then about (1 − f²) x route, roughly 300 mm, which is past a hub near rest (Head 2, hub ~161). So every later
action localized it again: a full feed to the sensor and back.

Rule, only when `_home_from_sensor` is reached from `_clear_path_for` (a selection), not from an explicit Unload:
- **With `_rb25(d)` and `clear_mm` known** (`_routes(d)[0]`):
  - withdraw `clear_mm` by the smaller count, stopped by U on the larger count with the §6.3 sizing
    (`_pull_back_counts(..., full=True, bound_hi=U)`);
  - record exactly as plan "clear" does: `_set_parked(d, None, clear=True, unproven=True, back_mm=W_lo,
    back_hi_mm=W_hi)`.
  - When U stops it before `clear_mm`, the record is the same, still unproven. The next passage proves it.
- **No `clear_mm`:** unchanged (home by `head_mm`). This lasts only until the first passage learns `clear_mm`.
- **An explicit Unload** (`_pull_home_head`, `home=True`): unchanged. It goes home (owner decision 2026-11-30,
  point 4).

### 4. Existing records

None need treatment.
- A record built on the old origin comes only from the sites above. Plans "hub" and "rest" and the hub
  correction have not run on this printer since rev 3c dropped every `hub_mm`. Every Head 2 slot is on plan
  "clear", and staging and the correction need a slot at REST or steps past U (RB-34 §6.2 analysis).
- The printer's `saved_variables` (checked read-only 2026-12-09) holds no parked record with `from_mm`,
  `from_hi_mm` or a hub-plan range: three records, two CLEAR and one unknown.
- No marker or migration is added.

### 5. Fields

- The `_tip_shaped` memory gains the net: in memory only, not persisted.
- The parked record's existing `from_mm` / `from_hi_mm` / `low_mm` keep their meaning, and their values improve.
- No status, contract or persisted schema change.

## Tests, in order (each fails on `e23428a`)

1. **Replay of the measurement.**
   - Inputs: tip shaping net 110, an unload try of 25, capture 35, `head_mm` = `head_hi_mm` 1577, W_lo 1473,
     real tip 1539.
   - Expected: `origin_far` = 1577; `origin_near` = 1577 + 35 − 135 = 1477.
   - Then `origin_near` ≤ 1539 ≤ `origin_far`.
   - A second unload try (or a re-seat) grows `before`, which lowers `origin_near`; `origin_far` stays
     `head_hi_mm`.
2. **No `head_hi_mm`:** `origin_far` = `head_mm / f`.
3. **Plan "hub" record:** the far end is `origin_far + error − W_lo x f`, the near end
   `origin_near − max(W_hi, W_lo / f)`. The far end is at or beyond the real tip in the replay.
4. **Plan "rest" record:** `from_mm` = `origin_near`, `from_hi_mm` = `origin_far`. `_rest_upper` reads the far
   one.
5. **To-rest command:** `_to_rest_mm(origin_near)`. A replay at encoder ratios 0.92 / 1.0 / 1.3 ends at or short
   of rest.
6. **Hub correction (B3):** the learned hub is `origin_near − max(W_hi, W_lo / f) + margin`, ≤ the real hub
   point at under-read 0.92 and over-read 1.3. Its parked record's far end comes from `origin_far`.
7. **UX-07 pause then RESUME (B2):**
   - The tip is shaped, the unload pauses after the shape, then RESUME (a retry). `tip_net_mm` is restored from
     the shape memory, so `origin_near` equals the uninterrupted value.
   - With the memory's net missing, it comes from the frozen `recipe["tip"]["net_mm"]`.
   - With both missing, the hub correction is not learned.
11. **Rev 2e (N1):**
    - the int-22 replay: hub 161, `clear_mm` 1618, a selection's localize reaches the sensor → a CLEAR unproven
      record with both counts, and a second check does not localize it again;
    - U binds before `clear_mm` → the same record;
    - no `clear_mm` → home as today;
    - an explicit Unload still goes home.
10. **Rev 2d, take-home caps:**
    - the Head 2 rest-plan replay (`from_mm` 1477, `from_hi_mm` 1577, back 1329 / 1329, hub 161, real tip 210):
      `_pull_home` never pulls the slot past rest, and localizes instead;
    - the hub-plan case (EXACT upper 262, low 33, hub 161, `behind_hub_only`): the pull is at most 33 by the
      smaller count, then the slot is localized.
9. **Rev 2c, post-clear ACE reverse:**
   - the int-21 replay with an unload try reading ACE 3 / 9 after the edge: far = head_hi − 3f, and the far end
     is head_hi − 3f − W_lo x f;
   - extruder-only post-edge travel: far = head_hi;
   - a re-seat to the sensor in between: the sum restarts;
   - a torn encoder count on a post-clear try: credits 0.
8. **Larger-count route:** with `head_hi_mm` above `head_mm` (an over-reading slot), far uses `head_hi_mm` and
   near uses `head_mm`.

## Not in scope

- How far withdrawals go, U, the clearance plans, and the RB-34 counting rules.
- Plan "clear" records: they carry no origin, since "behind the hub" is proven by passage.
