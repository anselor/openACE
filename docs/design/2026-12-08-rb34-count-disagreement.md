# RB-34: ACE encoder and motor counts disagree; credit each bound by the right count instead of rejecting the move

Status: rev 3e (tracker RB-34, 2026-12-09): rev 3d's blockers closed; S1-S2 and the low item folded in for approval. Rev 3b (accepted, built at 0971af4)
plus §6 rev 3c (hub-side distances survive the relearn) and §6.1 (RB-25C fallback uses the target's E), from the
int-20 Head 2 walk; rev 3d folds in that review's blockers B1-B4 (§6.3-§6.5) and its notes. Rev 3 was approved after fixes F1-F3, which are folded in here; the code review checks them. Base: `wip/rb32` at int-19 `949fa9b`. Line numbers are at that commit.

Rev 3 addresses the second review's N1-N9 and its added tests. The main changes: `reach_mm` and `run_mm` are
eject bounds from `lo`; `head_mm` keeps its name and means `head_lo`, with `head_hi_mm` added only for far-side
readers; every `_distances()` caller has a row; M1 is narrowed to reverse-derived records with a version
marker; f is 0.90.

Rev 2 addressed review findings H1-H4, M1-M5 and L2-L4. Rev 1's premise was that consumers "get the
smaller count with no change at their site", and it was false: aggregates, result rows and
explicit-decoder accounts sit between the driver and the bounds. Every site is now listed in §0 with its
count. L1: the purge wording and `color_name` item moves out to RB-35, a separate spec.

## What happened

Hardware walk int-19, 2026-12-08, Head 2 (a shared hub fed by A1, A2 and A4 of ACE A). T4 loaded A4; T1
began the swap back to A1. Tip shaping and the clear edge were fine. The first 300 mm ACE pull-back of A4
read motor 298 mm (3692 steps) and encoder -389 mm, was rejected ("travel rejected: invalid completed
directional telemetry"), and the swap stopped with a hold. Earlier in the same T4 pair the log had `A4:
reverse decoder 121.0 mm against motor 96.0 mm (ratio 1.26); reported, not acted on`.

The owner confirms that A4's forward readings to the head from one physical start varied by up to
~150 mm (1634 / 1714 / 1787) while it physically returned to within 20 mm of its start. A4's encoder
over-reads in reverse by 1.26-1.3 and is not repeatable forward. The code assumes the reverse encoder
only under-reads, by about 5 %.

## Current behaviour

1. `drivers/telemetry.py:169-174`: every finite move is held to `requested + max(4 x 1.2342,
   0.25 x requested)`, 375 mm for 300. |-389| is outside it, so `record["valid"] = False`. This is a
   strict 25 % band.
2. `telemetry.py:233-242`: `valid is not True` returns a generic "invalid completed directional
   telemetry", and the driver's own reason is lost.
3. `unload.py:362-370`: `UnloadFailure({C.INSPECT})` before anything is credited; `select.py:1913-1915`
   pauses. INSPECT is not retryable.
4. When a move is accepted, the core credits the decoder almost everywhere: `Observation.travel_mm` is
   the signed decoder (`telemetry.py:221-222`). `pair_bounds` and `slot_distances` read the motor from
   `detail`, which the contract says core never reads (`interfaces/types.py:209`). Several accounts sum
   the decoder explicitly (§0).
5. The bounds assume under-reads only. Far-out ends are `from - back x f` with "any read up to 1 / f"
   (f = `rest_withdraw_fraction` = 0.90, `defaults.py:40`; `_rest_upper` `slot_distances.py:667-676`,
   `hub_check.py:95-102`). A 1.3 over-read breaks that bound by ~60 mm on a 300 mm pull-back (389 x 0.90 = 350 credited against
   ~298 real), on the hub-unsafe side.

## The real hazard

Wrong-move attribution is proven separately by session, identity, start handle and timestamp order
(`telemetry.py:225-252`). A stale counter would inflate the motor count too, and here the motor read 298
for 300 commanded. The 25 % band adds nothing.

The hazard is crediting the wrong count to the wrong bound:

- **Far-out end too short (hub hazard).** If the record says a slot is further back than it is, a hub
  check calls it clear while its tail is in the hub. The next slot is then fed into it, which is a hub
  jam. Crediting 389 for a ~298 pull-back is this error.
- **Near-rest end too far out (eject hazard).** If the record says more filament is out than there is, a
  later pull-back trusts it and can take the filament out of the ACE.

## Where A4 is (walk record)

- **Record:** Head 2 `state: unknown, evidence: in_transit_out`, with A4's identity. There is no parked
  record for A4. The slot reads present.
- **Physically, from the log:** the tip passed the head sensor (edge seen), unload try 1 moved encoder 6
  / motor 14, then the ACE pull-back moved 298 (motor) to 389 (encoder). The tip is ~310-400 mm behind
  the head sensor, inside the shared hub-to-head tube, ~1050-1150 mm short of clearing the hub
  (`clear_mm` 1456).
- RB-34 does not change how this is recovered.

## §0 Consumer table

Vocabulary, defined in §2-§3:

- `lo`: the move's least credible travel. `hi`: its most credible travel.
- **far** = the far-out end of a position, which hub checks read. **near** = the near-rest end, which
  bounds how much may still be pulled back (the eject side).
- **progress** = the motion-progress rule.
- A forward move adds to a position and a reverse move subtracts from it. So:
  - far = forward `hi` minus reverse `lo`
  - near = forward `lo` minus reverse `hi`
- Net quantities come in both forms: `net_far = fwd_hi - rev_lo` and `net_near = fwd_lo - rev_hi`.
- `f` stays on reverse-derived far ends as extra margin (§2.5): far subtracts `rev_lo x f`.
- near takes `max(rev_hi, rev_lo / f)`.

| # | file:line | quantity | side | dir | count used (rev 2) |
|---|---|---|---|---|---|
| **Driver and contract** |
| 1 | drivers/telemetry.py:169-174 | 25 % envelope | (validity) | both | evidence only (`envelope_exceeded`, list of str); never sets `valid` False |
| 2 | drivers/telemetry.py:255-266 | 2x+50 torn limit | (validity) | both | per count: marks that count unusable (`unusable_counts`, list of str); rejects only when no decoder is usable (§2.3) |
| 3 | drivers/telemetry.py:221-222 | `Observation` | - | both | `travel_mm` = signed `lo`; new `decoder_mm` (signed), `motor_mm` (magnitude, None for one-counter units); §2.1 |
| 4 | drivers/telemetry.py:233-242 | refusal text | - | both | returns the specific reason (driver's `reason` when `valid` is False) |
| 5 | coordinator/observations.py:37-47 | `_measured_travel` | - | both | unchanged signature; travel = signed `lo`; new helper `move_counts(obs) -> (lo, hi, decoder, motor)` in core |
| **Per-command results** (every result dict that carries `actual_mm` also carries `high_mm`, `decoder_mm`, `motor_mm`) |
| 6 | adaptive.py:744-756 (`_adaptive_backoff_once`) | `actual_mm` | - | rev | `actual_mm` = `lo`, `high_mm` = `hi`; `_note_reverse(decoder, motor)` |
| 7 | adaptive.py:468-476 | progress | progress | rev | `progress.record(amount, lo)`; result `actual_mm` = lo sum, `high_mm` = hi sum |
| 8 | adaptive.py:556-566 (`ace_feed`) | `actual_mm`, `stopped_early` | progress | fwd | `actual_mm` = `lo`, `high_mm` = `hi`; `stopped_early` = "`lo` short by more than `ACE_FEED_SHORT_MM`", both counts printed |
| 9 | adaptive.py:626-636 | backoff aggregate | - | rev | sums `actual_mm` and `high_mm` separately |
| 10 | adaptive.py:656-664 | backoff loop | progress | rev | `progress.record(amount, lo)`; publishes lo sum and hi sum |
| 11 | adaptive.py:136-146, 340-347 (probe) | `travel_mm` | - | fwd | `travel_mm` = `lo`, plus `high_mm` = `hi`, on the probe row; assist slices §2.4 |
| 12 | edge_feed.py (attempt aggregation, `EdgeFeedResult.travel_mm`) | `travel_mm` | - | fwd | `travel_mm` = lo sum; new `travel_high_mm` = hi sum; progress by `lo` |
| 13 | unload.py:280-292 | retract loop | progress | rev | `progress.record(amount, lo)`; a new `high_observed` sum carried beside `MotionProgress.observed` (H1) |
| 14 | unload.py:300-306 | `last_reverse_observation` aggregate | - | rev | publishes `actual_mm` = lo sum, `high_mm` = hi sum, `decoder_mm`, `motor_mm` sums (H1: today it has no motor) |
| 15 | unload.py:362-381 | per-command entry | - | rev | no rejection on band; `actual_mm` = `lo`, `high_mm` = `hi`; replaces ad-hoc `motor_mm` from `detail` |
| **Reverse accounts** |
| 16 | unload.py:680-681 | `reversed_mm` (inlet clearing) | progress | rev | `lo` |
| 17 | unload.py:1319-1322 | `clearance_observed_mm` | far | rev | `lo` sum |
| 18 | unload.py:1323-1325 | `rb25c_w_max` | near (eject bound U) | rev | `high_mm` from #14 (H1: today this is the decoder sum) |
| 19 | adaptive_flow.py:270-276 | `clearance_observed_mm`, w_max | far / near | rev | `lo` / `hi` |
| 20 | adaptive_flow.py:313-318 | preclear `actual` | progress | rev | `lo` |
| 21 | adaptive_flow.py:545-570 | incoming retreat vs `required` | far | rev | retreat credited `lo`; `required` from `source_forward_hi` (#24) |
| 22 | unload_only.py:360-366 | `total` (to-unit pull) | progress | rev | `lo`; text quotes both sums |
| 23 | pair_bounds.py:61-76 `reverse_counts` | (decoder, motor) | ratio, sizing | rev | reads `decoder_mm` / `motor_mm` from the result, never `actual_mm` or `detail` |
| 24 | pair_bounds.py:158 | rows | - | rev | `actual_mm` = `lo`, `high_mm` = `hi`, `decoder_mm`, `motor_mm` (H3: today `actual_mm` here is the decoder while elsewhere it is the credit) |
| 25 | pair_bounds.py:167-177 | `idle` | progress | rev | `lo` (unchanged in effect); text quotes both counts (M3) |
| 26 | pair_bounds.py:326-331 | `rev_max`, `rev_min`, `rev_dec`, `_actual` | near / far | rev | `rev_max` = hi sum; `rev_min` = lo sum; `rev_dec` and `_actual` removed, readers move to `rev_min` |
| 27 | pair_bounds.py:320-323 `_pair_forward` | `pb["forward"]` | far / near | fwd | split: `forward_hi`, `forward_lo` |
| 28 | pair_bounds.py:436-443 | `clearance_observed_mm` / `rb25c_w_max` | far / near | rev | `lo` / `hi` (H3: today the decoder). `clearance_observed_mm` feeds `clear_mm` learning, `start_back_mm`, U and E: all far-side |
| 29 | pair_bounds.py:484-490 `_pair_record_b` | `below` | far | net | `below = rev_lo - forward_hi` (net_far); today `rev_dec - forward` |
| 30 | slot_distances.py:968-982 (locate back-off) | `back` | far / near | rev | `counts["decoder"]` removed; `back_lo` = lo sum, `back_hi` = hi sum (H3) |
| 31 | slot_distances.py:990 | `_set_parked_from_reverse` | far / near | rev | `(point, back_lo, back_hi)` |
| 32 | slot_distances.py:993-995 | bounded record | far / near | rev | far `upper - back_lo x f`; near `lower - max(back_hi, back_lo / f)` |
| 33 | slot_distances.py:996-998 | hub test | far | rev | `upper - back_lo x f <= hub` |
| 34 | slot_distances.py:1158-1167 (stranded) | `set_fed` | near | rev | `fed - max(back_hi, back_lo / f)`; failure text quotes both |
| 35 | slot_distances.py:324-331 `_set_parked_from_reverse` | upper / lower | far / near | rev | upper `from_hi - back_lo`; lower `from_lo - max(back_hi, back_lo / f)` |
| 36 | slot_distances.py:476-489 `_record_withdrawal` "hub" | upper / lower | far / near | rev | upper `origin_hi + error - withdrawn_lo x f` (§3.1; as built since RB-33); lower `origin_lo - max(withdrawn_hi, withdrawn_lo / f)`; `withdrawn_hi` = the clearance's hi sum (new `clearance_high_mm`) |
| 37 | slot_distances.py:312-322 `_withdrawal_origin` | origin | far / near | fwd | far from `head_hi_mm`, near from `head_mm` (= lo) (§3.2) |
| 38 | slot_distances.py:434-456 `_fallback_floor` | retract to clear shared tube | far, capped near | - | other slots' `head_hi_mm - hub_mm + margin`, or their `clear_mm`; then `min(that, d's own head_mm)` when d's `head_mm` is known (N7) |
| 39 | slot_distances.py:372-404 (plan "hub"/"rest") | `path_clear_mm` | far (hub plan) / near (rest plan) | - | hub plan from `head_hi_mm`; rest plan from `head_mm` (`_to_rest_mm`) |
| 40 | slot_distances.py:585-607 (staging) | `forward`, `point` | far / near / progress | fwd | `forward_hi`, `forward_lo`; `point_hi` / `point_lo`; `no_progress` by `lo` |
| 41 | slot_distances.py:611, 620 | `_set_parked(b, point)` on failure | far | fwd | `point_hi` (exact=False, `low_mm` = `point_lo`) |
| 42 | slot_distances.py:624-625 | bounded record after margin back-off | far / near | net | far `point_hi + error - back_lo`; near `point_lo - error - max(back_hi, back_lo / f)` |
| 43 | slot_distances.py:627 `_learn_hub` | hub point | far | fwd | `point_lo - margin - error`: a hub learned short is the safe side, unchanged |
| 44 | slot_distances.py:632-651 | arrived / return | far / near | net | `_learn_head(b, point_lo, point_hi)` (§3.2 gates); `_set_parked_from_reverse(b, (point_lo, point_hi), back_lo, back_hi)` |
| 45 | slot_distances.py:655-664 `_stage_withdraw` | return value | - | rev | returns `(lo, hi)` |
| 46 | slot_distances.py:667-676 `_rest_upper` | far end of a rest record | far | rev | `from_hi - back_lo x f`; the record stores `back_lo` and `back_hi` |
| 47 | slot_distances.py:724-736 `_pull_back` | `total` | progress / near | rev | loop by `lo`; returns `(lo_total, hi_total)`; callers at 753-804 apply far `- lo`, near `- max(hi, lo / f)` |
| 48 | slot_distances.py:1040-1050 `_plain_chunk` | travel | progress / far | fwd | returns `(lo, hi)`; contact test `lo < 0.5 x mm` only with a usable decoder; a torn decoder is a shortfall with no evidence (§2.3, N4) |
| 49 | slot_distances.py:1060-1067 `_probe_chunk` | travel | progress / far | fwd | `(lo, hi)`; contact by `lo` only with a usable decoder (§2.3, N4) |
| 50 | slot_distances.py:1290-1301 | `set_fed` from rows | near | net | `forward_lo - max(back_hi, back_lo / f)` |
| 51 | slot_distances.py:1512-1533 `_note_head_arrival` | arrival interval, run | far / near / eject | fwd | takes `(forward_lo, forward_hi)`: `_rb27_arrival` = (lo + fwd_lo, hi + fwd_hi), exactness judged on that span; `_rb25c_forward` = `(d, forward_lo)` (run is an eject bound, N1) |
| 52 | slot_distances.py:1600-1627 | after-pull-back record | far / near | net | upper `hi + fwd_hi - rev_lo x f`; lower `lo + fwd_lo - max(rev_hi, rev_lo / f)`; rest record stores `from_mm` = `lo + fwd_lo`, `from_hi_mm` = `hi + fwd_hi`, `back_mm` = `rev_lo`, `back_hi_mm` = `rev_hi` |
| 53 | slot_distances.py:1629-1644 `_rb27_after_pull_back` | next start | far / near | net | `(lo + fwd_lo - max(rev_hi, rev_lo / f), hi + fwd_hi - rev_lo x f)` |
| 54 | slot_distances.py:240-252 | head-error explanation | - | - | arithmetic unchanged; comment §6 |
| **Hub check and select** |
| 55 | hub_check.py:38-50 `tip_walk` | `tip`, `far` | far / near | net | returns `(far_hi, net_near)`: far walks `+fwd_hi - back_lo`; near walks `+fwd_lo - back_hi` |
| 56 | hub_check.py:95-102 | leftover of a rest record | far | rev | `frm_hi - back_lo x f`; `(1 - f) x back_hi` |
| 57 | hub_check.py:128-141 `_hub_after_pull_back` | `_hub_next` | far / near | net | as #53 |
| 58 | hub_check.py:155-159 `_hub_stall` | stall range | far / near | fwd | `(track_lo + near_reach, track_hi + far_hi)`; `near_reach` (`tip_reach_near`) is the farthest point the tip reached by the near-side counts (code review L1: amended from the net near position) |
| 59 | hub_check.py:399-416 | pull-back record | far / near | net | upper `hi + fwd_hi - back_lo`; lower `lo + fwd_lo - max(back_hi, back_lo / f)` |
| 60 | select.py:2258-2265 `_fed_mm` | forward sum | near | fwd | `lo` sum; new `_fed_hi_mm` = hi sum |
| 61 | select.py:2267-2287 `_fed_and_not_returned_mm` | `out` | near (pull-back sizing) | net | `fwd_lo - back_hi`, as `net_near` |
| 62 | select.py:2335-2360 | retry pull-back and RB-27 start | near / far | net | `net = tip_reach_near(...)` (the farthest the tip got by the near-side counts, code review L1) for the pull-back command; `_rb27_after_pull_back` gets fwd/rev `lo` and `hi` explicitly (#53) instead of `forward - out` |
| 63 | select.py:2428-2437 `_own_reverse_mm` | reverse sum | - | rev | returns `(lo, hi)`; consumer slot_distances.py:1608 (#52) |
| 64 | select.py:2515-2538 | probe row, arrival | far / near | fwd | row carries `high_mm`; `_note_head_arrival(d, (lo, hi))`; pull-back sized on `lo` |
| 65 | select.py:2769 | `tip_walk` far | far | net | `far_hi` |
| 66 | select.py:2850-2862 (fast leg) | `travel` | far / near | fwd | row carries `lo` and `hi` |
| 67 | select.py:2910-2920 | overfeed retract | progress | rev | `lo`; rows carry both |
| 68 | select.py:3000-3022 (nudge) | `forward`, arrival | far / near / progress | fwd | `forward_lo` / `forward_hi`; `>= 10` by `lo` |
| 69 | select.py:2836 | error by `f` | - | - | unchanged arithmetic; comment §6 |
| 70 | head_identify.py:155-164 | `done` | progress | both | `lo`; `travel < mm / 2` by `lo` |
| 71 | unload.py:243-248 | evidence text | - | rev | "ACE %g mm commanded, encoder %g mm, motor %g mm" from the sums; never "measured by the ACE encoder" as the credit |
| 72 | klipper/extras/openace.py:8130-8166 (`UNIT_FEED`/`UNIT_RETRACT`) | answer text | - | both | prints both counts and which is credited (`lo`); UNIT_FEED is the route-measuring tool |
| 73 | edge_feed.py:83-90 `MotionProgress.refusal` | no-progress text | - | both | quotes commanded, the encoder sum and the motor sum (today: commanded and encoder only) |
| **Eject bounds from forward runs (N1)** |
| 74 | slot_distances.py:1672-1681 `_rb25c_run` | `run_mm` | eject | fwd | `forward_lo` (from #51) |
| 75 | slot_distances.py:1683+ `_rb25c_after_commit` | `reach_mm` ("longest run to head") | eject | fwd | from `forward_lo` / `point_lo`, never `point_hi` |
| 76 | slot_distances.py:196-209 `_retract_bound` | `max(run, start_back, reach)` | eject | - | all `lo`-learned (#74, #75, #29 for `start_back_mm`); unchanged arithmetic |
| 77 | pair_bounds.py:220-235 `_rest_anchored_bound` | U sources 1-2: `run x 0.92`, `head_mm - grip` | eject | - | `run` lo (#74); `head_mm` (= lo) |
| 78 | pair_bounds.py:237-251 `_slot_bound` | U start source (`reach`) | eject | - | `reach` lo (#75) |
| 79 | slot_distances.py:1313-1316 `_reseat_through_pair` | `rb25c_cap`, `rb25c_step_cap` = reach | eject | - | `reach` lo (#75) |
| 80 | slot_distances.py:1317 `_reseat_through_pair` | `rb25c_w_max = total x r_max` | eject | rev | `found` carries the found record's `back_hi_mm`; `w_max` = that hi sum; `total x r_max` only when no hi sum exists (one-counter unit) (N8) |
| 81 | slot_distances.py:1332-1337 `_found_withdrawal_mm` | `min(clear, reach)` | far, capped eject | - | `clear_mm` (lo, far) capped by `reach` (lo, eject) |
| 82 | pair_bounds.py:279-289 `_pair_begin` | `rb25c_w_max` when nothing booked: `w x r_max` | eject | rev | the recipe's real hi sum (`clearance_high_mm`, #36) when present; `w x r_max` only when none exists (N8) |
| 83 | pair_bounds.py:262-275 `_pair_floor` | `U_B - back_mm x r` | eject | rev | `U_B - back_hi_mm` when the record has it; `back_mm x r_max` only for a record without it (N8) |
| 84 | pair_bounds.py:194-217 `_expected_clear` (E) | `head - hub + margin` of every head slot | far | - | `head_hi_mm - hub_mm + margin`; `clear_mm` unchanged (N2) |
| **Every other `_distances()` head reader (N2: `head_mm` is `head_lo`; `head_hi_mm` only where listed)** |
| 85 | pair_bounds.py:228 | U source `head_mm - grip` | eject | - | `head_mm` (lo) (same as #77) |
| 86 | slot_distances.py:211-229 `_learn_hub` | gate `new >= head` | - | - | against `head_mm` (lo): a hub at or past the shortest route is ignored |
| 87 | slot_distances.py:231-259 `_learn_head` | gates and update | - | - | the existing rules run on `measured_lo` against `head_mm`; `head_hi_mm` = max(stored, `measured_hi`) and is reset only with the record (hi only grows) |
| 88 | slot_distances.py:504-520 `_plan_stage` | staging budget `head - start` | near (stays short of the head) | - | `head_mm` (lo) |
| 89 | slot_distances.py:811-830 `_localize_budget` | `min(budget, head_mm)` | near (never past where it may be) | - | `head_mm` (lo) |
| 90 | slot_distances.py:900, 931-932 (localize arrived) | home | near | - | F1: the filament is AT the sensor, so the position is exact. Home directly by `head_mm`, as the EXACT branch does (`slot_distances.py:775-786`), with no span test and no `_localize`. The rest record is `from_mm = head_mm`, `from_hi_mm = head_hi_mm` (or `head_mm`) |
| 91 | slot_distances.py:458-463 `_longest_other_route` | arrival cap | cap | - | `head_hi_mm`: a cap must not cut a real arrival short; the head sensor stops the feed |
| 92 | slot_distances.py:1430, 1441 | known/unknown test | - | - | `head_mm is None` (lo); `_localize` then follows #90 |
| 93 | slot_distances.py:1539 `_log_under_read` | calibration log | evidence | - | `head_mm` (lo) and `head_hi_mm` both printed |
| 94 | slot_distances.py:1789 | "head known" test | - | - | `head_mm is None` |
| 95 | slot_distances.py:1844 `_arrival_length` | remaining fast travel | near (stop short of the sensor) | - | `head_mm` (lo) |
| 96 | hub_check.py:309-314 | probe budget | cap | - | `head_hi_mm`: the probe must be able to reach the sensor, or a budget stop reads as a stall |
| 97 | hub_check.py:345-357 | arrived: learn, home | near | - | learn as #87 under the F1 gate; home as #90 |
| 98 | hub_check.py:429-430 `_stall_reference` | "short of the head" ranges | evidence | - | widened: `(head_mm - ra[1], head_hi_mm - ra[0])` |
| 99 | select.py:815 (runout case a) | tail search length | far (the tail must be cleared) | - | `head_hi_mm`; capped as today by `RETAINED_PURGE_MAX_MM` |
| 100 | select.py:2234 | "stalled near the head" (0.85 x learned) | - | - | `head_mm` (lo) |
| 101 | select.py:2370 | pull-back home after a failed attempt | eject | - | `head_mm` (lo); the RB-27 arrival fallback takes `_rb27_arrival` lo |
| 102 | select.py:2405-2415 | next start anchored at the head | far / near | - | range: anchor lo = `head_mm`, anchor hi = `head_hi_mm` |
| 103 | head_identify.py:106 | hub only | - | - | unchanged (reads `hub_mm`) |
| 104 | adaptive_flow.py:670; hub_check.py:160, 177, 181; slot_distances.py:680, 744, 1188 | hub only | - | - | unchanged |
| **Other N8 rows** |
| 105 | select.py:897-901 | `clearance_observed_mm` from a rest record's `back_mm` | far | rev | `back_mm` (lo) |
| 106 | select.py:917-923 | `_stage_withdraw` result as clearance | far | rev | the tuple's `lo` (#45) |
| 107 | edge_feed.py:401-412, 427-433 (edge feed chunk) | progress | progress | fwd | F2: a chunk with a usable decoder records `lo`. A chunk whose decoder is unusable records neither progress nor no progress (no `progress.record`), so it never reaches the `STALL_MOVES` contact verdict. The loop ends on its budget as BUDGET_EXHAUSTED, never contact. `observed_forward` adds `lo` (0) |
| 108 | select.py:3182-3192 `_capture_feed` and capture_feed callers | capture travel | - | fwd | F3: core requests decoder-only counts for capture moves (`lo = hi = |decoder|`; the motor is evidence), because the driver cannot tell a capture feed from any other feed. `_measured_travel(..., decoder_only=True)` |

The implementer may find more sites; each is added to this table under the same rules before code.

## §1 No distance band as a validity gate

Delete the envelope verdict (`telemetry.py:169-174`). The envelope is still computed, and the counts
outside it are listed in `envelope_exceeded` as a list of str (L2; never a set, since it reaches status
JSON). `valid` stays True. Nothing stops on an over-read, an under-read, or a disagreement alone.

## §2 The unit contract

### 2.1 Observation

`interfaces/types.py` `Observation` gains `decoder_mm: Optional[float]` (signed, + toward the head) and
`motor_mm: Optional[float]` (magnitude). Both are None for a unit that reports no such counter. Core reads
these fields, never `detail` (M2). `travel_mm` stays signed in the move's direction, and its magnitude is
`lo`. The docstring states this.

### 2.2 lo and hi

Core helper `move_counts(observation)` defines them for one measured move:

- Both counters usable: `lo = min(|decoder|, motor)`, `hi = max(|decoder|, motor)`.
- One-counter unit (`motor_mm` None): `lo = hi = |decoder|`. Bounds keep `f` as today.

### 2.3 Unusable counts (H4)

A count is unusable if it is finite but past the torn-read limit (`2 x requested + 50`,
`telemetry.py:259`, applied per count). It is reported in `unusable_counts` (list of str).

**Non-finite counts still reject the whole record (N4).** A missing, bool or non-finite field makes the
record invalid at `telemetry.py:150-157`, and `_observation_refusal` refuses it at `:252-254`. RB-34 keeps
both: a non-finite value is a wire fault, not a count to work around.

**Order (N9).** The per-count torn test runs before the wrong-direction test (`telemetry.py:270`). A torn
decoder is marked unusable first, and the direction test reads only a usable decoder. A torn decoder of
the wrong sign is therefore a torn count, not a wrong direction.

- **Decoder unusable, motor usable.** The motor is unsigned and blind to slip, so it never stands in for
  the filament. `lo = 0`: progress, far ends and clearance credit nothing. `hi = motor`: the motor may
  serve the near and eject bounds.
  - **Reverse:** this is a no-progress move, with the loop's own limit (below).
  - **Forward probe or feed (N4):** this is a shortfall with no evidence. It is retried and is never
    contact or "met resistance", because nothing was measured to say the filament stopped.
    `slot_distances.py:1066` (`travel < 0.5 x mm`), `adaptive.py:350-356` and the pair's contact test
    read contact only from a usable decoder.
- **Motor unusable, decoder usable.** `lo = hi = |decoder|`, plus the `f` margins as for a one-counter
  unit.
- **Neither usable.** The observation is rejected, as today.

**Which loop stops when (N4).**
- The pair's sized reverses (`pair_bounds.py:167-177`, `_sized_reverse`) pause after
  `NO_PROGRESS_COMMANDS` = 2 in a row.
- `MotionProgress` loops (the unload retract loop `unload.py:270-306`, the adaptive back-off loop
  `adaptive.py:640-664`, edge feeds) report no progress after `STALL_MOVES` = 5 in a row
  (`edge_feed.py:29`).
- The to-unit pull (`unload_only.py:360-366`) keeps its own 10 mm rule, by `lo`.

**Motor length vs steps (L4).** `motor_mm` is the length count. The steps count, divided by
`STEPS_PER_MM`, is a cross-check. When the two differ by more than max(2 mm, 5 %), both are reported
(`motor_counts_disagree`) and `motor_mm` is the larger of the two. The motor only ever raises `hi` and
caps `lo` from above, so the larger is the safe choice.

### 2.4 Assist slices (M4)

Moves with kind "assisting", requested None and use `UNLOADED_PROBE` keep today's rule: `lo = hi =
|decoder|` with the sampler's watched floor. The motor values on an assist slice are evidence only,
because the motor counters across an assist restart are not qualified (`runtime.py:324-336`, burst
experiment). `REGULATED_PULL` stays rejected.

Residual risk: a decoder over-read on an assist probe still overstates the near end. The slot-empty flag
(§7) is the stop for that, as today.

### 2.5 Why `f` stays (M5)

Far ends after a reverse keep `from - rev_lo x f`, with f = `rest_withdraw_fraction` = 0.90
(`defaults.py:40`).

**The assumption (N5).** The motor count is at least the true travel, because the ACE's motor turns for
every millimetre it moves the filament and more when its gear slips. It holds only for moves the ACE
drives with the extruder idle: feeds, pull-backs, probes and back-offs. It does not hold for:
- capture (the extruder pulls while the ACE assists);
- assist slices (§2.4), where the extruder or a buffer can move filament the motor did not.

On those moves the motor is evidence only, and `lo = hi = |decoder|`.

Under the assumption, `lo` exceeds the true travel only when the decoder over-reads and the gear slips in
the same move. `f` covers up to 1 / 0.90 = 1.11 of that combined error, and it covers one-counter
units.

**Guard for a joint counter restart (N5).** If both counters restart in one move, both under-report. On a
move that completed with `MOTION_DONE`, `hi = max(hi, commanded)`: the ACE reports done only after driving
the whole command. This applies to the reverse near/eject side and, per the reviewer's optional point,
to the forward far end. `lo` is unchanged, so progress and the reverse far end do not gain from it.

`rest_withdraw_fraction` keeps its value: commanding a share of a withdrawal still ends at or short of
rest under an over-read.

## §3 Which count feeds which bound

### 3.1 Direction table

| move | far end (hub safety) | near end (eject) | progress |
|---|---|---|---|
| reverse | subtract `lo x f` | subtract `max(hi, lo / f)` | `lo` |
| forward | add `hi` | add `lo` | `lo` |

- Hub clearance learned in reverse (`clearance_observed_mm` -> `clear_mm`, `start_back_mm`) uses `lo`:
  a slot is called clear only once the smaller count says so.
- The eject bound (U, `rb25c_w_max`, any "remaining = route - withdrawn" cap) uses `hi`.
- Progress uses `lo` everywhere. A slipping gear turns the motor and moves nothing, and a short move is
  still progress. Stops come only after 2 in a row (pairs) or `STALL_MOVES` = 5 (`MotionProgress`).
- Run and reach (`run_mm`, `reach_mm`) are eject bounds and use the forward `lo` (N1).

### 3.2 Learned distances in both forms (H2)

- **`head_mm` keeps its name and means `head_lo`** (N2): the route to the head's sensor, learned from a
  run's `point_lo`. Every reader in §0 not listed below keeps reading `head_mm`. It must not overstate
  what is out.
- **`head_hi_mm` (new, optional)** is learned from `point_hi`, and only grows: `max(stored, measured_hi)`.
  It is reset only with the record. Readers: the hub plan (#39), `_withdrawal_origin`'s far end (#37),
  `_fallback_floor` (#38), E (#84), arrival records (#90, #97), the arrival caps (#91, #96), the runout
  tail search (#99), the head anchor's far end (#102), and the stall reference (#98). When it is
  absent, these readers use `head_mm`, as they do today.
- `_learn_head` / `_learn_hub` gates are defined on `head_mm` (lo) (#86, #87).
- **Exactness of an arrival (code review H3, amended 2026-12-08).** Whether an arrival is exact, a narrow range or
  too wide is judged on the START's own uncertainty only (`start_hi - start_lo`), never on the gap between the
  forward's two counts: that gap is not uncertainty about the route, and including it meant a slot whose
  counts disagree by more than about 6 % (A4) never learned its route. Under that one gate, `head_mm` is
  learned as `start_lo + forward_lo` and `head_hi_mm` as `start_hi + forward_hi`, each by its own count.
- **F1 gate for `head_hi_mm`:** it is learned only where `head_mm` is learned under the same gate. That
  means a narrow arrival range (at most 2 x margin, `slot_distances.py:1786-1800`), or an arrival from a
  clean or near rest (`_learn_head`'s own rules). `head_hi_mm` never grows from a wide range.
- `hub_mm` is learned from `point_lo - margin - error` (short is safe), unchanged.
- `clear_mm` comes from `clearance_observed_mm` (`lo`): far.
- **`reach_mm` and `run_mm` are eject bounds (N1)**, from `forward_lo` / `point_lo`. Their readers:
  `_retract_bound`, U sources 1 and 3 and the start source, `_reseat_through_pair`'s caps, and
  `_found_withdrawal_mm` (#74-#81).
- `_route_hint` (`slot_distances.py:1787`) already holds `(lo, hi)`: it takes `point_lo` / `point_hi`.

**`_fallback_floor` (N7).** It must clear the hub, so it takes the other slots' far-side stretch
(`head_hi_mm - hub_mm + margin`). That stretch came from other slots. When d's own `head_mm` is known, the
floor is capped by it: a withdrawal longer than d's own proven route could pull d out of its unit, and
d's own route is the eject-side fact. U still caps the withdrawal on `hi` as before.

## §4 Reporting

- `_note_reverse` becomes `_note_counts(d, direction, commanded, decoder, motor)`. It covers every
  measured move, forward and reverse, inside or outside a pair. It reports once per slot per operation
  when the ratio is outside `RATIO_REPORT_BAND`: label, commanded, both counts, ratio, and "credited by
  the smaller count". This is evidence only, with no verdict and no pause. The ratio table that sizes
  reverse commands (`_r_max`) is unchanged.
- Every refusal passes the specific reason up (#4).
- Every no-progress text quotes the encoder and the motor (#25, #73) (M3). A dead motor (0) with a moving
  decoder is no progress by `lo`. That is hub-correct, and the text shows the operator both numbers.
- User text uses labels (A4, Head 2). `unload.py:369` (`old.unit:old.slot`) and the `%s:%d` texts in
  `adaptive_flow.py:547, 566` change to labels.
- New status fields (`envelope_exceeded`, `unusable_counts`, `motor_counts_disagree`) are lists of str or
  plain bools, never sets (L2).

## §5 Corrected comments

Replace "the ACE under-reads reverse travel (about 5 %)" with: "the ACE's encoder and motor counts can
disagree in either direction: reverse under-reads to about 0.92 and over-reads to about 1.3 have been
measured (A4, 2026-12-08), and forward readings from one start have varied by about 150 mm. Credit the far
end and progress by the smaller count, the eject side by the larger."

Sites: `edge_feed.py:20`, `adaptive.py:427`, `adaptive_flow.py:504`, `hub_check.py:96-97, 128, 399`,
`defaults.py:37-39`, `slot_distances.py:42, 59, 80-82, 234-236, 325-328, 670-672, 741, 993, 1631-1633`,
`select.py:2343, 3076`, `persistence.py:180`, `klipper/extras/openace.py:8130`,
`klipper/extras/openace_printer_zr_ultra.py:184`, `unload.py:381-385`, and `types.py:209` (the
`detail` sentence).

## §6 Persistence (M1)

- **Rev 3c replaces the rev 3b fingerprint bump** (`"slot-distances-v1"` -> `"slot-distances-v2"`,
  `slot_distances.py:130`). Live int-20 (2026-12-09 02:50, Head 2): the bump made every Head 2 route
  unreadable, A4's `clear_mm` 1456 among them, so the unload fell to the 900 mm `retract_mm` floor, credited
  892 by the smaller count (1142 by the larger), and A4's tail stayed ~230-270 mm into the shared tube; the
  pair then stopped on clearance. The bump threw away a hub-side distance that is safe to keep.
- The distance record keeps `head_mm` (lo) and gains optional `head_hi_mm` (N2).

### §6 rev 3c: which persisted distances survive

**Versioning split.** The fingerprint goes back to describing the route's geometry only: its string returns
to `"slot-distances-v1"` (the tuple is otherwise unchanged), so a record learned before RB-34 matches again
when its route has not changed. The counting rule moves to the record itself, as for parked and load records:
every slot-distance record written by RB-34 code carries `"counts": 2`. A record without it is read field by
field under the table below (no key-presence test; the marker and the field decide). The next write of the
record carries the marker and only the fields it then holds.

**The `/ f` lives in the store, once (rev 3d, B3).** The store's readers (`read_slot_routes`) return an unmarked
record's `clear_mm` already adjusted, `ceil(clear_mm / f)`, and the first write that marks the record stores that
adjusted value under `"counts": 2` (`slot_distance_candidate`, whatever field the write is for: `_learn_hub`,
`_learn_head`, `_write_routes`). Core sees one value everywhere: the plan, E's other-slot terms, the fallback,
`_found_withdrawal_mm` and `_rb25c_after_commit`'s raise test (`value > clear`, `slot_distances.py:1690-1703`)
all compare against the adjusted number, so a later write never stores the raw 1456 as if it were marked.

**Records with the rev 3b fingerprint** (`"slot-distances-v2"`, written by 0971af4 / int-20 builds) no longer
match and are not read: they are relearned, which only loses a distance (safe). **Rollback:** a build before rev
3d reading a marked record meets the unknown key `counts` on a slot distance, which the state document reports as
an unknown-key alert, not a halt (`persistence.py:345-372`, REL-02 rule).

**Hub-safety argument for `clear_mm`.** `clear_mm` is the withdrawal from the head's sensor at which a
passage proved the slot clear of the hub (learned at the commit, `_rb25c_after_commit`); before RB-34 it is
the encoder sum `W` at that moment, when the slot had really moved `R = W / r_learn` (`r_learn` = encoder /
true travel then). Re-applied, the withdrawal runs until its credited count reaches the target, and the
credit is now `lo = min(encoder, motor)` (§2.2), which never exceeds the true travel under §2.5 (motor >=
true; the joint over-read is `f`'s case). So the true withdrawal is at least the target:
- a slot whose encoder over-read when `clear_mm` was learned (`r_learn` > 1, A4) now withdraws `W` true,
  more than the `W / r_learn` that cleared: hub-safe, by the over-read;
- a slot whose encoder under-read then (`r_learn` < 1, down to 0.92 measured) needed `W / r_learn`, more
  than `W`. So an unmarked `clear_mm` is re-applied as **`clear_mm / f`** (f = 0.90, `defaults.py:40`),
  which covers any `r_learn` >= f.
The eject side: the withdrawal is capped by U on the larger count (§6.3, which rev 3d makes true at every
withdrawal), and a `clear_mm` never stands in for a route length. **When U binds before the target**, the slot
is not proven clear of the hub: it stopped where its bound says, not where its clearance says. The incoming load
is then protected only by the swap pair's own 80 mm rule (§3.4.1 of the RB-25C spec), and the record stays
unproven until a passage at the commit.

**Every persisted field after the upgrade** (an unmarked record, i.e. written before RB-34):

| record | field | fate | why |
|---|---|---|---|
| slot distance | `head`, `unit`, `slot`, `fingerprint` | kept | identity; geometry-only fingerprint (above) |
| slot distance | `clear_mm` | **kept**, read and first re-written as `ceil(clear_mm / f)` | hub-side, retract direction (argument above; B3) |
| slot distance | `hub_mm` | dropped (read as None) | forward-learned from staging: an encoder over-read puts the hub too far out, which would call a slot behind the hub when it is not |
| slot distance | `head_mm` | dropped | eject-side (route length; N1) |
| slot distance | `reach_mm` | dropped | eject-side (N1) |
| slot distance | `head_hi_mm` | (absent before RB-34) | - |
| parked | per kind, N3 (below) | unchanged from rev 3b | - |
| load | `run_mm`, `start_back_mm` | dropped (M2) | eject-side |
| load | `fed_mm` (in transit) | **dropped** (rev 3c, added to M2) | forward-learned "how far it is out", which sizes a pull-back: eject-side |
| load | `state`, `destination`, `identity`, `evidence`, `cause` | kept | not count-derived |
| strands, last_through, tip_profiles, drying, dryer_derated, identities, units | all | kept | not count-derived |

A marked record (`"counts": 2`) is read as written, `clear_mm` at face value.
- **Parked records (N3).** These are not fingerprinted. Every parked record written by RB-34 code carries
  an explicit marker, `"counts": 2`. On load, a record without the marker is handled by its kind. Only
  records whose far end came from a reverse count change.
  - **Invalidated** (loaded as an unknown point, `out_mm` None):
    - EXACT with `approx` (a range from a reverse reading);
    - BOUNDED (`low_mm` from a reverse reading);
    - a near-rest record with `back_mm` (`out_mm` 0.0 plus `back_mm`: `_rest_upper` reads its far end
      from the reverse).

    The existing unknown-point flow ("parked at an unknown point; taking it back before anything else
    moves") locates each one once before another slot of its head moves.
  - **Kept, `back_mm` dropped:** CLEAR records. "Behind the hub" was proven by passage, not by a count.
    The dropped `back_mm` was the decoder count (it feeds `_pair_floor`, #83), so `_pair_floor` falls
    to 0, which is its no-count case.
  - **Kept as is:** clean-rest marks, forward-only EXACT records (no `approx`, no `back_mm`), and zero
    records.
  - The rule reads `counts` and the kind. It does not test for the presence of any count field.

### §6.1 RB-25C fallback: the target's E before `retract_mm` (rev 3c)

`_fallback_floor` (`slot_distances.py:494-516`, chosen at `:459`) is the departing slot's plan withdrawal when
its own route is unknown. Today it is the shortest of the head's other slots' shared stretches
(`head_hi_mm - hub_mm + margin`, or their `clear_mm`), never below `retract_mm` (900). With nothing measured on
the head it is 900, too short for Head 2's ~1450 mm routes (int-20).

Rev 3c order:
1. the slot's own `clear_mm` (plan "clear", unchanged; an unmarked one as `clear_mm / f`, §6);
2. the head's other slots' shared stretch or `clear_mm` (unchanged);
3. **the target's shipped `expected_clear_mm` (E) for the head**, when neither exists (new; plan "expected");
4. `retract_mm` only when the target ships no E either.
The plan withdrawal is credited by the smaller count and capped by U on the larger (§6.3), and it is never below
`retract_mm`. E is read only through the existing hook (`printer.expected_clear_mm(head)`); core keeps no
printer values.

**Plan "expected" is unproven, as "fallback" is (rev 3d).** `clearance_known` is False for it
(`_plan_withdrawal`, `slot_distances.py:453`), and `_record_withdrawal` (`slot_distances.py:534-575`) takes the
fallback branch for it: position unknown, with `back_mm` / `back_hi_mm` (it bounds a later localization). It
becomes CLEAR only by a passage at the commit (`_rb25c_after_commit`), which also learns `clear_mm` from the
withdrawal (with `CLEAR_MARGIN_MM`, as for any plan whose clearance was not known).

**ZR-Ultra values** (`klipper/extras/openace_printer_zr_ultra.py:175-187`, `ROUTE_DEFAULTS["h1"]`, read through
`expected_clear_mm` :254, `route_mm` :261, `interim_occupant_bound_mm` :267): Head 2 (`h1`) only;
`expected_clear_mm` 1500 (interim, int-13), `occupant_bound_mm` 1700 (interim fallback), `route_mm` A1 1600,
A2 1650, A4 1625. U per slot is `route_mm - FEEDER_GRIP_MARGIN_MM` (100): A4 1525. Heads 1, 3 and 4 ship none, so
there the order ends at `retract_mm` as today.

### §6.2 The printer's state for the next walk (checked read-only, 2026-12-09)

- `saved_variables.cfg` was last written 02:51:19, the end of int-20's T1; the klippy log has no openACE
  selection or unload after it.
- A4's route record is on disk unchanged: `h1<-ace0:3` hub 161, head None, `clear_mm` 1456, `reach_mm` 1649,
  its v1 fingerprint (the same record int-19 read). With §6 rev 3c it is read again: `clear_mm` 1456 (as
  1456 / 0.90 = 1618), hub and reach dropped. A1 (`clear_mm` 1477) and A2 (1499) likewise.
- Parked: A4 unknown with `back_mm` 892 / `back_hi_mm` 1142 (marked, kept); A2 CLEAR. Load record: Head 2 in
  transit, A1, `fed_mm` 0 (marked).

**Expected behaviour of the next T1 (load A1 into Head 2), rev 3c built:**
1. A4 is parked at an unknown point: it is located first ("taking it back before anything else moves"). Head 2's
   sensor reads clear, so the probe may run to the sensor; A4 arrives there (~892 mm, its tip's real distance).
2. With A4 at the sensor the selection re-plans as a swap from A4 (as A2 did in int-19, 22:36-22:38).
3. A4 is tip-shaped and withdrawn under plan "clear": target 1618 by the smaller count, stopped by U 1525 on the
   larger (§6.3: without B1's fix the loop ran on the smaller count and would have gone ~1525 mm real, past A4's
   own route). At A4's 1.25-1.3 encoder over-read U binds first: about U / 1.25-1.3 = 1175-1220 mm real, against
   ~1120-1165 mm real that cleared at int-19 (1456 / 1.25-1.3). A4 is then probably clear of the merge, by a small
   margin, and ~100 mm short of its rest (no eject); since U bound first, A4 is not proven clear (§6 above) and
   A1's load is protected by the pair's 80 mm rule until the passage.
4. A1 is fed. If A1's int-20 obstacle (35 mm out, both counts, twice) was A4's tail, A1 loads. If A1 again stops
   ~35 mm out with A4 at U, the obstacle is in A1's own tube or A1's start is not its rest: the pair stops on
   clearance as at int-20 (fix 3 parked for the owner; fix 4 is the owner's hardware check). Either outcome is
   evidence that separates the two.

These steps hold for T1, a swap that may re-plan. An **Unload** (or a strand probe) in this state takes the
found-at-the-sensor path instead (`_found_withdrawal_mm`, `may_replan` False), which §6.4 bounds.

### §6.3 U on the larger count stops every withdrawal (rev 3d, B1)

Today U caps only the target: `unload.py:839-841` sets `path_clear_mm = min(path_clear_mm, U)` and the loop then
runs on `clearance_observed_mm`, the smaller count (`:826`, `:842`); `adaptive_flow.py:253-259` clips a clearance
step the same way (`done` = smaller against `step_cap`). Only `_pair_step` checks `rb25c_w_max` (the larger).
So an over-reading slot is withdrawn U by the smaller count, about U real: past its own route when U came from
that slot's own encoder (A4's `route_mm` 1625).

Rev 3d: both loops also stop when `rb25c_w_max` (the larger count's sum) reaches U, and size each command so the
larger count cannot pass U: the remaining larger-count room `U - rb25c_w_max`, divided by the slot's highest
reverse ratio seen this session (`_r_max`, as `reverse_command_mm` does), floored at the 5 mm resolution. When U
stops the withdrawal before its target, the plan's result says so ("bound"), and the record is unproven (§6).

**A U stop is a completed withdrawal (rev 3e, S2).** The unload ends `recipe_complete` with
`rb25c_bound_hit = True` and the departing slot recorded unproven (§6). It is not a failure: no clearance retry
(`clearance_tries`), no pause. Decision for the adaptive_flow clearance step: a U stop there also continues
into probing and the swap pair, never a pause; the pair's 80 mm rule (§3.4.1 of the RB-25C spec) is the
protection for the incoming slot until a passage proves the occupant clear.
New §0 rows:

| # | file:line | quantity | side | dir | count used (rev 3d) |
|---|---|---|---|---|---|
| 109 | unload.py:839-860 (plan withdrawal loop) | stop and command size | eject | rev | stop when the larger sum reaches U, or the smaller reaches the target; command <= (U - w_max) / r_max |
| 110 | adaptive_flow.py:253-262 (clearance step) | step size | eject | rev | `mm <= (U - rb25c_w_max) / r_max`; a step under 5 mm is the bound text |
| 111 | slot_distances.py:1481-1486 `_found_withdrawal_mm` and its `_pull_back_counts` (:1320-1321) | found-at-sensor withdrawal | eject | rev | §6.4 |

### §6.4 The found-at-the-sensor withdrawal is bounded on the larger count (rev 3d, B2)

`_found_withdrawal_mm` returns `min(clear, reach)`. With `reach_mm` dropped (§6) that is the adjusted `clear_mm`
(1618 for A4) by the smaller count, uncapped; it runs whenever `may_replan` is False (Unload, the strand probe),
so an Unload in today's printer state could pull A4 out of its unit.

Rev 3d: it returns the withdrawal and its bound, and `_pull_back_counts` stops when the larger count's sum
reaches that bound. **Each command is sized like §6.3 (rev 3e, S1)**: `min(step, (bound - total_hi) / r_max)`,
floored at the 5 mm resolution, where `r_max` is the slot's highest reverse ratio seen this session; with none
seen, the first command is at most `FIRST_REVERSE_MM / UNSEEN_RATIO` (50 / 1.3, as `reverse_command_mm`,
`pair_bounds.py:43-61`). Otherwise `_pull_back`'s 300 mm steps (`withdraw_step_mm`) would overshoot the bound
by up to a step x r_max. So:
- the bound is the slot's U (`_slot_bound`: the rest-anchored sources, then `reach_mm`, then the target's
  interim bound) on the larger count;
- with no U at all, a marked `reach_mm` (or `head_mm`) caps it by the smaller count, commanded as
  `_rest_command_mm` of it (x f, rev 3e low item), so it ends at or short of rest whichever way the counts err;
- with no bound of any kind, the withdrawal is `retract_mm` only (never the full `clear_mm`), and the slot is
  recorded at an unknown point, as the fallback is.

### §6.5 An Unload keeps plan "clear" while the hub is unknown (rev 3d, B4)

With `hub_mm` dropped (§6), `_behind_hub` (`slot_distances.py:776-783`) calls a near-rest record behind the hub
whenever the hub is unknown. An Unload's "rest" plan (chosen when `head_mm` is known) can leave a slot ~310 mm
out (the share `_to_rest_mm` leaves uncommanded on a long route, plus the reading's error) and call it behind the
hub, and the next slot is then fed into it.

Decision (option a): on a route whose `clear_mm` is known and whose `hub_mm` is not, an Unload keeps plan
"clear" (`_plan_withdrawal`, `slot_distances.py:438-441`: `clear is not None and (purpose == "swap" or head is
None or hub is None)`), parking it behind the hub by the clearance that was proven. That is the owner's RB-25C
rule ("Unload parks behind the hub"). A "rest" plan stays for routes whose hub is known, where `_behind_hub`
judges it against the hub.

**Build note (rev 3e, for review):** plan "expected" is used only when the slot has a rest-anchored U of its own
(its route, head distance or run): U then stops it on the larger count. With an interim or start-anchored U, the
withdrawal stays `retract_mm`. In the build, E 1500 under an interim U 1700 took a 1711 mm route out of its unit.

**Open item (not in RB-34):** a slot with no U whose fallback is another slot's stretch or `clear_mm` (the
pre-existing RB-25C fallback) can be withdrawn past its own route when that neighbour's clearance is longer, now
more so for an adjusted (/ f) neighbour clear. The ZR-Ultra ships a route for every Head 2 slot, so every Head 2
slot has a U there; heads without shipped routes keep the pre-existing behaviour.

**Open item (not in RB-34):** on a shared head, an Unload "rest" plan for a slot with neither `clear_mm` nor
`hub_mm` known (only `head_mm`) still parks it near rest and `_behind_hub` calls a near-rest record behind the
hub when the hub is unknown. This predates RB-34 and is left for a separate item.

**Tests to add, in order (each fails on 0971af4):**
1. Persistence: the printer's exact unmarked A4 record loads with `clear_mm` read as 1618 (`ceil(1456 / 0.90)`) and
   `hub_mm`, `head_mm`, `reach_mm` None; a marked record keeps every field; a re-write carries `"counts": 2`.
2. Fingerprint: the string is `"slot-distances-v1"` again; a v1 record of an unchanged route is read
   (`_routes(d)[0]` 1618, reach None).
3. Hub safety table: `clear_mm` learned at encoder ratios 0.92 / 1.0 / 1.3 and re-applied at 1.0 / 1.3: the true
   withdrawal is never less than the true withdrawal that cleared when it was learned (unmarked: `/ f`).
4. Plan "clear" from an unmarked `clear_mm`: target 1618 by lo; with a 1.28 encoder over-read the withdrawal stops
   at U 1525 on the larger count; the slot never leaves its unit.
5. Fallback order: no `clear_mm` and no shared stretch on the head, target E 1500: plan "expected", 1500 by lo,
   capped by U; a target without E: `retract_mm` 900; another slot's stretch still wins over E.
6. Load `fed_mm` on an unmarked in-transit record is dropped; marked, it is kept.
7. int-20 replay: the printer's state above; T1 locates A4, re-plans, withdraws it under plan "clear" to U before
   A1 is fed; A1 is not fed while A4's smaller-count withdrawal is short of its target or U.
8. B1: plan "clear" at a 1.28 encoder over-read stops when the larger count reaches U: the real withdrawal is
   about U / 1.28, never U; the same at the adaptive_flow clearance step.
9. B2: an Unload in the int-20 state (A4 found at the sensor, no reach) withdraws A4 only to U on the larger
   count; with no bound at all, `retract_mm` and an unknown record.
10. B3: re-writing an unmarked record for another field (`_learn_hub`) stores `ceil(1456 / 0.90)` = 1618 under
    `"counts": 2`; `_rb25c_after_commit` with a withdrawal of 1600 does not raise it (1600 + margin is compared
    with 1618, not 1456).
11. B4: an Unload of a slot with `clear_mm` known, `head_mm` known and `hub_mm` unknown plans "clear", not "rest".
12. A record with the rev 3b `"slot-distances-v2"` fingerprint is not read.
13. Plan "expected" is recorded at an unknown point with its counts, and a passage at the commit makes it CLEAR
    and learns `clear_mm`.
14. S2: T1 in the §6.2 state completes A4's unload at U (`recipe_complete`, `rb25c_bound_hit`, A4 unproven) with no
    clearance retry and no pause, then feeds A1 under the swap pair.
(Test 9 also checks S1: A4 at 1.28 ends with the larger count at most U + 5.)

## §7 What still stops

Unchanged, each with its existing outcome class:

1. **Wrong direction:** the decoder signed against the move (`telemetry.py:270`, `adaptive.py:145`,
   `unload.py:364`).
2. **No progress by `lo`:** `NO_PROGRESS_COMMANDS` = 2 in a row in the pair's sized reverses,
   `STALL_MOVES` = 5 in `MotionProgress` loops (§2.3). On reverses this includes a torn decoder and a dead
   motor. A torn decoder on a forward move is a shortfall with no evidence and is retried (N4).
3. **The ACE's slot-empty flag**, before and after each reverse.
4. **Attribution failure:** session, identity, start handle, timestamp order, prior motion fault, stale
   or padded reads, or a completion other than done/stopped.
5. **No usable decoder and no usable motor.**

Nothing stops on an over-read, an under-read, or a disagreement alone.

## Tests

1. Reverse 300, motor 298 (3692 steps), decoder -389: observation measured, `travel_mm` -298,
   `decoder_mm` -389, `motor_mm` 298, `envelope_exceeded == ["decoder"]` (a list); no UnloadFailure;
   the ratio 1.30 is reported.
2. Hub clearance by `lo`: with `clear_mm` 1456, reverses whose decoder sum passes 1456 while the motor sum
   is under it do not mark the occupant clear and do not feed the incoming slot. The far end is
   `from - lo x f`.
3. Eject bound by `hi` (H1): through `_auto_ace_retract` with at least 2 commands (one catch-up), decoder
   over-reading on both. `last_reverse_observation["high_mm"]` is the hi sum, and `rb25c_w_max` grows by
   it, not by the decoder sum.
4. Wrong direction: decoder +5 on a reverse gives INSPECT, as today.
5. No progress: two reverses with decoder 0 and motor 100 stop as no progress; the text quotes both
   counts.
6. Dead motor (M3): two reverses with motor 0 and decoder 100 stop as no progress by `lo`; the text quotes
   both.
7. Torn decoder (H4): decoder past 2x+50 and motor 300 credit `lo = 0` to progress, far ends and
   clearance; the near end moves by 300; two in a row pause with evidence.
8. Slot-empty mid-reverse stops before the next command.
9. Attribution: a session mismatch or missing `start_handle` is rejected, and the refusal text is that
   reason.
10. Under-read regression: decoder 0.92 x motor gives the same far end, the same progress and the same
    command sizing as at `949fa9b`.
11. Forward over-read: a feed of 300 with decoder 390 and motor 300 is accepted.
    - It learns `head_lo` from 300 and `head_hi` from 390.
    - The arrival interval spans both.
    - A later hub plan uses `head_hi` and the rest plan uses `head_lo`.
12. `reverse_counts` returns the decoder and motor, so the ratio table sees 1.30. Pair rows carry
    `actual_mm` = lo and `high_mm` = hi.
13. `_pair_record_b` (#29): B's record after a pair with a decoder over-read uses `rev_lo - forward_hi`.
14. Locate back-off (#30-#33) and stranded back-off (#34) with an over-reading decoder: far end by `lo`,
    near end by `max(hi, lo / f)`.
15. `tip_walk` returns `(far_hi, net_near)`; the retry pull-back (`select.py:2348`) and the stall range's low end
    use `tip_reach_near`, the farthest point reached by the near-side counts (code review L1).
16. Motor length 300 and steps / `STEPS_PER_MM` 280: `motor_counts_disagree` is reported and
    `motor_mm` = 300.
17. Assist probe: `lo = hi = |decoder|`; the motor is evidence only.
18. Persistence (N3):
    - (rev 3b; superseded by §6 rev 3c tests 1-2) the fingerprint was `slot-distances-v2`;
    - unmarked EXACT+approx, BOUNDED and near-rest-with-`back_mm` records load as unknown and trigger
      the take-back;
    - an unmarked CLEAR record is kept, without `back_mm`;
    - unmarked clean-rest, forward-only EXACT and zero records are kept unchanged;
    - a record with `"counts": 2` is kept as written.
19. User text: no `ace0:` in any message this spec touches; new status fields serialize as JSON lists.
20. Forward under-read (0.92) on the hub side: a forward probe with decoder 276 and motor 300.
    - `adaptive_flow` `required` uses `source_forward_hi` (300).
    - The hub plan uses `head_hi_mm` learned from 300.
    - The far end of `tip_walk` adds 300.
21. Reverse under-read on the eject side: a pull-back with decoder 276 and motor 300. `rb25c_w_max`, the
    near end and the record's `back_hi_mm` all take 300.
22. Eject bounds from `lo` (N1): after a forward over-read (decoder 390, motor 300):
    - `run_mm`, `reach_mm` and U sources 1 and 3 all use 300;
    - `_retract_bound`, `_reseat_through_pair`'s caps and `_found_withdrawal_mm` read them.
23. Mixed net: forward over-read (decoder 390, motor 300) then reverse under-read (decoder 276, motor 300).
    - `net_far` = 390 - 276 x 0.90.
    - `net_near` = 300 - max(300, 276 / 0.90).
    - Checked at `_pair_record_b`, `tip_walk` and `_rb27_after_pull_back`.
24. Torn decoder on a forward probe (N4, F2): decoder past 2x+50, motor 50. The result is a shortfall
    with no evidence and is retried. It is never contact or "met resistance", and the hub check does not
    run on it. An edge feed of 5 torn chunks ends BUDGET_EXHAUSTED, not contact.
25. N9: a torn decoder of the wrong sign is reported as torn (`unusable_counts`), not as a wrong
    direction.
26. N5: a reverse that completes `MOTION_DONE` for 300 with motor 120 and decoder 118 (a joint restart)
    gives the near/eject side `hi` = 300; `lo` stays 118. A capture move's motor value is evidence only.
27. N8:
    - `_pair_begin` with a booked hi sum uses it, not `w x r_max`;
    - `_pair_floor` with `back_hi_mm` uses it;
    - `_reseat_through_pair` uses the found record's hi sum.
28. N7: `_fallback_floor` with other slots' `head_hi_mm - hub_mm + margin` = 1200 and d's own `head_mm`
    = 1100 gives 1100.
29. F1: localize arrives at the sensor with `head_hi_mm - head_mm` > 250. It homes by `head_mm` directly
    (no `_localize`, no span test), and the rest record has `from_mm = head_mm` and `from_hi_mm =
    head_hi_mm`. A wide-range arrival does not grow `head_hi_mm`.
30. F3: a capture feed with decoder 40 and motor 60 credits 40 (`lo = hi`).


## Owner decision needed

**Old reverse-derived parked records (§6, N3).** Recommended: load EXACT+approx, BOUNDED and
near-rest-with-`back_mm` records as unknown points, so each is located once by the existing take-back
(about 1-2 minutes per slot on its next use). CLEAR, clean-rest, forward-only and zero records are kept.
The alternative is to trust far ends that may be short on an over-reading slot. The recommendation is
the narrow relearn.

## Not in scope

- RB-35 (split out, L1): purge log at the point of issue, "same material (PLA), colour change: Teal to
  Light Green", `color_name` in `last_through`.
- A4's hardware: evidence is reported, nothing is diagnosed.
- Recovery of the walk's current state: the next press runs from the record, as today.
- Sampler windows (load verification, unload try samples): lower bounds of sampled counters, no envelope.
