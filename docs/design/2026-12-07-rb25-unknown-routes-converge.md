# RB-25C: unknown routes converge to hub parking

Status: 2026-12-08, revision 11b: spec only, not yet built. Rev 11b takes the lead's review of rev 11
(see "Rev 11b changes"). Rev 11 answers the int-17 hardware failure
(§1.5): the occupant bound `U` and the incoming slot's floor (see "Rev 11 changes"). Rev 10b is built
on wip/rb25conv (13b4b3a, deployed as int-17). Revision 10b: Rev 10b folds in the rev 10 delta review's should-fixes (see "Rev 10b changes"). Revision 10: Rev 10 takes the second independent review
(of rev 9; see "Rev 10 changes"). Revision 9: Rev 9 takes the independent review of rev 8b
(two blockers, see "Rev 9 changes"). Revision 8b: Rev 8 bounds the incoming slot, adds a
no-progress stop to the pair alternation, and localizes an `in_transit_out` slot before it moves
(hardware failure int-15, §1.4). Rev 8b corrects §1.4's reading of the int-15 contacts (they sit at
A4's merge) and settles R5 from owner rules: no-progress counts only past an expected clear point.
Rev 7 is built on wip/rb25conv at 88da23e.
Revision 7: built on wip/rb25conv (Part 1 9ec04d5, Part 2 9aa667a). Rev 7 folds in the rev-6 delta review (§3.4) and records where the build differs (§11).
Revision 6 (rev-5 review fixes: route `reach_mm`, no `retract_mm` cap on steps, steps at 0.92 x bound, P1 succeeds).
Revision 5: Part 2 is rewritten around the owner's direction of
2026-12-07: *"You should be able to do measured retracts until the hub clears and then the hub
distance is good enough."* Part 1 (the guard and the wording) is kept as reviewed. Rev 4's
reach/evidence-step machinery, two-measurement confirmation and contact classifier are dropped
(§3.6 says why none of them is needed for safety).
Not implemented. Branch `wip/rb25conv` from `wip/purge03`
(d846296, deployed as int-13). Extends RB-25/RB-27 (`docs/design/2026-11-29-slot-distances.md`); every
owner decision and review rule there still holds unless this spec says otherwise. Read §7 of that spec
(review rounds 1-4, N10, RB-27, X1-X5) before this one.

**Two parts, one build.** Part 1 (§3.0) is the hub-jam guard for a slot that is not proven clear of
the hub, the found-at-the-sensor withdrawal, and the wording fixes. Part 2 (§3.1-§3.7) is the learning
that lets a head converge without a spool reinsert. Part 1 is built and tested first, but **it ships
only together with Part 2.**

The reason: alone, Part 1's refusal fires on every Head 2 action, because every slot there ends
UNKNOWN after the 900 mm fallback. That is a ceremony the next press cannot get past. With Part 2,
Part 1 fires only on a genuine anomaly (§3.0.5). No hands-free path to a clean REST exists today:
clean REST comes only from `SLOT_INSERTED` (recovery.py:298-305). Part 2 therefore learns how far a
slot must be retracted from the head sensor to clear the hub, which needs no rest.

## Rev 11b changes

From the lead's review of rev 11 (trace confirmed); all decided by the lead. Where rev 11 text below differs,
this table wins and the sections have been edited to match.

| # | Change | Where |
|---|---|---|
| B1 | `U` = the **max** of the rest-anchored sources 1-3 (this load's run from REST x 0.92, `head_mm - 100`, `route_mm - 100`). Each is a safe bound alone. Start-anchored sources stay last resort. Reason: a to-rest Unload commands `_rest_command_mm(_withdrawal_origin(...))` (unload.py:797-806), about 0.95 x (head - 100) under R7's model, so the slot sits about 150-180 mm ahead of rest while its record says REST. Source 1 alone would then give about 1325 for A1 against a clear point of 1452: int-17 again. | §3.4.4 |
| S1 | `F = min(80, U_B - back_mm)` for a parked CLEAR start, with `U_B` B's own rest-anchored `U`, so B never passes it by the larger count. A start with no rest-anchored `U_B`, or a REST start (which already lies past `U_B`), gets `F = 0`. | §3.4.1 |
| S2 | V5's widened value is 1560 (max). | §6.4 |
| S3 | V1b's geometry: the merge is **further** from the sensor than A2's 1456 plan point, so A2 there still blocks A1. | §6.4 |
| S4 | V1's rig numbers make it fail on 13b4b3a for the stated reason: A2's run from its localization point about 1520; rev 10's `U` = 1520 + 10 - 105 = 1425, short of the 1440 merge. | §6.4 |
| S5 | A load whose pair took B below its pair start (`F` used) learns no `head_mm`, and its run is never source 1. | §3.4.1, §6.4 V11 |
| S6 | §9 R7 states that the `hub`-plan record errs in the **unsafe** direction. Deferred to tracker RB-33, measured in the next walk before H3-H4. | §9 |
| N | Rev 10's interim-`U` rows in §3.4.4 are marked superseded by H0; R6 cites §3.0.2 S-b; §3.4.4 notes the sensor's trip/clear-edge hysteresis. | §3.4.4, §9 |

R6 is decided by the lead: the 80 mm floor is accepted with S1's cap.

## Rev 11 changes

From the int-17 hardware failure (§1.5); decisions by the spec author for the lead, except row 4's
safety relaxation, which needs the lead's confirmation (§9 R6).

| # | Change | Where |
|---|---|---|
| 1 | `U`'s sources are ordered by what they say about **rest**. Rest-anchored sources (this load's run from REST at 0.92, measured `head_mm - 100`, shipped `route_mm - 100`) come first. Start-anchored sources (a run from a non-REST start, `start_back_mm`, `reach_mm`) are used only when no rest-anchored source exists. Rev 10 took this load's run first whatever its start. The unproven-sibling step (§11.1) uses the same `U`. | §3.4.4 |
| 2 | `U` is on `W`'s basis, **from the head sensor**. Rev 10's `bound + capture - before` conversion is not applied to `U` or to the plan withdrawal's cap. It counted only the gear nip past the sensor, not the load length to the nozzle, and so took about 100 mm off every load-sourced bound on Head 2. A plan withdrawal is capped by the same `U`. | §3.4.4 |
| 3 | `U < E` does **not** stop a pair by itself (E is the head's largest need, not this occupant's). Steps stop at `U`. If B is still blocked there, the pair stops with the bound text, which names E when `U < E`. `U` is never widened from E, from the pair or from `reach_mm`; only a new rest-anchored source changes it. Pair begin logs `U < E`. A target contract requires every shipped `route_mm - 100 >= ` that head's shipped E. | §3.4.5 |
| 4 | **B's floor** (rev 11b S1 caps it; see above). When B's pair start is a counted point (REST, or a parked CLEAR with `back_mm`), B may go up to `R` (80 mm) behind it by the max count. An `in_transit` Y may go back only as far as what is left of its `fed_mm`, at most 80 mm. Either way B goes only as far as the 80 mm clearance check needs. The floor is fixed for the pair, so it cannot compound. A localization start gets none: its 80 mm back-off has already been made (§12). Without this, a slot parked at its learned clear point is within 80 mm of its own merge, and **any** contact stops the pair. That is int-17's actual stop. | §3.4.1 |
| 5 | The clearance stop quotes B's contact ("met resistance once at about 31 mm"), not "did not get past". | §3.4.1 |
| 6 | Tests first (§6.4), including a replay of int-17; hardware walk H8; acceptance criteria (§13). | §6.4, §8, §13 |

## Rev 10b changes

From the rev 10 delta review (no blockers); decisions by the lead.

| # | Change | Where |
|---|---|---|
| 1 | H0 ships the **smaller** reading, rounded **down** to 25 mm: it feeds `U = route_mm - 100`, so the larger reading is the unsafe direction. | §8 |
| 2 | Sizing: the ratio rose during int-15 (1.19 -> 1.23 -> 1.25). The main chunk is `remainder / (1.1 x r_max)` (about 90 %), then small top-ups. The 50 mm first-command cap stays. `P_lo` below 0 within the 5 mm resolution does not stop the pair. | §3.4.1 |
| 3 | An occupant with no `U` (e.g. a Head 4 slot after a fingerprint change, or a newly wired slot) takes **no steps past its plan withdrawal**; the pair stops with the evidence. Overrides rev 7 §3.4 "No bound known" and test 8e. | §3.4.3, §3.4.4 |
| 4 | The new sizing applies only to B's retreats (and Y's localization back-off) and to occupant steps past the plan. A plan withdrawal (a converged park) stays one command, as today. | §3.4.1 |
| 5 | Count basis: learned `clear_mm` and `back_mm` are decoder counts (adaptive.py:466). Parking to `clear_mm`, learning, E and the no-progress window use the decoder, as learned; the max count is used only for bounds (`P_lo`, `U`). Head 4's converged routes do not change. | §3.4.1, §3.4.3 |
| 6 | Nits: "never goes past rest" becomes "stays within the feeder grip", with the reason; R8-7c's chained-hub geometry corrected (A3's merge is 1303 - 501 = 802 mm from the sensor). | §3.4.4, §6.3 |

## Rev 10 changes

From the second independent review (of rev 9); decisions by the lead (no owner question).

| # | Change | Where |
|---|---|---|
| X1 | A4's reverse decoder/motor ratio is a systematic ~1.2; the decoder (filament encoder) is the physical truth and the motor gear slips on retract. Rev 9's `0.9 x approach` floor would stop A4 on every pair. Rev 10: B retreats to `P_lo = 0` by the **max** count (never behind its start under either truth) and must be at least **R = `hub_margin_mm + hub_spring_mm` (80)** behind this round's contact by the **min** count. Disagreement is evidence only and never stops the pair by itself. The creep stop stays. | §3.4.1 |
| X2 | Unjudged occupant steps are **clipped at E**, so `W <= E + 200` holds exactly. **Every occupant has a withdrawal bound**; with no run, `reach_mm` or `head_mm` it is the target's shipped route length minus the feeder grip margin, so it stays within the feeder grip (rev 10b wording). The ZR-Ultra target ships Head 2's route lengths (rest -> sensor), measured on hardware in **H0 before deploy**. Until H0: Head 2 E = 1500, occupant bound 1700 from the sensor, slot-empty stop, all marked **interim**; the deploy checklist requires H0 values. Core derives E from measured `head_mm - hub_mm` whenever it exists (S3 kept). | §3.4.3, §3.4.4, §8 |
| S-a | Reverse command sizing: the remainder ÷ `max(1.1, highest reverse ratio seen for this slot)`, then top up; no move under 5 mm; the first reverse of a slot with no ratio seen is at most 50 mm. | §3.4.1 |
| S-b | Y's localization back-off is 150 mm by the max count where room allows, and at least 80 by the min count. When Y's `hub_mm` is known its merge contact is a known point (A4: about 211 mm from rest), so the back-off stays inside the unit; the "never behind where localization began" clip is kept only when `hub_mm` is unknown. | §3.0.2 |
| S-d | The rev 8b review's S4: rev 8's localized contact backed off 80 mm and then allowed 50 mm more (the `localized` allowance); a Y whose contact came a few mm after its localization began (Y near rest) could end about 130 mm behind an unknown point, into the feeder's grip. Fix asked: clip so Y never goes behind where its localization began, allowance 0. Handled by rev 9's B1, which removed the `localized` allowance (Y's start is merge-relative), plus S-b's clip, which keeps Y from going behind where its localization began whenever `hub_mm` is unknown. With `hub_mm` known the merge contact is a known point and the 150 mm back-off stays ahead of rest. Rev 9's table omitted the row; this is it. | §3.0.2 |
| S-e | §3.4.1's int-15 numbers follow the S-a sizing. | §3.4.1 |
| N-a | §1.1's 1300-1650 mm route lengths are the test geometry (`ZRU_HUB`), not a Head 2 measurement. | §1.1 |

Rev 9's §3.4.1, §3.4.3, §3.4.4 and §6.3 are replaced by the rev 10 text below. Rev 9's B2 row (the
`0.9 x approach` floor) is superseded by X1.

## Rev 9 changes

From the independent review of rev 8b; decisions by the lead (no owner question).

| # | Change | Where |
|---|---|---|
| B1 | An `in_transit_out` Y is localized **while X is still at the head sensor**, before X is withdrawn. With X filling the shared tube, Y's contact is at or behind its own merge by construction (hub-jam rule). Y then backs off `hub_margin_mm + hub_spring_mm` (clipped so it never goes behind where its localization began), and only then is X withdrawn. Y's pair start is merge-relative; rev 8's `localized` allowance is dropped, and the `_blocked_at_hub` short retreat does not apply to Y. | §3.0.2 |
| B2 | B's retreat is **two-sided**: by the max reverse count B never goes behind its pair start; by the min reverse count B ends at least `max(hub_margin_mm + hub_spring_mm, 0.9 x approach)` behind this round's contact (the floor that stands for today's approach + spring). If both cannot hold, the pair stops and reports the decoder/motor disagreement. A contact that **creeps back** (`C_{k+1} < C_k - 25`) stops the pair whatever E is. The same rule protects an `in_transit` Y whose `fed_mm` undercounts. | §3.4.1 |
| S1 | `E = max(occupant's own clear_mm, head value)`. No-progress is judged over a **200 mm window of occupant withdrawal past E**, not a step count. | §3.4.3 |
| S2 | Head 2 ships an **interim E of 1500 mm** (the int-13 dev-time measurement); H7 refines it. Head 2 never runs to the 3000 mm global cap. The slot-empty stop applies to the occupant as well as to B. | §3.4.2, §3.4.4 |
| S3 | Layering: **core derives the head value from measured siblings** (`max(head_mm - hub_mm + hub_margin_mm)` and siblings' `clear_mm`, the `_fallback_floor` terms taken at their max). The ZR-Ultra target supplies a default **only for a head with nothing measured**. | §3.4.4 |
| S5 | Tests added: decoder over-read creep with a "B behind merge - margin before every occupant command" invariant on every pair test; Y at the merge; undercounted `fed_mm`; chained hub; Head 2 snag; RESUME after slot-empty; R8-8's sensor outcome recording X CLEAR. | §6.3 |
| N1 | §1.4: `_blocked_at_hub` is one-sided (contact <= 266 mm from rest for A4); the fifth contact, 269, is outside it. | §1.4 |
| N2 | RESUME / try again after a slot-empty or bound stop re-localizes B before anything else moves. | §3.4.2 |

Rev 8b's §3.4.1, §3.4.3, §3.4.4 and §6.3 are replaced by the rev 9 text below; the rest of rev 8/8b stands.

## Rev 8 changes

Motivated by int-15 (§1.4): an Unload of Head 2 ran the pair alternation with no bound on the
**incoming** slot, and took A4 out of its unit. Rev 8 adds, at spec level (rows 3 and 5 as revised in 8b):

| # | Change | Where |
|---|---|---|
| 1 | The incoming slot B has a net-position bound from its start, in reverse-honest counts. No retreat takes B behind its start (plus at most `hub_margin_mm` when the start was localized, not known). A retreat is measured to the target "back to start", not commanded as approach + spring. | §3.4.1 |
| 2 | The ACE slot-empty flag is a stop condition, checked before each command and between commands of B and of the occupant. Reverse decoder/motor disagreement above 10 % is an anomaly, reported in evidence, never used to extend motion. | §3.4.2 |
| 3 | No-progress rule: an occupant step after which B's contact point moved less than `HUB_BLOCK_SLACK_MM` (25) made no progress. It is **counted only once the occupant's total withdrawal from the head sensor is past its expected clear point E plus a margin**; before that a fixed contact is the expected merge contact and the occupant keeps stepping. Past it, 2 in a row stop the pair (pause in a print, refusal idle) with the evidence. E = the occupant's `clear_mm`, else its `reach_mm`, else a shipped per-printer, per-head default; with none, today's global caps apply. | §3.4.3 |
| 4 | §3.0.2 handles Y = `in_transit_out`: Y's position is unknown, so it is localized in bounded short chunks toward the head sensor (as the X locate does) before it becomes the pair's incoming slot. Nothing probes from an unknown start. | §3.0.2 |
| 5 | Evidence ordering: "something in B's path at about N mm from its start" is listed first only when the occupant had already been withdrawn past E + margin; before that, "the occupant still in the shared tube" is first. The distance quoted is the contact point from B's start, not B's cumulative forward feed. Labels only (Head 2, A1, ACE A). | §3.0.3 |
| 6 | Acceptance tests that replay the int-15 numbers. | §6.3 |

Rev 7 text is otherwise unchanged, except where a rev-8 section says it overrides it (§3.3's snag
row, §3.4's "No bound known", §3.7). R5 is settled from owner rules (§9).

**Rev 8b** (same day, lead review): §1.4 item 7 is corrected. A fixed contact for B is what an
occupant still past the merge looks like (§1.2), and A4's contacts sit at its learned merge, so int-15
is most likely A1 not yet clear at about 1296 mm, not a snag in A4's path. The no-progress count
therefore starts only past E (§3.4.3), the ZR-Ultra target ships E per head (§3.4.4), the message order
follows E (§3.0.3), and §6.3 replays both int-13 and int-15.

## 1. The problem

### 1.1 What happened (hardware, int-13, Head 2, 2026-12-06)

Head 2 is fed by A1, A2 and A4 through one shared hub. None of the three has learned distances. Today's
root-cause debug found:

1. **Every swap pays a locate of about 60 s.** The outgoing slot gets the 900 mm fallback withdrawal and
   is recorded UNKNOWN. On the next swap that slot is the incoming one. It is located against the
   occupant and recorded CLEAR (behind the hub, distance unknown), and it loads from CLEAR.
2. **Nothing is ever learned, so the head never leaves this state.** `head_mm` is learned only by a load
   that starts at REST, or STAGED from rest (`_start_load_record`, slot_distances.py:1078-1085).
   `hub_mm` is learned only by staging from REST or EXACT (`_plan_stage` :427). Review N4 excludes
   approximate starts. A CLEAR or UNKNOWN slot is neither, and the fallback withdrawal never makes one
   REST. Only a spool reinsert (the slot flag going empty, then present) restores a clean rest.
3. **900 mm does not clear the hub on these routes.** In the test geometry (`ZRU_HUB`, rest to sensor
   1300-1650 mm, hub 412/380 mm from rest; these are test values, not Head 2 measurements, rev 10 N-a)
   the hub is about 400 mm from rest. So the
   stretch from the hub to the head is about 1000-1250 mm. After 900 mm the outgoing filament is still
   through the hub. The incoming slot's feed stalls at the hub. The adaptive learning path then
   alternates: the incoming slot retreats its approach plus the spring, the occupant rolls back 100 mm,
   and the incoming slot tries again (`adaptive_flow.py` :386-417 and the `rollback_source(100)` branch
   below it). This repeats until the occupant clears, every swap.
4. **An Unload after a stopped feed blamed the wrong slot.** From the ZR-Ultra klippy.log, int-13, on the
   printer clock of 2026-12-07; lines marked INF are the debugger's inferences.

   - **Before the Unload.** T4 (A1 to A4) was stopped at 12:31:40 during A4's feed (log 2150-2152).
     - Head h1's record: in transit, ace0:3.
     - A1: UNKNOWN, `back_mm` 910, from the T4 fallback withdrawal (log 2126-2130). Its tip was about
       1 m behind the sensor, roughly 200 mm past the hub, in the shared tube (INF).
     - A2: CLEAR, from a locate at 12:29:36 that ended in a contact.
     - A4: no record, so REST by default, though really about 104 mm out (log 2142). A4 has `hub_mm`
       161 and no head distance. A1 and A2 never had any distances.
   - **Locating A1.** The Unload at 12:32:14 ran `_clear_path_for(home=True)`, which located A1
     (log 2154). It took 22 chunks over 92 s with no contact. The sensor read filament at 12:33:24
     (log 2199-2200): result "head", about 1050 mm fed (INF).
   - **Putting A1 back.** `_localize`'s `arrived` branch (slot_distances.py:840-850) cannot re-plan
     inside an Unload. It pulled A1 back only what it was fed, and `restore()` wrote UNKNOWN
     `back_mm` 910 again (log 2204). A1 was back in the shared tube.
   - **Reseating A4.** `_clear_path_for` (:996) blocks only on a `contact` result, so
     `_reseat_stranded` went ahead.
     - A4 met resistance three times (assist urgent stops, log 2206-2216), then: "ace0:3 met
       resistance before reaching the h1 inlet on 1 attempts; filament pulled back" (log 2218).
     - That was about 170 mm from A4's start, about 113 mm past its 161 mm hub (INF). It almost
       certainly met A1's tip.
   - **The message.** `_reseat_stranded` (select.py:2708-2724) words any resistance as the moving
     slot's fault: "Check A4's spool and tube, then try again". `cmd_UNLOAD`
     (klipper/extras/openace.py:8066) then appends "Try again." a second time.
   - **Resume outside a print.** The screen also showed "...inspect the spool and path, then press
     Resume" while standing by with no print. It comes from the feed-failure reason built at
     select.py:2973-2974 ("... then RESUME").

   Two strands cannot share the tube past the hub, so A1's arrival at the sensor was the evidence that
   A1 was the filament in the shared tube. The code then put A1 back there.

### 1.2 Where the pairing contacts fall (int-13 klippy.log, read 2026-12-07)

The log records no travel per probe, and the status that held it has since been overwritten. So the
contact positions come from the timing of the T1 swap (select-1: A2 out, A1 in) at 12:25-12:28.

| Cycle | A1 approach (A2 stop to A1 urgent stop) | A1 retreat (urgent stop to backoff stop) | A2 rollback, 100 mm |
|---|---|---|---|
| 1 | 14.7 s (after A2's 900 mm) | 4.5 s | 4.3 s |
| 2 | 14.6 s | 5.3 s | 4.5 s |
| 3 | 15.8 s | 6.1 s | 4.4 s |
| 4 | 16.9 s | 6.5 s | 4.5 s |
| 5 | 16.7 s | 6.8 s | 4.3 s |
| 6 | 16.8 s | 7.1 s | 4.5 s |
| 7 | 30.7 s: probe time limit, **no contact**; A1 then arrived 9.0 s later | | |

Reading the table:
- A2's 100 mm rollback takes about 4.4 s.
- **If A1 met A2's tip**, each contact would lie about 100 mm further on than the last. Each approach
  and each retreat would then grow by about 4 s per cycle.
- **What the log shows:** across five cycles the approach grew by at most 2.2 s and the retreat by
  0.3-0.8 s per cycle. That fits the code's retreat (approach + spring) creeping up at a fixed
  contact point.
- **So the contacts on this hub are at the merge.**

The one Unload contact is less clear. A4 met resistance about 170 mm from a start "about 104 mm out"
(a reverse-read estimate). That is about 33-63 mm beyond A4's stall point (161 + 50) at the merge,
which would fit filament pushing into a wider chamber at the merge.

The same log has a contact **short** of the merge: in T4, "A4 stopped about 104 mm out, short of its
hub (161 mm)" (log 2142).

Rev 5 does not depend on where the contact is. It learns from the moment the incoming slot gets
**past** the occupant, not from where the two meet (§3.1). The test `Tube` keeps a tip-contact mode
for the safety tests. The build logs one info line per contact, giving the forward travel since the
start, so H2 records which model holds.

### 1.3 Why the code cannot get out

| Step | Code | Effect on a head with nothing learned |
|---|---|---|
| Swap plan for the outgoing slot | `_plan_withdrawal` :317: hub and head both unknown, so `_fallback_floor` :371 | `retract_mm` (900), because no other slot on the head has both distances |
| After the withdrawal | `_record_withdrawal` :401, the `fallback` branch | UNKNOWN with `back_mm`. Nothing says how far it is from the hub |
| Next swap, this slot incoming | `_clear_path_for`, then `_localize`, the `clear` branch | CLEAR. The back-off from the contact is not kept |
| Its load | `_start_load_record`: CLEAR is neither REST nor STAGED | `_rb25_attempt` is None, so no `head_mm` |
| Staging | `_plan_stage`: kind not in (REST, EXACT) | No staging, so no `hub_mm` |
| Review X4 :1253 | A near rest with a wide start error | No `head_mm` either, correctly |

Every gate is correct for what it protects. `head_mm` and `hub_mm` are measured **from rest**, and on
this head nothing ever starts at a rest whose position is known. Raising `retract_mm` would hide case 3
on Head 2. It would not converge anything, and it is a stopgap (owner rule).

### 1.4 int-15: the incoming slot left its unit (2026-12-07 23:53-23:57, rev 7 at 88da23e)

`OPENACE_UNLOAD HEAD=h1`. Head 2 fed by A1, A2, A4 through one hub; no learned distances except A4
`hub_mm` 161. Before the Unload the head's record named A4 `in_transit_out` (an interrupted unload).
Evidence: the int-15 klippy tail and status saved by the root-cause review.

1. `_clear_path_for` located A1 (UNKNOWN) to the sensor in 24 chunks (slot_distances.py:940).
2. `_withdraw_found_in_tube` withdrew A1 896 mm (the 900 fallback, `_found_withdrawal_mm` :1214 via
   `_fallback_floor`), in three commands. That put A1 back about where its locate started.
3. §3.0.2 step 1: A4's `fed_mm` was absent, so A4 "backed off" `min(0, 105)` = 0 mm. A4 was
   `in_transit_out`: its position was unknown, and the step assumed an incoming load.
4. `_reseat_stranded` (select.py:2746-2750) -> `_reseat_through_pair` (slot_distances.py:1195) ->
   `_adaptive_arrive` alternation, A4 incoming, A1 occupant, five rounds (log 83-112).
5. Each A4 "contact" was an assist probe whose unit reading held still for `feed_stall_s`
   (adaptive.py:247-256, :308-310): a buffer-regulated stall, not a force reading.
6. A4's retreat was commanded as 0.9 x (approach + `hub_spring_mm` 30) (adaptive_flow.py:403-410),
   with a top-up when the measured retreat was short of approach + spring (:445-462). Motor and
   forward decoder agreed. In reverse, the decoder read about 1.2x the motor (258/324/403/499 against
   216/264/328/400). A1's 100 mm rollbacks agreed within 1 mm, so the error is A4's. The decoder looks
   physical: A4's net position by decoder drifted to -248 mm (behind its start), the last backoff took it
   out of the ACE, and the slot now reads empty. `drift` is recorded (:463); nothing acts on it.
7. **A4's contacts were at A4's merge (rev 8b; corrects rev 8).** Per round, from the status
   (`adaptive_swap.attempts`), A4's probe travel was 214/268/336/418/517 mm (decoder; motor
   217/270/338/422/521), each from where the previous retreat left A4. Between rounds A1 was stepped
   back 4 x 100 mm (`rollback_source(100)`, :517; decoder 99-100, motor 98-99).
   - **By decoder** (reverse 258/324/403/499), A4's contact from its start: 214, 224, 236, 251, 269 mm.
   - **By motor** (reverse 216/264/328/400): 217, 271, 345, 439, 560 mm.
   - **How `hub_mm` is learned.** `_stage_incoming` (slot_distances.py:527-633) feeds B from REST or
     EXACT in chunks until it stalls twice against the occupant, then saves
     `hub_mm = stall point - hub_margin_mm (50) - start error` (:633, `_learn_hub(b, point - margin -
     error)`). An adaptive-path correction saves `head_mm - withdrawn + hub_margin_mm`
     (adaptive_flow.py:543-546), the smaller kept. So A4's `hub_mm` 161 puts A4's stall against an
     occupant at about **211 mm from rest**. `_blocked_at_hub` (adaptive_flow.py:568-575) is one-sided:
     a contact counts as "at the hub" when `start + approach <= hub point + hub_spring_mm + 25`, i.e. at
     most 266 mm from rest for A4 (rev 9 correction; rev 8b called it a band).
   - **Conclusion.** On decoder counts every contact (214-269) lies 3-58 mm past that 211 mm stall
     point. The first four (214-251) are within the 266 mm "at the hub" limit; the fifth (269) is 3 mm
     outside it. These are **merge contacts**, the int-13 pattern of
     §1.2, and they say the occupant was still past the merge. The motor reading would put A4 350 mm past
     a merge that A1's filament was occupying, which cannot happen, and the slot finally reading empty
     fits the decoder's net -248 mm, not the motor's +39 mm. A4's start was `in_transit_out` (unknown); if
     it was at or near rest the first contact is the merge itself, and a start further out would put the
     contacts further past 211, which fits even less. **So A1 was most likely still past the merge at
     about 1296 mm withdrawn** (896 + 4 x 100). On int-13 the same head needed about 1500 mm (§1.2).
     A1's steps were not blind; they were short of the merge.
8. Caps: §3.4 / `_rb25c_cap` (:188) bound only the occupant. A1 had no `reach_mm`, so A1 was limited only
   by `adaptive_clearance_mm` 3000 and `adaptive_corrections` 30 (config_model.py:65). Nothing bounded A4.
9. The message (log 118) said "A4 fed about 517 mm" (cumulative forward over five rounds, not a
   position). It listed "A1's filament still in the shared tube" first, which (rev 8b) was the right
   order on this evidence. The reseat itself failed with "backoff motion did not complete" (log 115):
   A4's retreats, each commanded from approach + spring and read about 1.2x by the decoder, had taken
   it 248 mm behind its start by decoder after round 4; the fifth took it out of the ACE.

The rule that was missing is a bound on the slot that is moving forward and back: it is the one that
went out of its unit (§3.4.1, §3.4.2). The second gap is a stop for the case where stepping the
occupant genuinely changes nothing, which can only be told apart from a merge contact once the
occupant is past where it should have cleared (§3.4.3).

### 1.5 int-17: the pair stopped because U fell below E and B had no room (2026-12-08, rev 10b at 13b4b3a)

Head 2 is fed by A1, A2 and A4 through one hub. The ZR-Ultra target ships `route_mm` A1 1600, A2 1650 and
A4 1625 (H0), and the interim E 1500. Logs: `int17-klog-t1.log`, `-t2.log`, `-t1b.log` from the lead's
H2 walk. Line numbers are in wip/rb25conv at 13b4b3a.

1. **Before the walk.** `OPENACE_UNIT_FEED` / `UNIT_RETRACT` tests moved A1 and A2. `ace_feed` records a
   moved slot's parked position as unknown (openace/coordinator/adaptive.py:527-535), so both read UNKNOWN.
   A4 was in the head.
2. **T1, A4 -> A1** (t1 log).
   - `_clear_path_for` localized A1 and then A2 ("parked at an unknown point", t1:17, :37). Each probe
     ended in a contact at its merge with A4 in the shared tube. Each slot then backed off at least 80 mm
     by the smaller count (slot_distances.py:968-980), and the record became CLEAR with no `back_mm`.
   - Pair log: "A1 into h1 past A4: E 1500 (target), U 1525.0 (route)" (t1:72). A4 had no run on record,
     so U came from `route_mm` 1625 - 100.
   - Five contacts at 83-108 mm from A1's start, then A1 passed. Learned: A1 `reach_mm` 1579 ("longest
     run", slot_distances.py:1689-1694), and A4 `clear_mm` 1456 (W 1431).
3. **T2, A1 -> A2** (t2 log).
   - A1's load had started at a localization back-off point. `_rb25c_note_start` (:1649-1671) recorded it
     as `(A1, CLEAR, None)`, and `_rb25c_run` (:1674-1684) gave run 1579 with `start_back_mm` 0.
   - A1, the occupant: `_retract_bound` (:191-209) = max(1579, reach 1579) = 1579, not from rest.
     `_plan_withdrawal` set `rb25c_bound` (:405). `_rb25c_cap` (:408-425) converted it to
     `1579 + capture - before` = **1479**.
   - `_occupant_bound` (pair_bounds.py:217-233) returns that step cap **first**, as source "load" (:221-223).
     Pair log: "E 1456 (measured), U 1479.0 (load)".
   - A1's plan was `fallback`: `_fallback_floor` (:436-458) took the smallest sibling `clear_mm`, A4's
     1456. A2 passed at once. A1 learned "clears the hub after 1452 (saved 1477)" and was recorded CLEAR
     with `back_mm` 1452, where it stood (no margin retract, §11).
   - A2's own run was 1550, from its localization point. Its route is about 1650, so that point lay about
     100 mm ahead of rest. `reach_mm` 1550 was saved.
4. **T1 again, A2 -> A1** (t1b log): **failed.**
   - The A2 occupant bound: max(run 1550, reach 1550) = 1550, converted to **1450** by
     `capture - before`. Pair log (t1b, 10:47:11): "E 1477 (measured), U 1450.0 (load)". The `route`
     source (1650 - 100 = 1550) was never consulted, because `load` comes first.
   - A2's plan withdrawal was the fallback floor, 1456. The plan cap (unload.py:809-812) clipped it to
     1450 commanded, which read 1433 on the decoder: about 20 mm short of where A1 had needed to be.
   - A1's pair start was its parked point, about 20-30 mm behind its own merge. A1 met A2 after
     **31 mm** and retreated to its start (`P_lo` 2), only **26 mm** behind the contact by the smaller
     count.
   - The clearance check (pair_bounds.py:320-321) stopped the pair, "clearance", before any occupant step.
     B may not go behind its pair start (the floor is 0 at :300).
   - Had it not, the occupant step would have stopped at once on the bound: `U - W_max` < 5
     (pair_bounds.py:359-360).
   - The contact is appended only after the checks (:322-328), so the text said "A1 did not get past A2"
     (:421-423) with no contact distance.

**Root causes** (refining the lead's reading):
- **R-a, U's order.** `_occupant_bound` takes the §3.4 own-load bound first. When that load started
  ahead of rest (any localized or parked start), its run understates the distance from the sensor to
  rest, by about 100 mm for A2. The shipped `route_mm` (1550) would have been the right `U`, and it was
  ignored. The lead's reading is right on this.
- **R-b, U's basis.** The -100 in 1550 -> 1450 is not the feeder-grip margin. It is `_rb25c_cap`'s
  `capture - before` (1579 -> 1479 in T2 as well).
  - `W` is counted from the inlet clear, the head sensor's clear edge, and `run_mm` is counted to the
    sensor's trip. So the distance back to the load's start, in `W`'s terms, is `run_mm` itself.
  - The conversion assumes the tip was fed only `capture_mm` (sensor to gear nip) past the sensor. The
    load also pushes it the load length to the nozzle, and the tip shaping and the reverse to the inlet
    clear take that back, so `before` is about capture plus the load length.
  - It is safe-side, but it takes about 100 mm off every load-sourced bound, and on Head 2 the margins
    are smaller than that.
  - The `route` and `head_mm` sources were already on the sensor basis (pair_bounds.py:224-229). The two
    kinds of source were compared with `W_max` on different bases.
- **R-c, B's floor.** A slot parked where it was proven clear sits within one step (and `CLEAR_MARGIN_MM`)
  of its own merge. As B, a contact therefore comes within 80 mm of its pair start, and §3.4.1's
  "never behind its start" makes the 80 mm clearance impossible. This was the stop that fired. It also
  breaks §3.2's upward self-correction, which is exactly "B blocked after a converged park".
- **R-d, no visibility.** Nothing logs or reports `U < E`. The clearance text drops the contact.

**Would the shipped route alone have worked?** With `U` = 1550, A2's plan withdrawal is 1456 (uncapped),
and if A1 still meets A2, R-c stops the pair the same way. The fix needs R-a, R-b and R-c together.

**Other learned values written from a non-rest start** (checked):

| Value | Written from a non-rest start? | Affected? |
|---|---|---|
| `reach_mm` ("longest run") | Yes, only from non-REST starts (§11; slot_distances.py:1689-1694). A2's 1550 is about 100 mm short of its route; A1's 1579 about 20-50 mm short. | Correct as what it is: a start-anchored lower bound on the route. A start after a localization near rest can sit up to about 80 mm behind rest (§12), so `reach_mm` can also exceed the route by up to about 80 mm plus the count error. It must never stand in for a route length. Its uses are `_retract_bound` and `_rb25c_step_unproven`; rev 11 puts both behind the rest-anchored sources (§3.4.4). |
| load record `run_mm` / `start_back_mm` | Yes. A CLEAR start with no `back_mm` gives `start_back_mm` 0. | Same as `reach_mm`: start-anchored. Fixed by the ordering. |
| `head_mm` | No. Learned only from REST, from STAGED-from-true-rest, or from RB-27 retries from a known start (`_start_load_record` :1467-1503). int-17 wrote no `head_mm` line. | No. |
| `hub_mm` | No. `_plan_stage` needs REST or EXACT, and the adaptive correction needs `head_mm` (adaptive_flow.py:650-654). | No. |
| `clear_mm` | Counted from the head sensor (`W`), whatever the occupant's start. | No. Its values feed E correctly (1456, 1477). |
| parked `back_mm` | Counted from the head sensor. | No. |
| `_route_hint` (RB-27) | Only from rest-based attempts. | No. |

## 2. What rev 5 measures

The quantity a swap needs is **how far the occupant must be retracted from the head sensor before
another slot can pass the merge**. That is `clear_mm`. It is measured directly, in the ACE's reverse
count, by the event that matters:
- a retract that starts at the head sensor (a confirmed point: trust the head sensor);
- the moment another slot of the head passes the merge.

The reverse count is off by up to about ±8 % on hardware (readings of 92 % and 102 %). The owner
accepts that as good enough (2026-12-07). The design does not stack guards to chase it. Errors in the
learned value cost travel time, or are fixed upward the next time it falls short (§3.3). Safety comes
from one bound that does not use the learned value at all (§3.4).

Rest never enters it. `head_mm` and `hub_mm` keep their RB-25 meaning and rules (X4, N4).

## 3. The design

### 3.0 Part 1: a slot not proven clear of the hub stops its siblings (case 4)

**3.0.1 Rule.** No slot of a head moves forward while a sibling on that head is not proven clear of
its shared hub. "Not proven clear" means UNKNOWN, or EXACT or BOUNDED past its hub (`_behind_hub`
false). The check runs in `_clear_path_for` after every `_pull_home`, and before any reseat, load,
staging or locate of another slot.
- Outside a print, the action is refused, with no pause left behind (owner: stop wording outside a
  print).
- Inside a print, it pauses through `_pause`, so RESUME re-enters and tries the same order again.
- The refusal names that sibling, with what its record says (§3.0.3).

Today the check exists only for a locate that ended in a contact with the head empty (:996-1005).
Part 1 makes it general.

**3.0.2 The way out: the stranded slot backs off by what it fed, then the slot found in the tube
is withdrawn.**

Suppose a sibling X, located by `_clear_path_for`, reaches the head's sensor while the head's record
names another slot Y in transit. Then X is the filament in the shared tube.

0. **Y's forward count is on disk.** Every forward command of a load writes, before it runs, the
   in-transit record's `fed_mm`: the measured forward travel of this load so far. After each command
   it writes the measured value. It is a lower bound, because a command interrupted by a restart is
   not counted.
1. **Y backs off first** (the hub-jam rule): by `min(fed_mm, 105)`, measured, so it never goes behind
   where its load started. If `fed_mm` is 0 or absent, Y does not move.

   **Rev 9: Y = `in_transit_out`** (replaces rev 8's text). The head's record says Y was being
   *unloaded* when it stopped (an interrupted Unload or swap-out). Y's tip is anywhere between the head
   sensor and its unit, and `fed_mm` (a load count) says nothing about it. Y is **localized while X is
   still at the head sensor**, before X is withdrawn (hub-jam rule: the incoming filament is placed
   clear of the hub before the occupant moves):
   - Y moves forward in bounded short chunks (`_localize`'s edge-feed chunks), with the slot-empty
     flag checked before and between chunks (§3.4.2). X fills the shared tube from its merge to the
     sensor, so Y **cannot pass its own merge**: the locate ends in a contact at or behind it.
   - **contact (rev 10, S-b):** Y backs off **150 mm by the max reverse count** where room allows, and
     must be **at least 80 mm (`hub_margin_mm + hub_spring_mm`) behind the contact by the min count**.
     Commands are sized as §3.4.1 (S-a). Room:
     - **Y's `hub_mm` known:** Y's merge contact is a known point, `hub_mm + hub_margin_mm` from rest
       (A4: 161 + 50 = about 211 mm). The back-off is `min(150, hub_mm + hub_margin_mm)` by the max
       count, so Y stays at or ahead of rest. If the contact was in fact short of the merge (a snag), Y
       ends at most that much further back, and the slot-empty stop (§3.4.2) ends anything that would
       leave the unit.
     - **Y's `hub_mm` unknown:** the back-off is also clipped so Y is never pulled behind where its
       localization began (Y's position from rest is unknown).
     - Y's pair start (§3.4.1) is this backed-off point: merge-relative. There is no `localized`
       allowance (rev 8's `hub_margin_mm` allowance is dropped; with S-b's clip this answers the rev 8b
       review's S4), and the `_blocked_at_hub` short retreat does not apply to Y, because Y's start is already defined by its merge.
     - If Y cannot be put 80 mm behind its contact by the min count within that room (Y's tip was
       already at the merge and `hub_mm` is unknown), X is **not** withdrawn: the Unload stops with the
       evidence (§3.0.3: Y met resistance at once; X at the sensor). Idle: refused, no pause. In a print:
       pause; RESUME re-localizes Y (§3.4.2).
   - **budget run out / slot empty:** stop with the evidence; X does not move.
   - Only after Y's back-off is X withdrawn (step 2), and Y then enters the pair (step 3).
   - **When X did not reach the sensor** (X's locate ended in a contact and X is CLEAR, so §3.0.2's
     premise does not hold) and the head record is Y `in_transit_out`: Y localizes toward the sensor with
     nothing at it.
     - **sensor:** Y is at the head sensor and is unloaded by its own plan as the slot in the head; no
       pair runs. Y's arrival is passage past every merge, so X's CLEAR record gains passage evidence
       (as §3.1 step 5).
     - **contact:** as above (back off 80 mm, clipped), then the head is in the §3.0.1 "contact with the
       head empty" state, which is today's stop with the evidence.
   - Nothing probes from an unknown start. A Y with neither an `in_transit` record with `fed_mm` nor an
     `in_transit_out` record is treated as `in_transit_out`.
   - **`in_transit` Y with an undercounted `fed_mm`** (a crash mid-command, §11): Y backs off
     `min(fed_mm, 105)` as step 1 says, and its pair start is that point. If Y is in fact still at its
     merge, its first contact comes within a few mm, and §3.4.1's min-count check (B at least 80 mm
     behind the contact without going behind its start) cannot hold: the pair stops with the evidence
     before the occupant moves. The undercount can delay the stop, never move the occupant past Y.
2. **Then X is withdrawn** from the sensor by its plan (§3.2), within its bound (§3.4). X's locate run
   to the sensor is X's measured forward run for that bound.
3. **Then Y comes in as the incoming slot of the swap pair**, with X as the occupant, exactly as in
   §3.1: Y's passage proves X clear and teaches X's `clear_mm`. Y is then unloaded by its plan, or the
   Unload fails with the §3.0.3 text.

Inside a print the order is the same. A failure pauses, and RESUME re-enters at `_clear_path_for`
from the records.

**3.0.3 Messages name every possible cause, from the evidence.** Resistance met by a moving slot Y is
reported with:
- Y's own measurement;
- the record of every sibling not proven clear of the hub.

Possible causes are listed without choosing one (the evidence-and-causes style of d0eddd5).

**Rev 8: order and distances.**
- The distance quoted for Y is **where Y met resistance, measured from Y's start** (its contact
  point), not Y's cumulative forward travel across rounds. int-15's "A4 fed about 517 mm" becomes
  "A4 met resistance about 214-269 mm from where it started" (the range over the rounds).
- The order follows the occupant's expected clear point E (§3.4.3, rev 8b):
  - **occupant withdrawn past E** and Y's contact did not move over the 200 mm window (the no-progress stop): first
    "something in Y's path at about N mm from its start", then the occupant's record and total withdrawn;
  - **occupant not yet past E** (any other stop: Y's bound, slot-empty, a backstop cap), or no
    E known: first "the occupant's filament still in the shared tube", with its total withdrawn, then
    something in Y's path. This is the rev 7 order.
- Any reverse decoder/motor anomaly (§3.4.2) is stated as data, after the causes: "A4's ACE counted
  about 20 % more travel back than its motor did".
- User text uses labels only (Head 2, A1, ACE A); unit and head ids stay in the log lines.

For an int-15-like stop before E (say A4's slot reads empty after the fifth contact):

> Head 2 could not be unloaded. A4 met resistance 5 times at about 214-269 mm from where it started,
> while A1 was pulled back 1296 mm from Head 2's sensor. Possible causes: A1's filament still in the
> shared tube; something in A4's path about 214-269 mm from where it started. A4's slot in ACE A now
> reads empty. A4's ACE counted about 20 % more travel back than its motor did. Check where A1 and A4
> join the hub, then try again.

For a stop past E (a snag in B's path, Head 4, B1 occupant with U = 1650 - 100, E = 1175 from Head 4's
measured routes):

> Head 4 could not be loaded. A3 met resistance 3 times at about 300-310 mm from where it started, and
> that point did not move while B1 was pulled back from 1175 to 1375 mm from Head 4's sensor, past where
> it should have cleared the hub. Possible causes: something in A3's path about 300-310 mm from where
> it started; B1's filament still in the shared tube. Check A3's tube up to where it joins the hub, then
> try again.

For the int-13 case:

> Head 2 could not be unloaded. A4 fed 170 mm toward Head 2 and met resistance. A1 was last pulled
> back 910 mm from Head 2's sensor, which does not show it is clear of the shared hub. Possible
> causes: A1's filament still in the shared tube; something in A4's tube. Check where A1 and A4 join
> the hub, then try again.

With no sibling in doubt, the text names Y alone, as today.

The same builder serves:
- `_reseat_stranded`'s two texts (select.py:2708-2724);
- the met-resistance and no-arrival feed failures (select.py:2891 and :2973);
- `_clear_path_for`'s "may still be in head's tube past the hub" text;
- the §3.0.1 refusal;
- `_pull_back_failed`.

**3.0.4 Wording for the context.** The duplicated suffix and "then RESUME" while idle both come from
reasons that hard-code a next step.

*One next step, worded for the context.* Every coordinator reason that tells a person what to do next
ends with `retry_words(self)` (openace/coordinator/wording.py): "try again" when idle, "press Resume to
try again" only while a print is active or paused for this job. Sites that hard-code the next step
today, all moved to `retry_words`:
- adaptive_flow.py :245, :471, :484, :500;
- select.py :729, :940, :957, :2891, :2973-2974 (the int-13 "then RESUME" text);
- head_identify.py :222;
- recovery.py :595;
- select.py :1552 and :1561, which say "press Resume to try again" even in a person's own load.

Sites already built with `_in_print()` stay correct, but they call the same helper so there is one
rule. `retry_words` and `_in_print()` are reconciled into one predicate: a print is printing, or is
paused with this job's resume record.

*No wrapper repeats it.* `cmd_UNLOAD` (klipper/extras/openace.py:8066) appends "Try again." only when
the reason does not already end with a next step. The same applies at :4889 and :5070. One helper,
`_with_next_step(reason, step)`, compares case-insensitively on the last sentence.

*A sweep test pins it.*
- `tests/contracts/test_next_step_wording.py` scans `openace/coordinator/*.py` string literals. It
  fails on "RESUME", "press Resume" or "Resume" not built through the helper; docstrings, comments and
  log calls are excluded.
- Behavioural tests drive the int-13 path idle and paused (§6).

**3.0.5 Would Part 1's refusal ever fire in normal use once Part 2 lands?** Almost never. A sibling is
UNKNOWN only after a `fallback` withdrawal. It is then located first (N10), and the locate ends in a
contact (CLEAR), at the sensor (§3.0.2), or in a stop or failure (today's paths). It stays UNKNOWN only
when the locate's whole budget runs with no contact and no sensor. That is a sensor or route anomaly,
the one case where refusing, with the evidence, is the next sensible thing. On int-13 the refusal
would not have fired: A1 reached the sensor.

### 3.1 Learning `clear_mm`: measured retracts until the hub clears

These steps run in a swap from A (in the head) to B.

1. **Start at a sensor-confirmed point.** A is at the head sensor: it was loaded, or located to the
   sensor. Its retract is counted from the inlet clear, in the ACE's reverse count. This is
   `clearance_observed_mm`, which the recipe already accumulates.
2. **Retract A in measured steps** (§3.2 gives the first step). The hub-jam order is unchanged: B is
   behind the hub before A moves (located or CLEAR), and B retreats before A moves again.
3. **Proof that the hub is clear.** B, the swap's own incoming feed, either:
   - reaches the head sensor, or
   - feeds more than `HUB_BLOCK_SLACK_MM` (25) past the point where it stalled earlier in this swap.

   At that moment A's retract total is W (A did not move while B fed). No extra moves are added.
4. **Save.** If A's `clear_mm` is unknown, `clear_mm[A] := W + CLEAR_MARGIN_MM`, saved at once (after
   the commit, with the other distances). One clean measurement is enough (owner).
   - `CLEAR_MARGIN_MM` = 25, shipped. It covers the reverse count's error near the hub, and it is sized
     to fit inside the bound (§3.4).
   - A is then retracted the extra margin, within its bound, so it rests where later swaps will park
     it.
   - Log line: `A1: clears the hub after 1240 mm from the head (saved 1265 mm)`.
5. **Record A as CLEAR**, with `back_mm` = its total retract count from the sensor (passage evidence:
   B passed the merge, so A is behind it).

If B is blocked (a contact), today's alternation runs: B retreats first, A retracts one more step, B
retries. Steps are 100 mm while A's `clear_mm` is unknown (today's `rollback_source(100)`) and
`hub_backoff_step_mm` (25) when it is known. The proof is the first time B gets past, so the learned
value is within one step of what was needed, never less. A too-coarse step only costs travel time.

### 3.2 Using `clear_mm`

**Swap plan** (`_plan_withdrawal`, "swap"), in this order, each limited by the bound of §3.4:
1. `hub` (`hub_mm` and `head_mm` known): unchanged.
2. **`clear`** (`clear_mm` known): retract `clear_mm`, stepped at most `withdraw_step_mm` per command.
3. `rest` (`head_mm` only): unchanged.
4. `fallback`: `_fallback_floor`. It now also takes the `clear_mm` of the head's other slots (the
   smallest), never below `retract_mm`.

**Self-correction upward.** If B is blocked after A was parked by `clear_mm`:
- B retreats, A retracts one `hub_backoff_step_mm`, and B retries;
- on B's pass, `clear_mm[A]` is raised by the total extra retracted;
- this repeats until B passes, or A reaches its bound (§3.4).

It never lowers the value and never asks anyone anything.

**Unload on a route with only `clear_mm`** (owner decision, 2026-12-07):
- The Unload parks the slot by `clear_mm`, recorded CLEAR with `back_mm`, instead of the unproven
  900 mm.
- It closes silently as today. No new user text, and nothing new on the slot cards.
- A later `TO_UNIT` eject still walks it into the ACE until the slot reads empty.

`clear_mm` is never written into `hub_mm` or `head_mm`, and when the pair is complete the `hub` plan is
used.

### 3.3 Bad values

| Case | Effect |
|---|---|
| Too long (a coarse step, or the incoming slot was held by something else that then freed) | A is parked deeper than needed: more travel, still within §3.4 |
| Too short (the tube changed, or a reading error) | the next swap's contact raises it by one step |
| A snag in B's path | Rev 8: B's contact stops moving, so after 2 no-progress occupant steps the swap stops with the evidence message (§3.4.3), B back at its start. A never goes past its bound in any case (§3.4). |

### 3.4 Safety: a slot never retracts further than where its current load started

For the slot in the head, the head's load record keeps the evidence of where its load started:
- **`run_mm`**: the load's measured forward run from its start to the head sensor (forward counts,
  less any retreats of that load);
- **`start_back_mm`**, when that start was itself reached by a counted retract from this head's
  sensor (a parked slot, `back_mm` on its CLEAR record): that retract count.

The **route** also keeps **`reach_mm`** in `slot_distances`: the largest `run_mm` ever measured on
it. A fingerprint change drops it. It covers two cases (rev-5 review):
- a load that started inside the shared tube, where its own run is short of the merge (int-13's
  §3.0.2 case, an Unload, or a T(A) with nothing learned);
- the room an upward correction needs when a parking lands exactly on its bound.

The bound on any retract of that slot from the sensor, in reverse counts, is
`B = max(run_mm, start_back_mm, reach_mm) + (capture - reverse_before)`:
- every load starts from a point where the spool was feeding the filament, so going no further back
  stays inside the unit;
- `start_back_mm` compares a reverse count with a reverse count, so a converged parking at `clear_mm`
  is not cut short by the reverse error (the rev-4 review finding).

The ±8 % reverse error applies to the bound as to everything else, and the owner accepts it. It is
small against the feeder's 100 mm grip behind rest only when the run is short. The H6 watch covers
the long ones.

**Margin sizing.**
- In the learning swap, A's previous run started behind the merge (located or parked), so
  `run_mm >= W - step` and usually more. `CLEAR_MARGIN_MM` = 25 therefore normally fits. If it does
  not, A parks at the bound, which is already proven clear (B passed at W).
- In later swaps, A's start was its own parking at `clear_mm`, so `start_back_mm = clear_mm` and
  parking lands exactly on the bound, not past it.

**When the bound is reached and B is still blocked:** the swap stops, B having retreated first. The
§3.0.3 evidence message names both slots, A's retract count and B's contact. Inside a print it pauses;
RESUME tries again from the records. A is never pulled further.

**Plain parking and steps are bounded differently.**
- A plan's own withdrawal (`clear`, `hub`, `fallback`, §3.0.2 step 2, Unload parking) is bounded by
  `B`.
- **Steps past the plan** (the alternation and the upward correction) stop at `0.92 x B` **only when
  B is a run that started at rest**, where just the feeder's 100 mm grip lies behind it. The bound is
  then read at the worst measured under-read, so a snag cannot walk a slot past its grip one step at a
  time. From a start behind a merge, the hub-to-unit length absorbs the reverse error, so the steps
  stop at B itself (rev-6 delta 1). Otherwise every learning swap with S above about 550 mm, which is
  all of Head 2, would stop short, with no room for the upward correction.
- **A run whose start is not known to be behind a merge** (UNKNOWN, or a locate from inside the
  shared tube) sets no bound of its own. `reach_mm` is used if known, otherwise today's alternation
  (rev-6 delta 2). P1 runs with no `reach_mm` seeded, which is the state right after deploy.
- The `rest` plan is already bounded by rest.

**No bound known** (no `run_mm`, `start_back_mm` or `reach_mm`: a legacy record, or a restart before
this build):
- the plan's withdrawal is `retract_mm`, as today;
- **today's alternation then runs, up to its own caps** (`adaptive_corrections`,
  `adaptive_clearance_mm`). `retract_mm` does not cap the steps.
- **Rev 8:** the alternation is also subject to §3.4.1-§3.4.3 (B's bound, the slot-empty stop and the
  no-progress stop). In practice the no-progress stop ends a blocked pair long before 30 corrections.

### 3.4.1 Rev 10: the incoming slot's two-sided retreat

The slot moving forward and back in the pair (B, the incoming slot) is bounded by **its own pair start**,
and must be **clear of its contact** before the occupant moves.

- **B's pair start** is where B stood when this pair began: REST, a parked CLEAR (`back_mm`), the point a
  locate left it at, the backed-off point of §3.0.2's localization (merge-relative), or an `in_transit`
  Y's point after its `min(fed_mm, 105)` back-off. It does not move during the pair.
- **Two counts.** Forward travel is the decoder's forward count (forward counts agree; §1.4 item 6). For
  reverse travel both the decoder and the motor are read. From the pair start:
  - `P_lo = forward - sum(max(|decoder|, |motor|))`: B as far back as it can be;
  - `P_hi = forward - sum(min(|decoder|, |motor|))`: B as far forward as it can be.
- **Contact** in round k: `C_k = P_lo` and `C_k_hi = P_hi` at the contact.
- **Retreat target:** after a contact B retreats to **`P_lo = 0`** (its pair start) by the max count. No
  command takes `P_lo` below 0. The target is the pair start, not the round start, so disagreement does
  not compound across rounds.
- **Clearance check, before the occupant moves:** `C_k_hi - P_hi >= R`, with
  **R = `hub_margin_mm + hub_spring_mm` (80)**: by the min count B is at least 80 mm behind this round's
  contact. If the retreat to `P_lo = 0` cannot give that (the start is closer than 80 mm to the contact
  by the min count), **the pair stops** before the occupant moves, with the evidence (§3.0.3 order).
  Idle: refused, no pause. In a print: pause; RESUME re-localizes B (§3.4.2).
- **Why 80 by the min count keeps B behind `merge - hub_margin_mm` under both truths.**
  - B's contact is at or behind its merge: B cannot pass the merge while the occupant fills it, and a
    contact short of the merge is further back still. Forward counts agree, so the contact point is not
    overstated.
  - The real reverse travel is at least the smaller of the two counts, whichever count is true (decoder
    true: real = the decoder; motor true: real = the motor; both are >= the min).
  - So B's real tip is at least 80 mm behind its contact, hence at least 80 mm behind the merge, which
    is 30 mm (`hub_spring_mm`) more than `merge - hub_margin_mm` requires.
  - And the real reverse travel is at most the larger count, so `P_lo >= 0` means B is never behind its
    start under either truth.
- **Disagreement is evidence only.** The decoder/motor ratio of each reverse command is reported
  (§3.4.2) and never stops the pair by itself. It is used only to size commands (below).
- **Creep stop (any E).** If `C_{k+1} < C_k - HUB_BLOCK_SLACK_MM` (25), B's real start is creeping toward
  the contact (the max count over-reads and the retreats fall short), and the pair stops with the
  evidence, whatever the occupant's withdrawal. A slower creep shrinks each approach until the
  80 mm clearance check fails, which stops the pair the same way.
- **Reverse command sizing (S-a; rev 10b).** Applies only to B's retreats, Y's localization back-off
  (§3.0.2) and occupant steps past the plan. **A plan withdrawal (including a converged park to
  `clear_mm`) stays one command, as today**, by the decoder count it was learned in.
  - `r_max` is the highest reverse ratio `|decoder| / |motor|` (or its inverse, whichever is above 1)
    seen for this slot in this session; it is updated after every reverse command (int-15's rose
    1.19 -> 1.23 -> 1.25).
  - **Main chunk:** `remainder / (1.1 x r_max)`, about 90 % of what is left to the target `T` by the max
    count, so a ratio that rises by up to 10 % between commands still does not overshoot.
  - **Top-ups:** then `remainder / r_max` with the updated `r_max`, until the remainder is under 5 mm. No
    command under 5 mm is sent.
  - **First command** of a slot with no ratio seen: at most 50 mm, commanded as `min(remainder, 50) / 1.1`;
    its reading sets `r_max`. An unseen ratio up to 1.3 then overshoots `T` by under 5 mm.
  - **Resolution:** `P_lo` below 0 by up to 5 mm (the command resolution) is not a stop and does not
    move B forward again; beyond 5 mm it is the anomaly below.
  - Commands are in the ACE's commanded length, which tracks the motor.
- **int-15 with this sizing (S-e)** (A4, decoder 1.2x motor; a pair start 150 mm behind A4's merge by
  the decoder after §3.0.2's back-off):
  - Localization back-off, target 150 by max: first command 50 / 1.1 = 45 mm, read decoder 54 / motor
    45 (`r_max` = 1.2); main chunk 96 / 1.32 = 73 mm, read about 88 / 73; top-up 8 / 1.2 = 7 mm. Total
    decoder about 150, motor about 125: 125 >= 80.
  - Round 1: approach 150 to the merge, `C_1` = 150. Retreat to `P_lo = 0`: main chunk 150 / 1.32 =
    114 mm, read about 140 / 114 (ratio now 1.23, `r_max` updated); top-up 10 / 1.23 = 8 mm. `P_lo` about
    0; clearance by the min count about 122 >= 80. A1 may step.
  - Decoder true (as on A4): B is back at its start every round and the contact stays at 150; the pair
    runs until A1 clears and A4 passes. Motor true: B's start creeps forward 25 mm, then 21, 17 a round;
    the clearance check fails after about five rounds (approach 72, 60 by the min count) and the pair
    stops; B was at least 80 mm behind the merge before every A1 step.
  - Compare int-15 as it ran: 219 mm commanded, decoder 258, 44 mm behind the start on round 1, and
    248 mm behind by round 4.
- The top-up at adaptive_flow.py:445-462 ("required = approach + spring") and RB-25's per-round
  `_rest_command_mm` share no longer drive B's reverse commands. The `hub_point` short retreat
  (:412-424) is a request clipped by the same rules and does not apply to a merge-relative Y.
- `drift` (:463) is replaced by `P_lo`/`P_hi`. A `P_lo` more than 5 mm below 0 is an anomaly: stop,
  evidence, nothing further moves B backward.
- **Count basis (rev 10b).** Learned `clear_mm` and parked `back_mm` are decoder counts (the recipe's
  measured travel, adaptive.py:466). Learning, parking to `clear_mm`, E and the no-progress window use the
  decoder count, as learned. The max count is used only for bounds: `P_lo >= 0` and the occupant bound
  `U`. Head 4's converged routes therefore park exactly as today.
- **Rig invariant for every pair test (§6.3):** before every occupant command, B's real tip is behind
  `merge_B - hub_margin_mm`, and B's real tip is never behind its pair start (rev 11: never more than `F`
  behind it, below).

**Rev 11: B's floor `F` (int-17, §1.5 R-c).** Replaces "No command takes `P_lo` below 0" above.
- At the pair's begin B gets a floor `F`, fixed for the whole pair. No command takes `P_lo` below `-F`.
  - **Rev 11b (S1): `F = min(R, U_B - back_mm)`, at least 0,** when B's pair start is a parked CLEAR
    with `back_mm` (a converged park, or where a learning swap left it). `U_B` is B's own rest-anchored
    `U` (§3.4.4, sources 1-3): B never passes it by the larger count. With no rest-anchored `U_B`, `F = 0`:
    a `back_mm` checked only against a start-anchored bound gets no free 80 mm.
  - **REST: `F = 0`** (rev 11b). A slot at rest already lies past its `U_B` (`route - 100` from the
    sensor). Rev 11's REST row is withdrawn.
  - **`F` = what is left of `fed_mm` after its back-off, at most `R`**, for an `in_transit` Y after its
    `min(fed_mm, 105)` back-off. Y never goes behind its load start by the counts (rev 9), so R8-8d's
    undercounted Y still stops before the occupant moves.
  - **`F = 0`** when the pair start is a **localization back-off point** (§3.0.2, §12). The 80 mm
    hub-jam back-off was already made from there; a second one would stack up to 160 mm behind where the
    localization began. `F = 0` also applies when the start is unknown.
- **The retreat target is unchanged: `P_lo = 0`.** B goes further back only when, at `P_lo = 0`, the
  smaller count would put it less than `R` behind this round's contact. It then continues, sized as above,
  until it is `R` behind the contact by the smaller count, never past `P_lo = -F` by the larger count. If
  both cannot hold, the pair stops on `clearance`, as today.
- **No compounding.** `F` is measured from the pair start, not the round start. The creep stop and the
  `P_lo < -F - 5` anomaly stop apply as before.
- **Why this is inside the unit.**
  - It is the 80 mm the lead accepted for a localization start (§12, N2), and S1 caps it so B never
    passes its own rest-anchored `U_B`: B stays at least 100 mm ahead of rest by the larger count, as an
    occupant does.
  - An `in_transit` Y never goes behind its load start.
- **Where B ends.** If the pair ends with B behind its pair start (a stop, or the operation closing), B's
  record is written from the new point: a parked CLEAR gets `back_mm` plus the extra decoder travel. The
  next pair therefore starts from where B really is.
- **No learning from it (S5).** A load whose pair took B below its pair start by more than the 5 mm
  resolution learns no `head_mm`, and its run is recorded as start-anchored (never source 1 of `U`).
- **int-17 T1b under rev 11b.** A1's start is its parked CLEAR (`back_mm` 1452) and `U_B` = 1500 (route
  1600 - 100), so `F` = min(80, 48) = 48.
  - A1 meets A2 at 31 mm. It retreats to `P_lo = 0`: clearance 26 by the smaller count.
  - It continues to about `P_lo = -48`: 79 behind the contact by the smaller count, within the 75 mm
    check (80 less the 5 mm resolution, §12).
  - A2 then steps from 1456 (the plan, now uncapped under `U` = 1550) toward E = 1477. A1 retries and
    passes.
- **Stop text (R-d).** The contact is booked before the clearance, anomaly and creep checks, so every stop
  quotes it, for example: "A1 met resistance once at about 31 mm from where it started, while A2 was
  pulled back 1433 mm from Head 2's sensor. ... A1 could not be pulled back far enough from where it met
  resistance without leaving its route."

### 3.4.2 Rev 8: slot-empty is a stop; reverse disagreement is evidence only

- **Slot-empty, for both slots.** (Rev 9: stated for the occupant too, so a long occupant walk on a
  head with no measured E cannot walk the occupant out of its unit unnoticed.) The ACE slot-empty flag
  for B and for the occupant is read **before each command**
  of the pair and **between commands** (each backoff, each probe, each rollback step, each localization
  chunk). If it reads empty for a slot that was present when the pair began, the pair stops at once:
  no further command to either slot; the swap stops with the evidence (pause in a print, refusal idle,
  owner rule "ACE slot-empty flag is a stop condition"). It is never treated as "unloaded" inside a pair.
- **Reverse disagreement.** For each reverse command of B or the occupant, `ratio = |decoder| / |motor|`.
  When `ratio` is outside 0.9-1.1 on a command of at least 50 mm, the command is recorded as an anomaly
  (slot, command, both counts). It is reported in the evidence text (§3.0.3) and the log, once per slot
  per pair. It never extends motion: the bound uses the larger magnitude (§3.4.1), and no top-up is
  computed from the smaller one.
- The ±8 % owner acceptance (§2, R1) is unchanged; 10 % is the reporting threshold, above it.
- **RESUME / try again after a slot-empty, bound, two-sided or creep stop** (rev 9, N2) re-localizes B
  first (§3.0.2's chunked locate, with the occupant not moved), and the pair restarts from that new
  start. If B's slot reads empty, B is not moved: the action is refused (idle) or stays paused (print)
  naming B's empty slot, until the slot reads present again (a reinsert gives REST, as today). The
  occupant is never stepped by a RESUME before B has a new contact.

### 3.4.3 Rev 10: no-progress stop, judged over a 200 mm window past E

Owner rules: "measured retracts until the hub clears, and then the hub distance is good enough"
(2026-12-07), "a short move is progress; stop only on no progress", "stop after 2 tries in a row with
no progress", "no blind retracts", "no full-length retract unless the head sensor confirms filament".

A fixed contact for B has two causes that look the same: the occupant still past the merge (§1.2,
int-13; §1.4 item 7, int-15), and something in B's own path. The occupant's withdrawal tells them apart:
before it should have cleared, a fixed contact is the expected merge contact; past it, it is not.

- **The occupant's withdrawal** is its total retract from the head sensor, kept in two counts (rev
  10b): `W` by the decoder (`clearance_observed_mm`, the basis of `clear_mm`), used for E, the window and
  learning; and `W_max` by `max(|decoder|, |motor|)`, used only against the bound `U`, so the bound is
  never understated. Steps past the plan are sized as §3.4.1.
- **Expected clear point** `E = max(occupant's own clear_mm, head value)` (§3.4.4). The max matters for
  chained hubs (R3).
- **Occupant bound** `U` (§3.4.4). No occupant step takes `W_max` past `U`; a step that would is clipped
  to it, and an occupant at `U` with B still blocked stops the pair with the bound text (occupant-first).
  **An occupant with no `U` takes no steps past its plan withdrawal** (rev 10b): if B is blocked after
  the plan withdrawal, the pair stops with the evidence (occupant-first). This overrides rev 7 §3.4's
  "No bound known: today's alternation runs up to its caps" and test 8e.
- **Below E:** occupant steps are not judged, and **each step is clipped so `W` does not pass E**. The
  alternation continues until B passes (§3.1 proof) or a bound, clearance, creep or slot-empty stop.
- **At E:** because of the clip, the first contact with `W >= E` happens at `W = E` exactly. It sets the
  reference `C_ref`, with `W_ref = E`. A later contact with `C >= C_ref + HUB_BLOCK_SLACK_MM` (25) is
  progress and resets the reference to `(C, W)`. Steps are clipped so `W` does not pass
  `W_ref + NO_PROGRESS_WINDOW_MM` (200, shipped). When `W` reaches `W_ref + 200` with no progress, the
  pair stops: B retreats to its start, the occupant does not move again, and the swap stops with the
  evidence (B's contact mm per round, `W`, E and where E came from, any §3.4.2 anomaly). Idle: refused,
  no pause. In a print: pause.
  - Without a progress reset, `W <= E + 200` holds exactly.
  - The window is in mm, not steps: with 100 mm steps it is two steps (the owner's "2 tries in a row"),
    with 25 mm correction steps it is eight.
- **E unknown** (no own `clear_mm`, nothing measured on the head, no target default): steps are not
  judged; they run under `U` and the slot-empty stop, or not at all with no `U`. `adaptive_clearance_mm`
  (3000) and `adaptive_corrections` (30) remain backstops only.
- This applies on every path that runs the pair alternation (the swap, `_reseat_through_pair`, §3.0.2).
- RESUME / try again after a no-progress stop re-localizes B first (§3.4.2) and keeps `W`, E and the
  reference from the records. It does not grant another window against the same evidence (owner:
  "retries resume, never restart"): the next occupant step needs a new B contact that moved.

**int-15 under rev 10:** A4 is localized while A1 is at the sensor and backed off 150 mm (decoder), then
A1 is withdrawn 896. A4's 1.2 ratio is reported and does not stop the pair (§3.4.1). Head 2's interim
E = 1500: A1 steps 896 -> 996 ... -> 1496 -> 1500 (clipped) unjudged, and on the int-13 evidence A4
passes at about 1500; A1's `clear_mm` is learned. Had A4 still been blocked, the window would end at
`W` = 1700, which is also the interim bound `U`.

**int-13 T1 under rev 10:** contacts fixed at the merge while A2 goes 900 -> 1500, at or below E = 1500;
A1 passes on cycle 7 as before.

### 3.4.4 Rev 10: where E and the occupant bound come from

Layering (core vs target rule): measured data first, in core; a target constant only where nothing is
measured.

**E's head value.**
1. **Core, from measured routes.** The largest, over the head's slots, of `head_mm - hub_mm +
   hub_margin_mm` (both measured) and the other slots' learned `clear_mm`. These are the terms
   `_fallback_floor` (slot_distances.py:434-456) already collects; it takes the smallest (a withdrawal
   that cannot pull a slot past its own rest), E takes the largest (the furthest merge any incoming slot
   may need cleared). No `retract_mm` floor. Whenever a measured `head_mm - hub_mm` exists, it is used.
2. **Target default, only for a head with nothing measured.** The ZR-Ultra target
   (`openace_printer_zr_ultra.py` / its adapter, not core, not a user config key) answers
   `expected_clear_mm(head)`. A target without the hook returns None.
3. Otherwise E is unknown (§3.4.3).

**Occupant bound `U`** (rev 11; replaces rev 10's list). `U` is measured from the head sensor, which is
`W`'s basis, by the max count. It is the first known of:
1. **this load's run, when it started at REST**: `0.92 x run_mm` (§3.4's rule for a run from rest);
2. its measured **`head_mm`** (from a clean rest) minus `FEEDER_GRIP_MARGIN_MM`;
3. the target's shipped **`route_mm(head, slot)`** (rest -> sensor, H0) minus `FEEDER_GRIP_MARGIN_MM`;
4. **only when none of 1-3 is known:** the largest start-anchored value: this load's run from a
   non-REST start, `start_back_mm`, `reach_mm`;
5. the target's interim `U` for the head.

**Rev 11b (B1): `U` is the max of whichever of 1-3 are known** (not the first), else 4, else 5.
- 1-3 are **rest-anchored**: they say where the slot's rest is, which is what staying within the feeder
  grip is about. Each is a safe bound alone, so their max is safe. The max matters because a REST record
  is not always at rest: a to-rest Unload commands `_rest_command_mm(_withdrawal_origin(...))`
  (unload.py:797-806), which under §9 R7's model leaves the slot about 150-180 mm ahead of rest while its
  record says REST. Source 1 from such a start understates the route (A1: about 1325 against a clear
  point of 1452), and the route or `head_mm` corrects it.
- 4 is **start-anchored**: it says only that the slot was once fed from some start. A start ahead of rest
  gives a value short of the route (int-17: A2 1550 against about 1650). A start after a localization
  near rest can lie up to about 80 mm behind rest (§12), which gives a value long of it.

**No conversion (R-b).** `U` is compared directly with `W_max`, which is counted from the inlet clear (the
sensor's clear edge). `run_mm` is counted to the sensor's trip, so the distance back to the load's start
in `W`'s terms is `run_mm`. Rev 10's `bound + capture - before` (`_rb25c_cap`) is dropped for `U`.
- **The plan withdrawal's cap** (unload.py:809-812) **is `U`** as well, by the commanded length. One
  number bounds the occupant, for the plan and for the steps.
- **The unproven-sibling step** (`_rb25c_step_unproven`, §11.1) limits `back_mm + step` by the same `U`.
  It used `reach_mm`, which now applies there only as source 4.

**Why start-anchored sources are not in the max.**
- **A max over them too** would let a start-anchored run from a localization start 80 mm behind rest raise `U` above
  `route - 100` by up to about 180 mm. That is int-15's direction.
- **Min** would keep int-17: any slot that loaded from far out gets a `U` short of its merge.
- **Marking runs with their start's evidence** is what the order does. The start kind is already
  recorded (`_rb25c_start`, REST or not), and it decides which group a run belongs to.

Head 2 under rev 11b, from the shipped routes (and any larger rest-anchored source): **A1 1500, A2 1550,
A4 1525.** The measured and interim E values are all at or below these.

**Sensor hysteresis.** `run_mm` is counted to the sensor's trip and `W` from its clear edge. The two edges
differ by the switch's hysteresis, a few mm, small against the 100 mm grip margin; no term is added for
it.

`FEEDER_GRIP_MARGIN_MM` = 100, shipped: the feeder's grip behind rest (§3.4). **The occupant stays
within the feeder grip** (rev 10b wording): `W_max <= route - 100` by the max count, and the route is a
forward count. If both counts under-read the real reverse travel by the accepted 8 % (§2, R1), the real
tip can be up to 8 % further back than `W_max` says: on a 1650 mm route, `W_max` 1550 is at most about
1685 mm real, 35 mm behind rest and inside the 100 mm grip. The margin is sized for that error, not to
keep the tip ahead of rest.

**No `U`.** An occupant can have none of 1-4: a Head 4 slot after a fingerprint change (its `head_mm`
dropped; Head 4 ships no route lengths), a newly wired slot, or a target without the hooks. It then
takes no steps past its plan withdrawal, and a blocked pair stops with the evidence (§3.4.3). The first
load from REST on the new wiring measures `head_mm`, which gives it a `U`.

| Head | E | U with nothing measured | Source |
|---|---|---|---|
| Head 4 | **1175 mm, derived in core** | from `head_mm` (A3 1303, B1 1650) - 100 | A3 1303 - 501 + 50 = 852; B1 1650 - 525 + 50 = 1175; the larger. No target constant. The 323 mm gap is the chained-hub case (R8-7c). |
| Head 2 | **1500 mm, interim target default** | ~~1700 mm from the sensor, interim~~ **superseded by H0** (13b4b3a ships `route_mm`): `route_mm - 100` per slot, A1 1500, A2 1550, A4 1525; the interim 1700 applies only to a slot with no shipped route | Nothing is measured on Head 2. 1500 is the int-13 dev-time measurement (§1.2). 1700 is E + the 200 mm window. Both are marked interim in the target and in this spec; the deploy checklist (§8) requires the H0 values. |
| Heads 1, 3 | none | none needed | No shared-hub routes today. |

**Head 2 route lengths** (`route_mm`, rest -> sensor, for A1, A2 and A4 on Head 2) are dev-time
measurements taken on hardware in **H0, before the build ships** (§8). They are shipped in the ZR-Ultra
target. Until then Head 2 runs on the interim values above, plus the slot-empty stop on both slots.
(Rev 11b: H0 has shipped, A1 1600, A2 1650, A4 1625; the interim `U` row is superseded.)

**A rewire does not inherit a stale constant.** The target's E is consulted only while the head has
nothing measured, and a target route length only while that slot has no run from REST and no `head_mm`
(rev 11: a start-anchored run or `reach_mm` no longer displaces it).
Measured values drop on a fingerprint change and are re-learned, and the first passage after a rewire
learns a `clear_mm` that replaces the target's E. While a constant is in use on new wiring, a too-large E
or U is still capped by the slot-empty stop; a too-small one gives an early stop with the evidence. Neither
moves anything further than the measured values would.

**Rev 11 caveat.** A shipped `route_mm` now outranks a start-anchored run. After a rewire it is a stale
constant until the first load from REST measures `head_mm`. The shipped value is the smaller H0 reading,
rounded down, and the slot-empty stop still applies, so a stale route errs short.

### 3.4.5 Rev 11: when U is below E

E is the head's largest need: the max over its slots of the measured stretches and the siblings'
`clear_mm`, so that chained hubs are covered (R3). A given occupant may clear its partner's merge well
before E. On int-17's T2, A1 let A2 pass at W 1452 with E 1456. So `U < E` is not an impossible pair, and
it is not a reason to stop before anything moves. An up-front stop would also refuse a chained-hub
occupant whose route ends short of an upstream merge it never passes.

- **At pair begin**, `U < E` is logged with both sources: `swap pair A1 into h1 past A2: E 1477
  (measured), U 1450 (route); U is below E`. It does not stop the pair.
- **Steps are clipped at `min(E, U)`**, as rev 10 already clips at `U`. Below `U` the steps are unjudged,
  as below E.
- **B still blocked with `W_max` at `U`:** the pair stops with the bound text, occupant-first. Idle: a
  refusal with no pause. In a print: a pause. When `U < E`, the text adds where the head's other slots
  cleared:

  > Head 2 could not be loaded. A1 met resistance 3 times at about 31-40 mm from where it started,
  > while A2 was pulled back 1450 mm from Head 2's sensor, as far as openACE pulls it back; the other
  > slots on Head 2 needed about 1477 mm to clear the hub. Possible causes: A2's filament still in the
  > shared tube; something in A1's path about 31-40 mm from where it started. Check where A2 and A1 join
  > the hub, then try again.

  Labels only. The figure for the other slots is E as an integer; when E is the target's constant, it
  reads "are expected to need about".
- **`U` is never widened** from E, from the pair's evidence or from `reach_mm`. It changes only with a new
  rest-anchored source: a load from REST, which measures `head_mm`, or a shipped `route_mm`. Widening
  from E would use another slot's route to move this one, which is the int-15 hazard.
- **Target contract.** For every `ROUTE_DEFAULTS` head that ships `route_mm`, each `route_mm - 100` must be
  at least that head's shipped `expected_clear_mm`. `tools/deploy_check_rb25c.py` exits 1 otherwise.
  Head 2: A1 1500 >= 1500, A2 1550, A4 1525, so it passes. A target whose own constants guarantee
  `U < E` is a shipping error, not a runtime case.

### 3.5 Persistence

**FEATURE_LEVEL 12** (additive; an older build drops the new fields and its warning names them).

| Section | New field | Rule |
|---|---|---|
| `slot_distances` | `clear_mm` | null or a whole number in 20..5000; same fingerprint |
| `slot_distances` | `reach_mm` | null or a whole number in 20..5000; same fingerprint; only ever raised |
| load record | `run_mm`, `start_back_mm`, `fed_mm` | optional, finite, 0..PARKED_MAX_MM |
| `parked` | `back_mm` | now also allowed on a `clear` record |

A combination this build does not write reads as unknown (strict validation, as today).

### 3.6 What rev 4 had that rev 5 drops, and why safety does not need it

| Dropped | Why it is not needed |
|---|---|
| The reach and evidence-step machinery | §3.4's single bound replaces both. It does not depend on `clear_mm`, so no learned value can pull a slot out of its unit. Contacts need no proof of where they are: a contact only makes A step back, and steps stop at the bound. |
| Two-measurement confirmation | A wrong value cannot cause harm. Too long costs time inside the bound; too short self-corrects upward (§3.3). |
| The merge/tip/snag classifier and stall datums | Learning uses B's passage, not the contact's position, so it is the same under both contact models. A snag ends at the bound with the evidence message. |

**Kept:**
- the hub-jam order (B behind the hub before A moves; B retreats first);
- Part 1's guard;
- `fed_mm` for §3.0.2;
- the bound of §3.4.

That bound is the one guard that safety needs.

### 3.7 Owner rules, checked

| Rule | How |
|---|---|
| No full-length retract unless the head sensor confirms filament | Every learning retract starts at the sensor and stops at the §3.4 bound. |
| Hub-jam rule | Unchanged order; §3.0.2 backs off the stranded slot first. |
| A short move is progress | Steps are counted and nothing is a band. |
| Trust the head sensor | The start point and the proof are sensor events. |
| No stopgaps | `retract_mm` is unchanged; `clear_mm` is learned per slot. |
| Dev-time defaults, no user flows | `CLEAR_MARGIN_MM` is shipped; there is no new config. |
| Right slot, evidence only; no new user text | §3.0.3, §3.0.4; parking is internal. |
| X4, N4 | `head_mm` and `hub_mm` are untouched. |
| Rev 8: ACE slot-empty flag is a stop condition | §3.4.2: checked before and between every command of the pair. |
| Rev 8: stop after 2 tries in a row with no progress | §3.4.3: a 200 mm window past E (two 100 mm steps) with B's contact not moving. |
| Measured retracts until the hub clears (owner 2026-12-07) | Below E the occupant keeps stepping until B passes (§3.4.3). |
| Dev-time measurements ship as defaults; no user flows | §3.4.4: Head 2's route lengths measured in H0 and shipped in the ZR-Ultra target; interim E 1500 / U 1700 until then; E refined in H7. |
| No full-length retract unless the head sensor confirms filament; never past rest | §3.4.3-§3.4.4: every occupant has a bound `U`, at most its route minus the feeder grip, by the max count. |
| Core vs target separation | §3.4.4: core derives E from measured siblings; the target constant is a fallback only. |
| Incoming retracted clear before the occupant moves (operator 2026-09-26) | §3.4.1's two-sided check; §3.0.2 localizes Y before X is withdrawn. |
| Rev 8: no blind retracts; incoming retracted clear before the occupant moves | B goes back to its start, measured (§3.4.1), before each occupant step; past E, occupant steps that change nothing stop after 2. |

## 4. Alternatives rejected

- **(a) `head_mm` from the first load after a locate.** It would understate the route by `hub_mm`,
  and "to rest" would then mean far out.
- **Learning from contacts (rev 2-4).** It needed datums, a classifier and confirmation, and each
  layer opened a new hole. Passage is the event that matters and needs none of that.
- **Raise `retract_mm`.** A stopgap.
- **Chase the reverse error with fractions and margins.** The owner accepts ±8 %. The bound of §3.4
  compares like with like instead.

## 5. Convergence walk (ZR-Ultra geometry: hub 412/380 mm, head 1650/1400 mm)

| Swap | What happens | Learned |
|---|---|---|
| 1 (A to B) | B is located. A retracts by `fallback` (900). B is blocked; A steps 100 mm at a time until B passes at W. A retracts the extra 25 within its bound and is recorded CLEAR. | `clear_mm[A]` = W + 25 |
| 2 (B to A) | A is CLEAR (no locate). B retracts 900, then steps until A passes. | `clear_mm[B]` |
| 3 on | Each slot parks by its `clear_mm`, landing on its bound. The incoming slot passes first time: no locate, no steps. | none |

The head converges within two swaps. The first swap per slot costs the same alternation as today,
once.

## 6. Tests

New tests are in `tests/coordinator/test_slot_distances.py` unless noted, listed in writing order.
"Fails today" means it fails on d846296. `Tube` gains a tip-contact mode and a third slot, and its
`under_read` range covers 0.92 to 1.08.

### 6.1 Part 1

P1. **`test_unload_backs_off_the_stranded_slot_by_its_count_before_the_found_slot_moves`** (fails
    today).
    - Setup: A UNKNOWN (`back_mm` 900), its tip about 200 mm past the hub, with a free path to the
      sensor. B in transit, its tip at the merge, `fed_mm` on its record.
    - Check (direction fixed): no retract of A while B is within T of its merge.
    - B's first motion is a back-off of `min(fed_mm, 105)`.
    - **Base: the Unload succeeds**, with A 200 mm past the hub at the start, and the head ends
      empty with nothing in the shared tube.
    - Variants:
      - P1a: `fed_mm` = 40. B backs off at most 40 and never goes behind its start.
      - P1b: the alternation budget is 0. The Unload fails naming A.
      - P1c: in a print. It pauses; RESUME continues.
P2. `test_refusal_names_a_sibling_that_cannot_be_found` (fails today): A UNKNOWN; its locate runs its
    whole budget with no contact and no sensor (a blocked sensor in the rig).
    - Idle: the Unload and `select_tool` are refused, the reason names A and what was fed, and no
      pause is left behind.
    - Printing: the same action pauses with the same text.
    - No other slot of the head moved.
P3. `test_resistance_names_every_sibling_not_proven_clear` (fails today): P1's setup with A's
    withdrawal blocked. The reason names A and B, gives the measured distances and both possible
    causes, and does not tell the person to check only B's spool.
P4. `test_next_step_words_follow_the_context` (fails today): drive the int-13 reseat failure and
    the select.py:2973 met-resistance failure.
    - Idle: the text ends "then try again", with no "Resume".
    - With a print active: "press Resume to try again".
P5. `tests/contracts/test_next_step_wording.py::test_no_hard_coded_resume_in_reasons` (fails today):
    the source sweep of §3.0.4.
P6. `tests/klipper/...::test_unload_failure_says_try_again_once` (fails today): a reason that ends
    "then try again" gives an error with "try again" exactly once (case-insensitive). The same check
    runs for the :4889 and :5070 wrappers.

### 6.2 Part 2

1. **`test_unknown_routes_converge_to_hub_parking`** (fails today).
   - Setup: ZRU geometry, nothing learned; A in the head; B UNKNOWN or CLEAR.
   - `under_read` in {0.92, 1.0, 1.08}.
   - Six swaps.
   - From swap 3: no locate, no contact, no steps, and the plan is `clear`.
   - `hub_mm` and `head_mm` stay None.
   - `watch_order` is clean, and `tube.lowest > -100`.
2. `test_clear_mm_is_the_retract_when_the_incoming_passed_plus_margin` (fails today): with 100 mm
   steps, the saved value is in [needed, needed + 100 + 25].
3. `test_a_clean_first_pass_saves_without_a_contact` (fails today): on a short stretch, 900 mm clears,
   and the saved value is 900 + 25.
4. `test_passing_the_earlier_stall_point_is_proof` (fails today): the proof comes before arrival, and
   A stops stepping.
5. `test_a_later_block_raises_clear_mm_by_the_steps` (fails today): a seeded value 60 mm short gives
   three 25 mm steps, and the value is raised by 75.
6. **`test_no_retract_goes_past_where_the_load_started`** (fails today):
   - both contact modes;
   - a 160 mm hub;
   - a seeded `clear_mm` as long as the whole route;
   - a snag in B's path;
   - the ACE count at 0.92 and 1.08;
   - every retract stays within `max(run_mm, start_back_mm)`, and `tube.lowest > -100`.
7. `test_bound_reached_stops_with_the_evidence` (fails today): a snag in B's path. A ends at its
   bound, B has retreated, and the reason names both slots and A's count. Idle: no pause. In a print:
   pause.
8. `test_converged_parking_is_not_cut_short` (fails today): at 0.92 and 1.08, parking by `clear_mm`
   reaches the full value, because the bound includes `start_back_mm`.
8b. `test_reverse_reading_changes_between_swaps` (fails today): `under_read` is 0.92 for the
    learning swap and 1.02 after. Parking and the upward correction still fit, because `reach_mm`
    gives the room, and `tube.lowest > -100`.
8c. `test_load_started_in_the_shared_tube_uses_route_reach` (fails today): the §3.0.2 case and a
    T(A) with nothing learned. The bound comes from `reach_mm`, not the short run.
8d. `test_steps_past_the_plan_stop_at_092_of_bound` (fails today): a snag. The steps end at
    `0.92 x B`, and nothing leaves the unit at 0.92.
8e. `test_no_bound_keeps_todays_alternation` (fails today as a guard against a retract_mm cap): with
    no run, start_back or reach, the steps continue past 900 up to the adaptive caps.
9. `test_unload_parks_by_clear_mm_silently` (fails today):
   - the record is CLEAR with `back_mm`;
   - there is no new user text;
   - `slot_position` is unchanged;
   - `to_unit=True` still ejects until the slot reads empty.
10. `test_occupant_recorded_clear_on_passage` (fails today).
11. `test_clear_mm_never_becomes_hub_or_head_mm` (guard); `test_pair_plan_wins_and_is_bounded`
    (fails today).
12. `test_fallback_floor_uses_neighbours_clear_mm` (fails today; three slots).
13. `test_restart_keeps_run_start_back_and_fed` (fails today); binding and persistence:
    `test_rb25c_fields_persist_and_validate`, and a level-11 document loads.

### 6.3 Rev 8-10 (int-15, int-13 and review cases)

`Tube` gains: per-slot reverse decoder and motor factors (reverse only), which of the two is physical,
a fixed obstruction in one slot's own path at a given mm from its start, chained merges per slot, an
`in_transit_out` head record, and a per-slot real tip position. **Every pair test asserts the rig
invariant**: before every occupant command, B's real tip is behind `merge_B - hub_margin_mm`; B's real
tip is never behind its pair start; the occupant's real tip never goes behind its rest; and no slot reads
empty unless the test makes it.

The int-15 rig: Head 2, B = A4 (`hub_mm` 161, merge at 211 from rest, reverse decoder 1.2x motor,
decoder physical), A = A1 UNKNOWN with no `clear_mm`/`reach_mm`, located to the sensor; A1 is the
obstruction at A4's merge and clears it at W = 1500. The int-13 rig: §1.2's numbers.

R8-1. **`test_int15_incoming_never_behind_its_start_and_ratio_does_not_stop`** (fails today): A4's
      reverse commands keep `P_lo >= 0` (within 5 mm on the first command); the rig's real A4 never goes
      behind its pair start; A4's slot never reads empty; the 1.2 ratio appears in the log/evidence;
      the pair does **not** stop on it; A4 passes at W = 1500; A1's `clear_mm` saved in [1500, 1625].
R8-2. `test_int15_honest_counts_steps_unjudged_below_E_and_passes` (fails today): decoder 1.0, E = 1500.
      A1's steps end at exactly 1500 (clipped); no stop; A4 passes.
R8-3. `test_retreat_targets_pair_start_and_clears_contact_by_min_count` (fails today): ratios 1.0, 1.08,
      1.2, 0.85, each with either count physical. Each retreat ends at `P_lo` in [0, 5]; `C_k_hi - P_hi >=
      80` before every occupant command, or the pair has stopped; no command uses approach + spring.
R8-3b. `test_reverse_command_sizing` (fails today): first reverse of a slot is at most 50 mm and sets
      `r_max`; the main chunk is `remainder / (1.1 x r_max)` and top-ups `remainder / r_max`; nothing
      under 5 mm is sent; a ratio rising 1.19 -> 1.23 -> 1.25 across commands overshoots by at most
      5 mm and does not stop the pair; with an unseen ratio of 1.3 the first command overshoots by under
      5 mm. A plan withdrawal (a converged park to `clear_mm`) is one command by the decoder, unchanged.
R8-3c. `test_occupant_without_bound_takes_no_steps_past_plan` (fails today): Head 4 slot after a
      fingerprint change (no run, `head_mm`, `route_mm` or interim U), B blocked after the plan
      withdrawal: no occupant step; the pair stops with the evidence, occupant-first. Replaces test 8e.
R8-3d. `test_converged_park_uses_decoder_count` (guard): Head 4 with learned `clear_mm`; parking
      commands and records are identical to the rev 7 build.
R8-4. `test_over_read_max_count_creep_is_stopped` (fails today): ratio 1.2 with the **motor** physical
      (the decoder over-reads), A1 needing 1500. The pair stops on the creep or the 80 mm clearance check
      (§3.4.1's motor-true walk: about five rounds); the invariant holds before every occupant command;
      the evidence reports the disagreement.
R8-5. `test_slot_empty_stops_the_pair` (fails today): the rig flips B's slot empty between a retreat and
      the next probe; and, separately, the occupant's slot. No further command to either slot; refusal
      idle, pause in a print.
R8-5b. `test_resume_after_slot_empty_stop` (fails today): after R8-5 in a print, RESUME with B's slot still
      empty stays paused naming B's empty slot and moves nothing; after the slot reads present (REST),
      RESUME re-localizes B and the pair restarts from the new start; the occupant is not stepped before
      B's new contact.
R8-6. `test_contact_that_moves_with_the_occupant_is_progress` (guard for §3.1): tip-contact mode, contact
      advancing about 100 mm per occupant step past E; no stop; B passes.
R8-7. **No-progress cases** (fail today):
      - R8-7a `test_fixed_contact_below_E_keeps_stepping` (int-13 replay): contacts fixed at the merge
        while the occupant goes 900 -> 1500; E = 1500, and again with E unknown and U = 1700; no stop;
        B passes on cycle 7; `clear_mm` learned.
      - R8-7b `test_fixed_contact_past_E_stops_after_the_window`: Head 4 (E = 1175 derived), B1 occupant
        (U = 1650 - 100 = 1550), A3 incoming with a snag in its path. B1's steps are clipped at 1175, the
        reference is set there, and the stop comes at W = 1375 exactly; B1 never past 1375; A3 at its
        start; idle refusal, in a print a pause with the same evidence.
      - R8-7c `test_chained_hub_does_not_stop_early`: Head 4 geometry: A3's merge is 1303 - 501 = 802 mm
        from the sensor, B1's is 1650 - 525 = 1125 mm (an upstream hub; B1's path then passes A3's
        merge). B1 occupant with `clear_mm` 852, learned against A3 (A3 needs only the 802 mm merge
        clear); a third incoming slot C joins at B1's upstream hub, 1125 mm from the sensor, so B1 must
        clear about 1175. E = max(852, 1175) = 1175; C's contact is fixed while B1 goes 852 -> 1175
        unjudged; no stop; C passes; B1's `clear_mm` is raised by the steps (§3.2). Control: with E taken
        from B1's own `clear_mm` alone (852), the window would end at 1052 and stop before C could pass.
      - R8-7d `test_head2_snag_window_and_bound`: Head 2 interim (E = 1500, U = 1700), A1 rig route 1800,
        snag in A4's path. A1's steps are clipped at 1500, the reference is set there, and the stop comes
        at **W = 1700 exactly** (window and U agree); A1's slot never reads empty. Variant with H0 values
        (A1 `route_mm` 1550, so U = 1450 < E): the bound stops it at 1450 with the bound text
        (occupant-first); never reaches `adaptive_clearance_mm`.
      - R8-7e `test_occupant_bound_cuts_the_window`: A3 with `head_mm` 1303 (U = 1203) and E = 1175: the
        stop is the bound at 1203, not the window; A3's real tip stays within the feeder grip (by `W_max`).
R8-8. **`test_in_transit_out_is_localized_while_X_is_at_the_sensor`** (fails today): Y = `in_transit_out`,
      no `fed_mm`, X found at the sensor.
      - Y's locate chunks run while X is at the sensor; X does not move before Y's back-off completes
        (watch order); Y's contact is at or behind its merge.
      - Y with `hub_mm` known (A4, 161): back-off 150 by the max count, at least 80 by the min count, with
        ratio 1.2 (decoder 150 / motor 125); Y never behind rest.
      - **Y with its tip at the merge** (R8-8b): `hub_mm` known: Y backs off 150 from the merge and the
        pair runs. `hub_mm` unknown: the clip leaves under 80 by the min count; X is not withdrawn; the
        Unload stops with the evidence (idle refusal; in a print pause, and RESUME re-localizes Y).
      - Y's slot reads empty mid-locate: stop, X not moved.
      - **Sensor outcome** (R8-8c): X's locate ended in a contact (X CLEAR, not at the sensor); Y
        localizes to the sensor; Y is unloaded as the slot in the head with no pair; X's record is CLEAR
        with passage evidence.
R8-8d. `test_in_transit_Y_with_undercounted_fed_mm_stops_before_occupant_moves` (fails today): Y's real
      forward 300 mm, `fed_mm` 40; Y's tip at its merge. Y backs off 40; first contact within a few mm;
      the retreat to `P_lo = 0` gives under 80 by the min count; the pair stops; the occupant never moves;
      Y never behind its load start.
R8-9. `test_evidence_order_follows_E` (fails today): past E (R8-7b) the causes start with
      "something in A3's path at about N mm from where it started", then B1's withdrawal past where it
      should have cleared; below E (int-15 rig, A4's slot flipped empty after round 5) the causes start
      with "A1's filament still in the shared tube". Both quote contact points, not a cumulative "fed"
      figure; the ratio is stated as data; labels only (no `ace0`, `h1`).
R8-10. `test_resume_after_no_progress_does_not_step_the_occupant_again` (fails today): after R8-7b's pause,
      RESUME re-localizes B and does not step the occupant before a new contact that moved.
R8-11. `test_E_and_U_prefer_measured_over_target` (guard): Head 4 derives E = 1175 in core with no target
      call; Head 2 with nothing measured gets E 1500 and U 1700 (interim) from the target; with H0 route
      lengths shipped, U = `route_mm - 100`; after one Head 2 slot learns `clear_mm`, the target E is no
      longer consulted; a fingerprint change brings a default back only while nothing else is measured;
      a target without the hooks gives E unknown and U from the occupant's own records only.
R8-12. `test_interim_values_are_marked` (contract): the ZR-Ultra target's Head 2 E and U carry an
      `interim` marker, and the deploy checklist test (§8) fails while any interim value is shipped
      without H0 route lengths for A1, A2 and A4.

### 6.4 Rev 11 (int-17); written first, in `tests/coordinator/test_rb25c_rev11.py`

"Fails today" means it fails on 13b4b3a. The Head 2 rig:
- **Real routes** (rest -> sensor) A1 1625, A2 1665, A4 1640. **Shipped** `route_mm` A1 1600, A2 1650,
  A4 1625, and interim E 1500.
- **Rev 11b (S4).** The rig is the two-slot tube: A1 and A2 (A4's part, T1, only seeds A1's start and the
  head's E). A2's localization leaves it about 145 mm ahead of rest, so its run is about 1520; rev 10's `U`
  for A2 is then 1520 + 10 - 105 = 1425, short of the merge 1440 from the sensor, which is why V1 fails on
  13b4b3a. The build records the exact numbers the rig produces in §14.
- **One shared merge** about 1440 mm from the sensor; each slot's merge is `route - 1440` from its rest.
- **Load geometry:** `capture_mm` 10 and a load length of 95 to the nozzle, so tip shaping plus the
  reverse to the inlet clear give `before` about 105.
- **Counts** honest, except where a test sets ratios.
- **Rig invariants** (on top of §6.3's):
  - no slot's real tip is ever more than `FEEDER_GRIP_MARGIN_MM` behind its rest;
  - B's real tip is never more than `F` behind its pair start;
  - no slot reads empty unless the test makes it.

V1. **`test_int17_head2_walk_replay`** (fails today: T1b stops on `clearance`).
    - Start: A1 and A2 UNKNOWN, their tips 40 and 110 mm ahead of rest (left there by unit moves).
      A4 is in Head 2 with no run on record.
    - Run T1 (A4 -> A1), T2 (A1 -> A2), then T1 again (A2 -> A1), all idle.
    - **All three load.** In T1b the pair log reads `U 1550 (route)` for A2, and A2's plan withdrawal
      is not capped below 1456.
    - A2's `reach_mm` (about 1555, from its non-REST start) is saved and is **not** `U`'s source.
    - No pair stop, refusal or pause. Every rig invariant holds.
    - Variant V1b, a forced contact (rev 11b S3): the merge is **further** from the sensor than A2's
      plan point (for example 1470 against 1456), so A2 there still blocks A1.
      - A1 meets A2 within 40 mm and retreats behind its parked start by at most `F` = min(80, `U_B` -
        `back_mm`) (larger count).
      - It is at least 80 mm (75 with the resolution) behind the contact by the smaller count before A2
        moves.
      - A2 steps toward E 1477, unjudged. A1 passes; A1's `clear_mm` is unchanged and A2's is learned.
      - A1's record before the retry reflects where it really is.
    - Variant V1c, printing: the same sequence inside a print. No pause.
V2. `test_U_prefers_rest_anchored_sources` (fails today). A table over source combinations:
    - this load's run from REST 1600 -> 1472 ("rest_run");
    - `head_mm` 1600 -> 1500;
    - `route_mm` 1650 -> 1550;
    - rev 11b: run from REST 1425 with `route_mm` 1600 -> 1500 (the max; the to-rest case of B1);
    - rev 11b: `head_mm` 1660 with `route_mm` 1500 -> 1560;
    - a non-REST run 1550 with `route_mm` 1650 -> 1550 ("route", not "load");
    - a non-REST run 1700 with `route_mm` 1650 -> 1550 (a long start-anchored run never raises `U`);
    - a non-REST run 1550 with nothing else -> 1550 ("start");
    - `reach_mm` only -> `reach_mm`;
    - interim only -> interim;
    - none -> None, and no steps past the plan (R8-3c unchanged).
V3. `test_U_and_plan_cap_are_from_the_sensor` (fails today): `capture_mm` 10 and `before` 105. `U` from a
    start-anchored run of 1550 is 1550, not 1455, and the plan withdrawal's cap is the same `U`. The
    `hub` and `rest` plans and their parked records are unchanged, and the `_withdrawal_origin` callers
    are untouched (§9 R7).
V4. `test_U_below_E_steps_to_U_then_stops_with_E_in_the_text` (fails today: no `U < E` log, no E in the
    text).
    - A2 occupant with shipped route 1500, so `U` 1400; E 1477 measured; A1 blocked throughout.
    - A2's steps end at `W_max` = 1400, never past it. The stop is `bound`, occupant-first, and the text
      names Head 2, A1 and A2, "as far as openACE pulls it back" and "needed about 1477 mm". No `ace0`
      or `h1` in the text.
    - Idle: refusal, no pause. Printing: pause.
    - The begin log line says `U is below E`.
    - Variant: A2's merge clears at 1350, so A1 passes at 1350 < `U` < E. No stop, and A2's `clear_mm`
      is learned.
V5. `test_U_is_never_widened_by_E_reach_or_pair` (guard): after V4's stop, retry. `U` is still 1400,
    and the occupant does not step before B's new contact. Raising A2's `reach_mm` to 1700 does not
    change `U`. A load of A2 from REST that measures `head_mm` 1660 does change it, to 1560 (rev 11b S2: the
    max of 1560 and the route's 1400).
V6. `test_incoming_floor_is_fixed_for_the_pair` (fails today). B is a parked CLEAR 30 mm behind its
    merge, with `U_B - back_mm` of at least 80. Ratios 1.0, 1.08 and 1.2, each with either count physical.
    - Every retreat ends at `P_lo >= -F - 5`.
    - Over five rounds `P_lo` never drops below `-F - 5`.
    - Rev 11b (S1): with `U_B - back_mm` = 30, `F` = 30; with no rest-anchored `U_B`, `F` = 0 and the pair
      stops on `clearance` as in rev 10. The creep stop still fires in R8-4's motor-true
      walk.
    - At ratio 1.0, B goes behind its start only in rounds whose contact came within 80 mm of it.
V7. `test_localized_and_in_transit_floors` (guard; R8-8b and R8-8d unchanged).
    - A Y localized at its merge (`hub_mm` unknown) gets `F` = 0 and still stops before X moves.
    - The undercounted Y (`fed_mm` 40) gets `F` = 0 and still stops before the occupant moves.
    - A Y with `fed_mm` 300 backs off 105 and gets `F` = 80. It never goes behind its load start by the
      larger count.
V8. `test_rest_start_gets_no_floor` (guard; rev 11b S1). B at a clean REST with a merge 30 mm from rest
    (a synthetic short hub): `F` = 0, B never behind rest by more than the resolution, and the pair stops
    on `clearance` as in rev 10.
V9. `test_clearance_stop_quotes_the_contact` (fails today): V1's T1b with `F` forced to 0 (a localized
    start). The text says "met resistance once at about 31 mm from where it started", not "did not get
    past".
V10. `tests/klipper/...::test_shipped_route_bounds_cover_shipped_E` (contract; fails if a target ships
     `route_mm - 100 <` its E): Head 2 passes, and a synthetic table with A1 1550 fails.
     `tools/deploy_check_rb25c.py` exits 1 on it.
V11. `test_a_load_that_used_the_floor_learns_no_head_mm` (rev 11b S5): B's pair goes below its start (`F`
     used) and B loads. No `head_mm` is written for B, and B's head record bounds it as start-anchored
     (`_occupant_bound` source is not `rest_run`). A forced REST variant (the floor patched on) shows the
     guard, not the start kind, is what stops it.

## 7. Changes to existing tests (and why they are correct)

**Rev 11.**
- R8-11 `test_E_and_U_prefer_measured_over_target`: `U`'s order is rest-anchored first. The case "with H0
  route lengths shipped, `U = route_mm - 100`" now holds even when the occupant has a non-REST run.
- The R8-3 / R8-4 rig invariant "B never behind its pair start" becomes "never more than `F` behind it".
  The `P_lo in [0, 5]` assertion holds in every round whose contact is at least 80 mm (by the smaller
  count) from the start, which covers all of R8-3's rounds.
- R8-8b and R8-8d: unchanged (`F` = 0 for a localized start and for a Y with nothing left of its
  `fed_mm`).
- Tests that assert a `load`-sourced `U` or `rb25c_cap` value of `bound + capture - before` change to the
  sensor basis. Each is checked individually; none is loosened.
- `test_occupant_bound_cuts_the_window` (R8-7e): unchanged (`head_mm` 1303 -> 1203 is rest-anchored).

**Rev 5-10 (unchanged):**

- `test_swap_unknown_unknown_keeps_adaptive_rollback` (:353): **assertions unchanged.** It has no
  distance store (`read`/`save` None), so nothing can be learned. The plan stays `fallback` at 900 mm
  and A's record stays UNKNOWN. That is still right: without a store, `clear_mm` cannot be saved. A's
  run from rest (1650) is above 900, so the bound does not bind.
- `test_a_slot_with_nothing_known_rolls_back_by_its_heads_other_routes` (:1649): **value unchanged
  (1300).** The floor from A's pair is 1250 + 50. B's bound comes from B's run from rest in the same
  test (about 1600), so it does not bind. Add an assertion that the floor would be the same from A's
  `clear_mm` instead of the pair.
- `test_fallback_contact_retreat_does_not_inflate_incoming_head_mm` (:772): the existing assertion
  stands (`head_mm[B]` is still not inflated). Add: `clear_mm[A]` is learned, and it is at least what let B pass.
  This is the X1 and X4-style check that the new learning does not leak into `head_mm`.
- `test_slot_distances_persist_and_validate` (:569) and the persistence fixtures that list entry keys:
  the entry gains `clear_mm: None`, and FEATURE_LEVEL becomes 12. Tests that read `FEATURE_LEVEL`
  follow automatically.
- `test_unload_unknown_head_mm_uses_retract_mm_never_zero` (:260): unchanged. With an empty head
  there is no occupant and no passage, so the record stays UNKNOWN with `back_mm`.
- Tests that set `clear=True` by hand (test_slot_distances :1099, test_hub_stall_check :407) are
  unchanged. `back_mm` on CLEAR is optional.
- Any Klipper test that asserts the text of a failed Unload ending in "Try again. Try again." changes
  to the single form.
- Tests that assert "then RESUME" or "press Resume" in a reason: 23 lines. They are in
  test_feed_path_pause, test_recovery_track2, test_resume_heat_settle, test_job_scoped_tool_intent,
  test_unit_is_its_uid, test_start_hold_state, test_user_text, test_slot_distances, and the two
  contracts fixtures.
  - Fixtures that run with a print active keep "press Resume to try again"; only the hard-coded
    "then RESUME" form changes to that wording.
  - Fixtures that run idle change to "try again". That is the correct text: there is no Resume
    outside a print (§3.0.4).
  - Each is checked individually during the build, and none may be loosened to a substring that
    would pass either way.
- Tests where an Unload's clear-path locate reaches the sensor with another slot in transit now expect
  §3.0.2. The stranded slot backs off by its count first, and the found slot is then withdrawn, not
  returned by what it was fed. This is correct because the old expectation left that slot in the
  shared tube.
- Tests where a retract would exceed the load's own run (none known in the current suite) now stop
  at the bound with the evidence message.

## 8. Hardware check on Head 2 (after review and the regression walk)

The printer is idle and nothing is printing; purges stay at the wiper. Record the A1, A2 and A4
records and `slot_distances` before and after each step.

- **H0. Measure Head 2's A1, A2 and A4 route lengths (before deploy; rev 10).** For each slot from a
  clean REST (reinsert: slot flag empty -> present), with the other slots of Head 2 parked behind the
  hub, load to the head sensor and note the forward count, then unload. Take two readings per slot; ship
  the **smaller, rounded down** to 25 mm (rev 10b: it feeds `U = route_mm - 100`, so the larger reading is
  the unsafe direction), as `route_mm(Head 2, slot)` in the ZR-Ultra target. These replace the
  interim U = 1700. **Deploy checklist: the build is not deployed while Head 2's E or U is still the
  interim value without H0 route lengths** (contract test R8-12).
- **H1. Baseline.** Note every record.
- **H2. Swap 1, A1 to A2.** Check:
  - the per-contact log lines;
  - the alternation, once;
  - the line `A1: clears the hub after N mm (saved N+25)`;
  - no `head_mm` or `hub_mm` lines.
- **H3. Swap 2.** Check:
  - no locate of A1;
  - A2's line;
  - A1 parks by `clear_mm` later.
- **H4. Swaps 3-6.** No locate, no steps. Note each swap's time against H2. Then T(A4): its first
  retract is the floor from its neighbours' `clear_mm`, within its bound.
- **H5. Stranded Unload** (stop a swap during the incoming feed, then Unload). Check:
  - the stranded slot backs off `min(fed_mm, 105)` first, then the found slot retracts, then the pair
    runs;
  - "try again" appears once, and no "Resume" while idle.

  Compare with int-13 log 2154-2218.
- **H8. (rev 11) Replay int-17.** Start as before the int-17 walk: A1 and A2 moved out of rest with
  `OPENACE_UNIT_FEED` (records UNKNOWN), A4 in Head 2. Run T1, T2, T1 idle, as the lead did. Check:
  - all three load, with no refusal;
  - the pair lines read `U 1500 (route)` for A1 and `U 1550 (route)` for A2, never a `load` source while
    a route is shipped;
  - no `U is below E` line;
  - any A1 contact in the third swap shows A1 going behind its parked start by at most 80 mm;
  - no slot reads empty at any point.

  Then continue with H3-H4 (swaps converge, no locate, no steps).
- **H6. Safety watch.**
  - The slot flags never go empty during a retract.
  - Nothing new on the slot cards or in the user text.
  - Spot-check a parked tip behind the merge.
  - Note `run_mm` against `clear_mm` for each slot: the margin of parking inside the bound.

- **H7. (rev 9) Head 2's expected clear point.** Ships at 1500 mm (interim, int-13). During the H2-H4
  learning swaps, record each slot's learned `clear_mm` and each no-progress reference. Head 2's default =
  the largest `clear_mm` - 25, rounded up to 25 mm; ship it in the ZR-Ultra target in the next build.
  It matters only for a Head 2 that loses its measured values (a rewire); with any slot measured, core
  uses the measurement (§3.4.4).

## 9. Risks and open points

- **R1. The ±8 % reverse error is accepted** (owner). A parking by count can land up to about 100 mm
  off on long routes. Too short self-corrects; too deep stays within the load's own start.
- **R2. A too-long value is never lowered** (owner: self-correct upward). It costs time only. A spool
  reinsert, a rewire or a unit change resets it (fingerprint).
- **R3. Chained hubs:** `clear_mm` is learned against whichever partner passed. The `fallback` and
  `clear` plans take the larger after any raise. H4's A4 run checks a third slot.
- **R4. No fast leg from a parked start yet.** A later performance item.
- **R5. Settled in rev 8b from owner rules** ("measured retracts until the hub clears"; "stop after 2
  in a row with no progress"; dev-time defaults shipped): no-progress is counted only past E (rev 9: over a 200 mm window past `E = max(own clear_mm, head value)`)
  (§3.4.3, §3.4.4). The rev 8 text of this item is kept below for the record.
  Rev 8 text: **No-progress stop against first-time learning at the merge.** §1.2 found that on int-13
  the contacts sat **at the merge** and did not move while the occupant rolled back 100 mm per cycle;
  B passed only on cycle 7, about 600 mm past the 900 fallback. Under §3.4.3 as written, that swap
  would stop after 2 occupant steps (1100 mm) with the "something in B's path" text, and Part 2's
  first learning swap on Head 2 would not converge without presses. A fixed contact is the signature of
  both a merge contact (occupant not yet clear) and a snag in B's path (int-15). The spec's default
  is the rule as given (stop after 2), because it is safe and matches "stop after 2 tries in a row with
  no progress". Options for the owner:
  (a) keep it: first-time learning pauses, and each next press resumes stepping (R8-10 changes to allow
      2 more occupant steps per press);
  (b) count no-progress only once the occupant is past an expected clear point E (its own or a
      sibling's `clear_mm`, its `reach_mm`, or a shipped per-printer default of the hub-to-head stretch,
      about 1300-1500 mm on ZR-Ultra), and stop after 2 beyond E. int-15 (A1 1296 mm with a 1.2x
      reverse anomaly on B) would then stop at about 1500 mm.
  The int-15 decoder anomaly (§3.4.2) is the other discriminator; it is evidence only by rule, so it
  does not change the stop.

- **R6. (rev 11; decided by the lead in 11b) B may go up to `F` behind its pair start** (§3.4.1). This
  relaxes rev 10 X1's "never behind its start" to the 80 mm already accepted for a localization start
  (§12, N2; the localization back-off itself is §3.0.2 S-b), only for a parked start with a counted
  `back_mm`, capped so B never passes its own rest-anchored `U_B` (S1), only as far as the clearance check
  needs, and fixed per pair. Without it every contact after a converged park stops the pair, and the next
  press localizes B, which makes the same 80 mm back-off anyway.
- **R7. (rev 11, not changed here) The `capture - before` model elsewhere.** `_withdrawal_origin`
  (slot_distances.py:312-322) uses the same tip model. It feeds the to-rest Unload (unload.py:797-806),
  the `hub` plan's parked record (slot_distances.py:487-491) and the RB-27 anchor
  (select.py:2412-2424). If `before - capture` is about the load length (about 100 mm on Head 2):
  - a to-rest Unload ends about that far short of rest (safe: inside the unit), while its record says
    REST (this is why B1 takes the max of the rest-anchored sources);
  - **a `hub`-plan record places the tip about that far nearer rest than it is: the unsafe direction**
    (rev 11b S6). `_record_withdrawal` (slot_distances.py:487-491) writes that record, and `_behind_hub`
    reads it, so the hub-jam guard can call a slot clear of the hub when it is not.

  Neither caused int-17. Deferred by the lead to tracker **RB-33**: measured in the next hardware walk,
  before H3-H4, with B1 already fixed.

## 10. Review history

Rev 11b (2026-12-08) takes the lead's review: `U` is the max of the rest-anchored sources; `F` is capped by
B's own `U`; REST gets no floor; a floor-using load learns nothing; R7's unsafe direction is stated (RB-33).

Rev 11 (2026-12-08) answers int-17 (§1.5).
- `U` is rest-anchored first and on the sensor basis, and caps the plan withdrawal too.
- `U < E` is logged, runs to `U`, and stops with E in the text; a target contract guards the shipped
  constants.
- B gets a fixed 80 mm floor behind a counted pair start.
- The clearance stop quotes the contact.

Rev 2 to rev 4 answered three review rounds (ab93088, 9239177 in git). Rev 5 replaces Part 2's
contact-based learning with the owner's measured-retract rule. Each rev-4 finding falls away with the
machinery it was about:
- the reach limit cutting parking short is answered by `start_back_mm` (§3.4);
- the evidence steps against a snag are answered by the single bound plus the stop message.

Rev 10b (2026-12-07) folds in the rev 10 delta review's should-fixes: H0 ships the smaller reading;
sizing with a 90 % main chunk and top-ups, only for B and past-plan steps; no `U` means no steps past the
plan; decoder basis for learning and parking, max count for bounds only; "within the feeder grip"; R8-7c
geometry.

Rev 10 (2026-12-07) takes the second independent review (of rev 9): B's clearance is 80 mm by the min
count with the retreat to the start by the max count, and disagreement is evidence only (X1); the
occupant always has a bound, steps are clipped at E, and Head 2's route lengths are measured in H0 before
deploy, with interim E 1500 / U 1700 until then (X2); reverse command sizing (S-a); Y's 150 mm back-off
from a known merge (S-b); the S4 row (S-d); int-15 numbers tied to the sizing (S-e); test geometry
labelled (N-a).

Rev 9 (2026-12-07) takes the independent review of rev 8b: Y is localized while X holds the shared
tube (B1); B's retreat is two-sided with a creep stop (B2); E is the max of own and head values over a
200 mm window (S1); Head 2 ships an interim E (S2); core derives E from measured siblings before any
target constant (S3); the review's test list (S5); the `_blocked_at_hub` wording (N1); RESUME re-localizes
B (N2).

Rev 8 (2026-12-07) answers the int-15 hardware failure (§1.4) and the root-cause review of it:
the incoming slot's bound, the slot-empty stop, the no-progress stop, the `in_transit_out`
localization and the evidence order. Rev 8b (lead review, same day) shows the int-15 contacts were at
A4's merge (learned `hub_mm` 161 = stall - 50), so the no-progress count starts only past a per-head
expected clear point shipped in the target, and the message order follows it.

## 11. Build notes (rev 7)

Where the build differs from the text above, and why:

- **`fed_mm` is written when an interrupted load aborts** (`abort` -> `_record_stranded_fed`), not
  before and after every forward command. It is a lower bound: forward travel less reverse travel at
  `/ f`.
  - A crash mid-load leaves no count, so the stranded slot does not back off. That is the safe
    reading of "absent".
  - Re-marks keep it, including the Unload's outgoing mark (int-13's record read `in_transit_out`).
- **The guard (§3.0.1) stops the head for an UNKNOWN sibling only.** A measured position past the
  hub is taken back by `_pull_home` before the guard runs. Refusing on it too broke the existing
  interrupted-staging recovery tests, which already prove the hub-jam order.
- **Next-step words.**
  - New and changed swap texts use `job_retry_words` ("press Resume" while a print job runs or is
    paused, else "try again"), matching the `_in_print()` rule the existing link-loss texts use.
  - `retry_words` ("press Resume to try again" while printing) stays for a person's own commands.
  - Assist alerts that carry their own Resume action are allow-listed in the sweep test.
- **No separate margin retract after learning.** `clear_mm` = W + 25 is used from the next parking
  on. The slot stays where W left it, which is already proven clear.
- **`reach_mm` is raised only by runs that started behind a merge**, never from rest. A run from rest
  bounds its own load, at 0.92 for steps.
- **The tests use the measured reverse range** 0.92 to 1.02 (reported / real). At an over-read of
  1.08, which has not been seen, the bound in ACE counts falls about 8 % short of a start only 80 mm
  behind the merge, and the first learning swap stops with the evidence message. That is safe, but it
  does not converge.

### 11.1 Code review fixes (2026-12-07)

1. **A `clear`-plan parking on an Unload is `unproven`.** It stays a `clear` record with
   `unproven: true` until another slot passes the merge.
   - A load into the head that meets resistance steps each unproven sibling back one
     `hub_backoff_step_mm` before its retry, within its route's `reach_mm` (with no reach, it is only
     named).
   - The load's passage proves the siblings clear, and raises `clear_mm` to where a stepped one now is.
   - A failure names every unproven sibling with its count (§3.0.3).
2. **`start_back_mm` is captured at the selection**, before the slot's parked record is cleared. It was
   always 0. Spec test 8 is written (`test_converged_parking_is_not_cut_short`).
3. **`fed_mm` is written after every forward command** (adaptive probes and fast leg, assist load,
   nudge), and again at abort.
4. **A known `clear_mm` is raised only when steps past the plan ran.**
5. Wording:
   - labels instead of ids in the adaptive and fast-leg texts;
   - the bound text no longer claims "as far back as where its load started";
   - a reason that already lists possible causes is never put behind the generic "broken piece" text.

## 12. Build notes (rev 10b)

Built on wip/rb25conv on top of cb89259. Where the build reads the text a particular way:

- **Code.** The pair's bounds live in `openace/coordinator/pair_bounds.py` (`PairBoundsMixin`): the two reverse
  counts, `r_max` per slot and unit session, the command sizing, E, U, the pair's retreat, the occupant's
  steps and the stop texts. `_adaptive_arrive` runs them whenever an occupant is known, the incoming slot is the
  target and both are measuring slots (the swap and `_reseat_through_pair`). The discovery path is unchanged.
- **Target hooks.** The printer target answers `expected_clear_mm(head)`, `route_mm(head, label)` and
  `interim_occupant_bound_mm(head)`; the ZR-Ultra table is `ROUTE_DEFAULTS` in
  `klipper/extras/openace_printer_zr_ultra.py`, keyed by head id and slot label. Head 2 (`h1`) is marked
  `interim`. `python3 tools/deploy_check_rb25c.py` exits 1 while an interim entry lacks any H0 route length;
  it is not part of the test gate (H0 is a hardware step).
- **The 80 mm clearance check allows the 5 mm command resolution.** A retreat that ends under 5 mm short of
  the start cannot send the rest (no command under 5 mm), so the check is `>= 75` by the smaller count. The
  invariant `B behind merge - hub_margin_mm` still holds with 25 mm to spare.
- **A localization contact backs off by the smaller count.** `_localize` now backs a slot off until it is
  `hub_margin_mm + hub_spring_mm` behind the contact by the smaller reverse count. By the larger count it goes no
  further back than `max(hub_margin_mm + hub_spring_mm, what the localization fed)`: a contact that came within
  80 mm of the start still gets rev 7's full 80 mm hub-jam back-off (limiting it to what was fed left the slot in
  the hub while the occupant moved). Lead decision (2026-12-07): the floor stays for the hub-jam rule. A slot whose
  localization began near rest and fed less than 80 mm ends at most about 80 mm behind rest, inside the feeder's
  100 mm grip (`FEEDER_GRIP_MARGIN_MM`), so it does not leave its unit. With the 80 mm read by the larger count, a slot localized next to its merge
  could not satisfy §3.4.1's clearance at the measured 0.92 reverse reading, and every swap after a locate
  stopped.
- **The stranded slot's `min(fed_mm, 105)` back-off is by the larger count** (sized as §3.4.1), so it never
  goes behind its load start under either truth.
- **`in_transit_out` means "no count".** An Unload re-marks the stranded slot `in_transit_out` and keeps its
  `fed_mm` (§11), so §3.0.2 localizes the stranded slot when `fed_mm` is absent, whatever the record's
  direction, and backs it off by its count when present.
- **A pair stop is not retried by the load's `load_attempts`** (stage `pair`): another attempt would step the
  occupant again on the same evidence. Idle it leaves no pause; in a print it pauses.
- **Whatever stops the pair, B first goes back to its pair start** (a hub short retreat may have left it nearer
  its contact), except on slot-empty, which stops every command.
- **Plan withdrawals record both counts.** `rb25c_w_max` adds `max(decoder, motor)` per clearance command; for
  the slot found in the tube it starts at `W x r_max`.
- **RESUME after a stop.** Nothing new is persisted for the no-progress reference. After a stop B is at its
  start and the occupant's record is where its plan left it, so the next press localizes from the records
  (B's feed comes before any occupant step). With B's slot still empty the selection's own preflight refuses,
  naming the slot, before anything moves; openACE's pause record is then cleared by the resume (the print stays
  paused in Klipper).
- **Test rig.** `tube_rig` now reports the motor length (= the commanded length) with the decoder reading, as
  the ACE does. `tests/coordinator/test_rb25c_rev10.py` holds §6.3 (R8-1 to R8-12). R8-3d, R8-6 and R8-10 pass
  on the rev 7 build as well (guards on this rig).

### 12.1 Code review fixes (2026-12-07)

- **S1.** A sized reverse stops after 2 commands in a row that move under `min(5 mm, a tenth of the command)` by
  the smaller count (a slipping gear turns the motor and moves nothing): pair stop `slip`.
- **S2.** The first reverse of a slot with no ratio seen is `min(remainder, 50) / 1.3` (A4 read 1.25). A remainder
  of 5 mm or more that sizes under 5 mm is closed with one 5 mm command when that overshoots by under 5 mm.
- **S3.** An overfeed inside the pair is withdrawn by the pair's own retreat (both counts, sized, to the pair
  start, with the 80 mm check); it is not a contact (no creep reference).
- **S4.** Every way out of the pair that is not a pair stop (budgets, the deadline, the inlet check) takes B back
  to its pair start first, unless the operation is closed or aborting. B's forward is booked as soon as a probe
  reports it.
- **N1.** The initial rollback books its larger count; the pair start seeds `rb25c_w_max` with
  `max(booked, W)` (or `W x r_max` when nothing was booked).
- **N2.** See §12: the localization back-off keeps rev 7's 80 mm floor.
- **N3.** The live pair handle is cleared when the flow returns.
- **U basis.** U's first source (§3.4's bound from `run_mm` / `start_back_mm` / `reach_mm`) is a decoder count, and
  is compared with `W_max` (the larger count) as §3.4.3 says. That is conservative; it did not cut short the
  converged-parking tests at a 0.92 -> 1.02 reading change once `W_max` is booked per command.

## 13. Rev 11 acceptance criteria

The build is accepted when all of these hold:

1. **Tests first.** V1-V10 (§6.4) are written before the code and fail on 13b4b3a where §6.4 says
   "fails today". V1's failure on 13b4b3a is the `clearance` stop in the third swap.
2. **With the build:**
   - V1-V10, the rev 10 suite (`tests/coordinator/test_rb25c_rev10.py`, with the §7 rev 11 changes) and
     the RB-25C part 1/part 2 suites pass;
   - no test is loosened to a substring that would pass either way;
   - `python3 tools/deploy_check_rb25c.py` exits 0 on the shipped table.
3. **Code properties**, checked in review:
   - `_occupant_bound` returns the max of the known rest-anchored sources, and never a start-anchored
     source while a rest-anchored one is known;
   - `F = min(80, U_B - back_mm)` for a parked CLEAR, 0 for anything else but an `in_transit` Y;
   - a load whose pair went below its start learns no `head_mm` (V11);
   - no `capture - before` term reaches `U` or the plan cap;
   - `F` is computed once per pair, and no command takes `P_lo` below `-F` by the larger count;
   - every pair stop text quotes the contact when there was one, and uses labels only.
4. **Independent review before deploy** (owner rule for lifecycle/stop changes): a non-implementer
   reviews the `U` and `F` changes against §1.5 and §3.4.1-§3.4.5.
5. **Hardware**, after the deploy, idle, purges at the wiper: H8 passes, then H3-H4 converge. Each pair
   line's E and U sources are recorded in the walk notes.
6. **Owner rules hold:**
   - pause, never cancel (every pair stop is a refusal idle and a pause in a print);
   - no new user flows or config;
   - labels only in user text;
   - no slot reads empty during H8.


## 14. Build notes (rev 11b)

Built on wip/rb25conv: tests first (e5cb9f8), then the code (ae21055). Where the build reads the text a
particular way:

- **Code.** `PairBoundsMixin._rest_anchored_bound` / `_slot_bound` / `_occupant_bound` give `U`.
  `_plan_withdrawal` freezes the departing slot's own load bound as `recipe["rb25c_own"]`, because the head
  record names the incoming slot once the load begins. `_rb25c_cap` is now `U`, for the plan withdrawal and
  for the non-pair alternation's steps, and is `(None, None)` for a to-rest plan. The `rb25c_bound` key and the
  `capture - before` term are gone. `REST_BOUND_STEP_SHARE` moved to `pair_bounds`.
- **F.** `_pair_floor(b)` reads B's start from `_rb25c_start`: a `clear` start with `back_mm` and a
  rest-anchored `U_B` gives `min(80, U_B - back_mm x r)`; anything else gives 0.
  - **Code review S2 (lead decision).** `back_mm` is a decoder count, so it is put on the larger count by B's
    highest reverse ratio `r` (`_r_max`), not by assuming the decoder reads at least as much as the motor.
  - **F is set when first needed:** in the first round where B, back at its pair start, is still short of the
    clearance. By then B's own retreat in this pair has measured its ratio, because `_note_reverse` runs after
    every command, so `r` is the max of this session's ratio and this pair's. F then stays fixed for the rest
    of the pair, which is all the no-compounding rule needs.
  - There is no 1.3 fallback, which would make F 0 on the first swap after every restart: int-17 again. With no
    ratio at all (a contact within the 5 mm resolution of the start, so no retreat command was sent), F is 0.
  - The pair status publishes `f` when it is set. The begin log line no longer carries it. The extra retreat is aimed 5 mm
  past 80 mm by the smaller count, because no command under 5 mm is sent. It lands at 80-85 unless `F` limits it.
  The 75 mm check is unchanged.
- **Deviation: an `in_transit` Y gets `F = 0`** in this build. The spec allows what is left of its `fed_mm`
  after its back-off, at most 80. The build is more conservative, and R8-8d is unchanged either way. The
  remaining-`fed_mm` floor is left for when a hardware case needs it.
- **S5** is `_pair_no_learning`, called whenever a retreat ends more than 5 mm below the pair start. It clears
  B's head-learning state and turns a REST `_rb25c_start` into a start-anchored one. REST gets `F = 0`, so on
  the real flow this only matters within the resolution. V11 drives it directly as well as through a CLEAR
  start.
- **Where B ends.** `_pair_record_b` writes B's parked CLEAR `back_mm` as the selection's `back_mm` plus the
  decoder travel below the start. It runs in `_pair_end` and, since code review N2, on every failing exit of
  the `_adaptive_arrive` wrapper (budget, deadline, inlet). It is tested through a bound stop and through an
  attempt-budget exit; the failure path does not overwrite it.
- **Code review S1.** When E's source is the occupant's own `clear_mm`, the U < E note reads "A2 itself
  needed about N mm last time", not "the other slots".
- **Contact range.** A contact behind the pair start (B below it after F) is quoted from 0, never as
  "-5-60 mm".
- **Left as is (code review, lead decision), noted here:**
  - **N1.** `_reseat_through_pair` (slot_distances.py:1314-1316) presets `rb25c_cap = rb25c_step_cap =
    reach`, a start-anchored cap. The pair ignores it, but the non-pair branch would see it.
    `_found_withdrawal_mm` clips the §3.0.2 plan by `reach`, not by `U`. That is safe, but it could recreate a
    short plan withdrawal.
  - **N3.** The floor retreat triggers below 75 mm (pair_bounds.py, the `clearance - REVERSE_RESOLUTION_MM`
    test), not below 80 as §3.4.1 says "less than R". This matches the 75 mm check that follows it.
- **Rig numbers for V1 (S4).** In the two-slot tube (capture 23, tip shaping 115, `NOZZLE_MM` 90 for the push
  to the nozzle):
  - A2's localization leaves it 170 mm ahead of rest, so its run, saved as `reach_mm`, is 1495.
  - 13b4b3a's `U` = 1495 + 23 - 115 = 1403, short of the 1438 A2 needs (merge 1440 from the sensor). The
    third swap then stops on the bound, as the test shows on that commit.
  - Rev 11b: `U` 1550 (route). A2 is withdrawn by its plan (A1's `clear_mm` 1525) and A1 loads with no contact.
  - V1b reproduces int-17's own `clearance` stop on 13b4b3a. With rev 11b, A1 (back 1460, `U_B` 1500, `F` 40)
    backs off 34 mm behind its start, A2 steps on past E, and A1 passes.
- **The shared `Tube` does not model the load's push to the nozzle.** Its tip after a load sits only
  `capture` past the sensor, so tip shaping leaves it about 92 mm behind the sensor. Under that model rev 10's
  conversion was right and rev 11b's sensor basis reads about 92 mm generous. On the printer the inlet clear
  comes after the extruder has brought the tip back from the nozzle (int-17: the edge at -110 mm of extruder
  travel), so W starts at the sensor. The rev 11 tests model the push (`NOZZLE_MM`). The older tests keep the
  shared rig, and their own invariants still hold under it. Making the push global in `Tube` would move every
  RB-25 fixture's geometry, and is left for the RB-33 measurement.
- **V6/V1b invariant.** A B parked at its learned clear point lies inside `merge - hub_margin_mm` while the
  occupant's plan withdrawal runs. That is the premise of the floor, and it was true of rev 10 too. These tests
  therefore check §6.3's invariant at the pair's own steps (`assert_b_clear_at_steps`).
- **V8** is the `_pair_floor` unit table (REST gives 0). A REST B against an unmeasured hub stages instead of
  pairing, so an integration case would not reach the pair.
- **(1.2, motor) floor case (code review N4).** It stops on `clearance`. The decoder over-reads, B's real
  start creeps toward the contact, and the 80 mm check fails before the creep stop's 25 mm. The int-17 replay
  asserts the 100 mm grip: nothing ever behind rest, and A2 in the third swap at least real route - `U` ahead
  of rest.
- **Existing tests changed.**
  - `test_steps_past_the_plan_stop_at_092_of_a_bound_from_rest`: the cap is `U` = 0.92 x run (`rest_run`).
  - `test_a_clean_first_pass_saves_without_a_contact`: the saved value is `ceil(W) + 25`, as the code has
    always computed; W is no longer a whole number under the new cap.
  - `test_interim_values_are_marked`: its "measured" table now satisfies the §3.4.5 contract.
  - The rev 10 rig takes `tube.allow_behind` (default 0).
