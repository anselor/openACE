# RB-36: a take-home leaves the slot in the way while the hub is unknown

Status: rev 4 (tracker RB-36, 2026-12-09): rev 3 (lead decision (i) + (iii); (ii) owner-gated) plus rb34-review's R1,
the failed-load writer, and L1-L3. Base: `wip/int22` at `c207e52`.

## What happened (int-22, 2026-12-09, Head 2)

1. **T2** (A1 → A2): A1 stopped at U 1500 (1466 by the smaller count). Purge 33.3 mm.
2. **OPENACE_UNLOAD HEAD=h1:**
   - A2 stopped at U 1550 (1515).
   - `_pull_home_head` (`slot_distances.py:1745-1773`) located A1, which was CLEAR with `head_mm` 1577, at the now-empty
     sensor (locate:28-31, sensor filament at 08:53:23).
   - `_home_from_sensor` (`:1140`) then took it home: `_pull_back_counts(d, op, head_mm, "home")` commands
     `_rest_command_mm` = 0.9 x 1577, read 1416 by the encoder and 1440 by the motor.
   - The record is near-rest: `{out_mm 0.0, exact, back_mm 1416, back_hi_mm 1440, from_mm 1577}`. Its far end
     is `_rest_upper` = 1577 − 1416 x 0.9 = 302.6.
   - A1's real route is 1619-1632 (H0), so its tip was at about 1619..1632 − 1416..1440 = 179-216 from rest: past
     the ~161 merge, in the shared tube.
3. **T4** (load A4 into the empty head):
   - `_behind_hub(REST)` (`:884-890`) returns `hub is None or _rest_upper <= hub`, and every Head 2 hub is unknown
     (RB-34 rev 3c). So A1 counted as behind the hub and nothing took it back.
   - A4 met resistance five times, at 225, 255, 291, 349 and 396 mm by its own count, and the load stopped at feed.
   - The failure text named A2 but not A1 (`_sibling_evidence`, `:1690-1713`, lists only UNKNOWN or unproven
     CLEAR siblings).

The near-rest record was right: its far end, 302, covers the real 179-216. Only the shortcut "hub unknown ⇒
behind the hub" was wrong. This predates RB-33: the hub-None rule is from rb26-review int-2, and the home
fraction from RB-25 (F1 since RB-34). It first ran on hardware because A1 got `head_mm` at int-21 and rev 3c
left Head 2 with no hub.

## Target (rev 3: (i) + (iii); (ii) owner-gated)

Rev 2's broad rule (every near-rest record "in the way" while the hub is unknown) changed 18 existing behaviours.
Near-rest records with an unknown hub are common: every take-home, every failed-load pull-back home, and every rest
record on a head with no hub. On a swap (head occupied) the localize cannot reach the sensor and ended in its
guard stop. Rev 3 narrows it.

### (i) The failure text names every near-rest sibling that may be past the hub (evidence only)

`_sibling_evidence` (`slot_distances.py:~1779`) also lists every sibling at REST whose record has `back_mm` (an
openACE withdrawal behind it) and whose far end `_rest_upper` is past its hub, or more than `REST_AT_MM` with the hub
unknown. It is a separate list from `_not_proven_clear`, which also decides when the head stops (`:1523`); this list
adds words only, never a stop or a move.
- hub unknown: "A1 was taken home and may still be up to 303 mm out; the merge distance is not known";
- hub known: "A1 was taken home and may still be up to 303 mm out, past its merge at 161 mm";
- no `from_mm` (far end unknown): "A1 was taken home and how far out it still is is not known".

The number is `_rest_upper` (1577 − 1416 x 0.9 = 302.6 → 303). The wording does not depend on `from_mm` (L3).
The causes list stays "A1's filament still in the shared tube; …", with nothing chosen.

### (iii) A take-home from the sensor is "in the way" only where it can be parked

- **The tag** (rev 4: `pulled_home`, covering both writers). It is a new optional parked-record field, a bool, kept
  through a restart, written by:
  - `_home_from_sensor`'s home path (`slot_distances.py:1140`; reached by the Unload's `_pull_home_head` →
    `_localize(home=True)`, and by a selection that knew no clearance);
  - the failed-load pull-back home: `_settle_failed_load` writes `_failed_load_position`'s near-rest record
    (`:~2010-2020`). This is the same mechanism as int-22: A4 is in that state now.

  The plan "rest" record and `_pull_home`'s home pull leave it unset.
  - Persistence (L1): the key is in `_PARKED_KEYS` (`persistence.py:66`) and validated as a bool. It is allowed only
    on an exact at-rest record with `back_mm` and `from_mm`; otherwise it is a `PersistenceError`. It is kept in
    the canonical copy. `loaded.set_parked` (`loaded.py:220`) gains the parameter.
  - **`_localize`'s `restore()`** (R1, `slot_distances.py:1203-1210`) keeps `pulled_home` and `back_hi_mm`. The
    latter was a pre-RB-34 gap. A held stop during the localize of a tagged slot leaves it tagged and still in the
    way.
- **In the way** (`_parked_in_the_way`, and `_pull_home` REST with the hub unknown), only when all of these hold:
  1. the record is tagged `pulled_home`;
  2. the hub is unknown;
  3. the head has another `_rb25` slot (B1 i);
  4. the slot has `clear_mm`, or a usable sibling stretch, so it can always be parked. L2:
     - a sibling's `head_hi − hub + margin` is used as is, with no `/ f`;
     - a sibling's `clear_mm` is used as `clear_mm / f`, since it was lo-learned on its own counts. A pre-RB-34
       value the store already converted then carries `/ f` twice: a longer park, still bounded by U on the larger
       count.
     - Precedence, as `_fallback_floor`: the slot's own `clear_mm` first, then the shortest sibling value.
  5. `_rest_upper` > `REST_AT_MM` (10 mm, as EXACT's `out <= 10` and `hub_check.AT_REST_MM`);
  6. it is not the slot being loaded (B1 ii: its own load finds it at the sensor, so a same-slot retry after a failed
     load is unaffected), and no other slot's filament is in the head.
- Every other near-rest record keeps today's behaviour: with the hub unknown it counts as behind the hub.
- **Taking it back.** `_pull_home(REST)` with the hub unknown localizes it, once per slot per action
  (`_localized_this_action`, reset at the start of `_clear_path_for`). In a selection the localize reaches the
  sensor, and `_home_from_sensor` parks it CLEAR by `clear_mm` (RB-33 ruling (d)), or by the sibling stretch when
  it has no `clear_mm`, U-bounded, recorded CLEAR unproven.
  - Recording an unproven CLEAR for a stretch park is acceptable: an unproven CLEAR is stepped back
    `hub_backoff_step_mm` on resistance (`_rb25c_step_unproven`) and named in the resistance text until a passage
    proves it.
- **Where the localize runs.** Condition 6 keeps a tagged record out of the way whenever another slot's filament
  is in the head, so its localize runs with no other filament recorded in the head.
  - L3, stated plainly: on a retry where the requested slot is itself in transit (a failed load), the sibling's
    localize can meet that filament in the tube. A contact goes to UNKNOWN, and then to the existing guard stop. That
    is safe, and unchanged.
  - Otherwise there is no new guard-stop: after its one localize, a slot that is still in the way is left as it is,
    and only (i) names it.
- **No STOP** (rev 2's B2 is withdrawn): with condition 4 the park always has a distance, so nothing is in the way
  after its localize.

### The failed-load pull-back (rev 4: closed)

A failed-load pull-back home (A4 at int-22) can leave about 10 % of the route (the `_rest_command_mm` share) at the
merge. Rev 4 tags it (`pulled_home`) like the take-home, under the same six conditions. A4 is therefore localized
once and parked CLEAR before another slot of the head feeds.

### (ii) Owner-gated option, not built: an Unload's take-home parks CLEAR when the hub is unknown

With the hub unknown and `clear_mm` known, `_pull_home_head`'s take-home of a sibling found at the sensor would park
it CLEAR by `clear_mm`, U-bounded, instead of going home. That would close the source of the tagged records.
- It departs from the owner rule of 2026-11-30 point 4, "an Unload leaves nothing out of rest".
- With the hub unknown, going home cannot reach rest: it leaves (1 − f) x route (~160 mm) out.
- The owner is being asked. Until they say otherwise, an explicit Unload goes home and (iii) handles the record on
  the next selection.

### Side fixes

- `_unload_and_withdraw` read `recipe["stage"]["target"]` after `_stage_incoming`, whose re-plan can set the stage to
  None (a TypeError at `slot_distances.py:~2285`). The target is now read before.
- The stop wording uses no "by hand" (`test_no_by_hand_text_anywhere_in_the_rb25_code`).

## Fields

- New optional parked-record field `pulled_home` (bool), written by `_home_from_sensor`'s home path and by the
  failed-load pull-back home. It is validated as a bool, on exact at-rest records with `back_mm` and `from_mm` only.
  An older build reading it meets an unknown key, which is an alert, not a halt (REL-02).
- Feature level 14 (the convention for an optional additive field, as RB-34's 13). The three existing tests that
  pin 13 (`test_slot_distances_persist_and_validate`, `test_drying_plans`, `test_tip_profiles`) move to 14.
- `_localized_this_action`: in memory only.
- No status or contract change.

## Tests, in order (each fails on `c207e52` unless marked as a guard)

1. **Replay of today:**
   - Setup: A1 tagged take-home `{out 0, exact, back 1416, back_hi 1440, from 1577, pulled_home}`, hub unknown,
     `clear_mm` 1642, real tip 200; then a load of A2 into the empty head.
   - A1 is localized and parked CLEAR (U-bounded). A2 loads without meeting it.
2. **In the way:** the tagged record is in `_parked_in_the_way` for another slot's load.
3. **The failure text names A1** ("taken home and may still be up to 303 mm out; the merge distance is not known").
4. **Guard:** a clean-rest record, an exact 0 with no `back_mm`, and an UNTAGGED near-rest record are not in the
   way with the hub unknown (today's behaviour).
5. **No `clear_mm`, a sibling `clear_mm` 1300:** the park uses 1300 / f.
6. **Guard:** an explicit Unload still goes home, and writes the tag.
7. **Guard (B1):** a single-slot head, and the slot's own load into an empty head, do not localize.
8. **No usable distance** (no `clear_mm`, no sibling stretch): the tagged record is not in the way. There is no
   localize and no stop, and (i) still names it.
9. **Head occupied:** a tagged record is not in the way (no guard stop), and (i) names it.
10. **Side fix:** a staged swap whose re-plan drops the stage does not raise.
11. **R1:** a held stop during the localize of a tagged A1 leaves it tagged (and `back_hi_mm` kept), and in the
    way at the next selection.
12. **The failed-load writer:** a failed load of A4 (pulled back home), then T1: A4 is localized once and parked
    CLEAR before A1 feeds.
13. **L1:** a restart round-trip keeps `pulled_home`; the key on a non-at-rest record is a `PersistenceError`.
14. **L2:** a sibling's `head_hi − hub + margin` is used with no `/ f`; its `clear_mm` with `/ f`; the slot's own
    `clear_mm` wins.

Each of the 18 existing tests rev 2 changed must pass unchanged under rev 3, or its change is justified by a line
above.
