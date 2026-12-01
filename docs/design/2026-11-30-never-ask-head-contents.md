# openACE never asks the person what is in a head (RB-28)

Status: design, revision 9 (owner answered Q1-Q10, 2026-11-30), for one review round. Docs only.
Revision 9 replaces revisions 2-8's probe machinery (W/H/C, withdrawal budget, `low_real`) with the
owner's procedures; §1 and the root-cause fixes are kept. Base: `rebuild` at ad5870a (line numbers).

Owner decision (2026-11-30): "We should never be asking the user what happened. We're managing
filaments and if we've lost track of what we've done that's a serious problem."

Owner answers (2026-11-30) that shape this revision:
- **Q1/Q9 identifying an occupant openACE did not load** ("super edge case": only if someone fed
  through an ACE without openACE): on each slot of that head, a slow 20 mm push, then pull back. The slot
  in the head does not move (held at the nozzle or by the extruder); the others do. Not exactly one ->
  an error alert telling the person to address it. Every slot ends where it started (Q8 moot).
- **Q2/Q4 filament a slot does not pull back** (broken strand, runout tail): a pull-back that leaves the
  head sensor reading present gets the runout purge; if the sensor then clears, one more runout purge;
  otherwise an alert: possible broken filament or broken sensor.
- **Q3/Q5** heads without a filament sensor are not supported, now or later: configuring one is
  refused at config time; every sensorless path and the "sensor out of service" exit go.
- **Q6** a new or replaced ACE starts with its filament at rest (nobody feeds through a powered-off
  ACE). No recycle-on-replacement; a head still holding the old unit's filament goes the Q2 way.
- **Q7** the procedures run inside a tool change; no separate question.
- **Q10** localisation already pushes forward first; no "pull it back by hand" pause. Anything left
  unresolvable is a Q1 or Q2 alert.

Alerts say what openACE saw and what to check. They report a physical problem; they never ask what is
in a head. No command names on the screen; 1-based labels ("Head 2", "A1").

Out of scope: the bench tools (`qualify.py`, `measure.py`), removed by AUD-04.

---

## 1. Inventory

### 1a. Sites that ask (or tell a person to declare, forget, or pull by hand)

"Evidence" = what openACE holds at that moment. Abbreviations: **rec** head record (`LoadedRegistry`),
**sens** head sensor, **flag** ACE slot-present flag, **parked** RB-25 parked records, **travel**
measured ACE travel, **hist** operation history (in-transit records).

| # | Site | Trigger | Evidence at that moment | Why it asks today | Kind |
|---|---|---|---|---|---|
| A1 | `select.py:575-583` `_source_conflict` | hand-fed tool selected; head held unknown with no source (interrupted change or FORGET) | rec: unknown, no source; sens; flags; parked | presence is not provenance; the source was dropped | declare (CONFIRM/EMPTY) |
| A2 | `select.py:584-591` | hand-fed tool re-selects its own `continuity_unestablished` record | rec names the hand route; sens | I6/N1: a returning presence may not restore continuity | declare (CONFIRM/FORGET/EMPTY) |
| A3 | `select.py:594-606` | unknown record names a source of the other KIND (ACE vs hand) | rec names old source; sens; flags | old source may still be in the head | declare (CONFIRM/FORGET/EMPTY) |
| A4 | `select.py:609-612` | ACE tool selected, head holds a verified hand load | rec verified hand; sens | openACE has no motor behind hand-fed filament | pull by hand + RECOVER/EMPTY |
| A5 | `select.py:613-615` | hand-fed tool selected, head holds ACE filament | rec verified ACE | kind change "needs a person" (2026-09-24) | run OPENACE_UNLOAD |
| A6 | `select.py:696-709` | in-transit record, sens present, but that slot's flag reads empty | rec in-transit X; sens present; flag X empty | strand no longer gripped; could also be another slot's | pull by hand, or CONFIRM UNIT SLOT |
| A7 | `select.py:1022-1030` `_stranded_path_text`; `STRANDED_WARNED` (`loaded.py:32-35`, `select.py:975-987`) | in-transit strand, sens clear, slot lost/unit gone | rec in-transit X; flag; unit link | nothing can move it | pull back past the hub by hand; the next press is taken as the person's word |
| A8 | `select.py:1150-1154` `preflight_destination` | hand-fed tool, head with no presence sensor, no load this session | rec (maybe PERSISTED) | sensorless: only this session's evidence counts | CONFIRM=1 |
| A9 | `select.py:1287-1291` `_confirm_direct` | hand-fed tool, sens present, head held unknown | rec held unknown; sens present | presence never resolves a deliberate unknown | CONFIRM, or pull out + RECOVER |
| A10 | `select.py:1297-1299` `_confirm_direct` | sensorless hand head, no load this session | rec | as A8 | CONFIRM=1 |
| A11 | `select.py:1402-1404` `_change_filament` | head unknown / unverified, no adaptive sources | rec unknown or PERSISTED; sens | nothing to attribute with | run OPENACE_RECOVER |
| A12 | `select.py:1405-1414` + `adaptive_flow.py:31-44` `_unattributed_head_refusal` (D3) | hub head, sens present or unreadable, no verified source | rec unknown/no source; sens; flags; parked | D3 "pause for now": never retract candidates to find out | pause "attribution": CONFIRM UNIT SLOT / FORGET / pull out |
| A13 | `select.py:2691-2714` `_inlet_continuity_lost` (I6) | load commit: sens clear/unreadable after purge | rec in-transit d; sens; travel | continuity not established | CONFIRM UNIT SLOT / FORGET / pull out |
| A14 | `unload_only.py:49-51` | Unload of a verified hand load | rec verified hand; sens | no motor behind it | pull out + RECOVER |
| A15 | `unload_only.py:52-54` | Unload of a head not verified-ACE | rec unknown / PERSISTED / no source | nothing to unload from | run OPENACE_RECOVER |
| A16 | `recovery.py:478-524` CONFIRM path | `OPENACE_RECOVER HEAD= CONFIRM=1 [UNIT= SLOT=]` | person's word; sens; flag | the declaration mechanism itself (`USER_CONFIRMED`) | declare |
| A17 | `recovery.py:538-546` | verified load, sensor unreadable | rec verified; sens None | N2: never accept on an unreadable sensor; demoted to `continuity_unestablished` | `_head_options` |
| A18 | `recovery.py:547-556` | verified empty, sens present (or unreadable) | rec verified empty; sens | out-of-band filament or a sensor fault; held unknown | `_head_options` |
| A19 | `recovery.py:603-608` | catch-all: anything not settled | rec; sens | no rule settles it | "Confirm with one of: OPENACE_RECOVER ... CONFIRM=1" |
| A20 | `recovery.py:637-648` `_head_options` | shared wording for A17-A18 | — | — | CONFIRM / clear sensor / EMPTY / FORGET |
| A21 | `assist.py:533-546` `forget_head` | `FORGET=1` | — | the "leave it unknown" option | declare |
| A22 | `assist.py:548-573` `confirm_empty` | `EMPTY=1` | sens (refuses if present) | sensorless hand head after a hand pull | declare |
| A23 | `klipper/extras/openace.py:5288-5366` `cmd_RECOVER` | parses CONFIRM/UNIT/SLOT, FORGET, EMPTY | — | — | the command |
| A24 | `openace.py:1527-1533` | head becomes hand-loaded | rec | ACE tools blocked | "pull out and RECOVER ... EMPTY=1" |
| A25 | `openace.py:1455-1459` `OPENACE_UNIT_ACCEPT` | replacement ACE adopted | rec (wiped, R-h) | heads made unknown | "run OPENACE_RECOVER before printing" |
| A26 | `openace.py:3077-3080` purge command | head not verified | rec | — | "run OPENACE_RECOVER HEAD= first" |
| A27 | `openace.py:2560-2580`, `2670-2685` `OPENACE_LOADED_DIRECT` / `UNLOADED_DIRECT` | hand load/unload reported by the screen | sens if any; else the person's report of their own act | sensorless head: only the person can know | "on your word" (`USER_CONFIRMED`) |
| A28 | `ui_status.py:362-374` | an unload left filament at the head | rec; sens present; travel | spool may not turn | "pull it back by hand if needed" |
| A29 | `unload_only.py:271,275` `_retract_to_unit` | eject: slot stops moving at the ACE | travel; flag | bound spool or filament end | "pull it by hand" |
| A30 | `docs/commands.md:48,51,100,133` | contract text | — | documents A16-A25 | — |

Count: **30 sites**, disjoint: 19 attribution questions in the CONFIRM/FORGET/EMPTY or "run
OPENACE_RECOVER" vocabulary (A1-A3, A6, A9, A11-A13, A15-A23, A25, A26; A6 and A12 also say "pull it
out by hand"); 1 "pull it back by hand" because openACE lost the strand (A7); 5 physical-fault
instructions that are not attribution (A4, A14, A24 hand-fed removal; A28 stuck unload; A29 bound
spool at eject); 3 sensorless-head declarations (A8, A10, A27); 1 kind-change instruction (A5); the
contract docs (A30). Unit-link texts (`openace.py:1600-1611`, `_unit_stop_refusal`
`recovery.py:98-119`) say "check its connection, then try again": they ask for a physical
precondition, not head contents; only the residual `OPENACE_RECOVER` command names change (§5).

### 1b. Where the source is dropped (the root causes)

Every A-site above exists because a head can end up `unknown` with **no source** (or with a source
openACE refuses to trust). These calls create that state:

| # | Site | What happened physically | Source known? |
|---|---|---|---|
| R-a | `assist.py:145` buffer fault (non-preserve branch) | assist stopped badly; same slot's filament | yes: the owner's destination |
| R-b | `assist.py:359,378` uncertain / unconfirmed assist stop | the assisting slot fed an unknown amount | yes |
| R-c | `assist.py:464,472` purge-assist settle failure | purge with the loaded slot; motion unsettled | yes |
| R-d | `select.py:466,470` hand prime failed / inlet not confirmed | hand-fed filament primed | yes: the hand route |
| R-e | `select.py:776` buffer reservation failed | nothing moved yet | yes: the record before the selection |
| R-f | `adaptive.py:407` maintenance UNIT_RETRACT / UNIT_FEED with HEAD | that slot moved MM | yes: unit/slot moved, MM commanded + travel |
| R-g | `openace.py:608` Klipper shutdown mid-operation | operation's own source moving | yes (in-transit survives because `mark_unknown` keeps `moving` records, `loaded.py:193-197`; only non-moving records are dropped) |
| R-h | `openace.py:1048-1056` `_mark_unit_heads_unknown` (unit accept / replaced) + `loaded.py:221` `mark_unit_unknown` | the box was swapped; the new unit's filament is at rest (Q6) | the old filament's slot is gone: P2 |
| R-i | `recovery.py:540` verified + unreadable sensor -> `continuity_unestablished` | nothing moved | yes |
| R-j | `recovery.py:549` verified empty + sens present -> held unknown | out-of-band filament | **no** |
| R-k | `assist.py:539` FORGET | — | erased on purpose |
| R-l | first start / no saved record (`loaded.py:94-95`); `state_store.py:301` restores a saved unknown | out-of-band or never recorded | **no** |

R-a..R-i are openACE losing a fact it had. Only R-j and R-l are genuinely sourceless; R-k is removed.

After Q3, the sensorless sites are deleted outright, not redesigned: A8, A10, A22 (`EMPTY=1`), the
"on your word" branch of A27, and `Evidence.LENGTH_ONLY` / `USER_CONFIRMED`.

---

## 2. Root-cause fixes: never lose a known source

**Invariant S:** a head record never loses a source openACE knew. `unknown` records always carry the
destination they had, or the destination being moved. A sourceless record exists only for filament
openACE did not put there (R-j, R-l).

1. **One uncertain-record call.** `mark_uncertain(head, destination)` replaces `mark_unknown(head)` at
   R-a..R-e: keeps destination and identity, saved before the next motion (`loaded.py:235-246`).
   `IN_TRANSIT` when that filament may have moved (R-b, R-c, R-d), `PERSISTED` when nothing moved (R-a
   preserve branch); R-e (nothing moved) writes nothing. R-g is already kept (`loaded.py:193-197`).
2. **Maintenance moves (R-f, `adaptive.py:406-408`).** Moved slot X is the record's destination:
   `IN_TRANSIT` X. Otherwise the occupant's record is unchanged and X gets a parked record from its
   measured travel (RB-25), so its next use localizes it.
3. **Unit replaced (R-h, Q6).** The new unit's slots are at rest. A head record naming the old unit keeps
   its destination as `PERSISTED`; the next tool change or Unload on that head runs the unload's inlet-clear reverse (`unload.py:526-575`), which
   cannot clear the sensor (the old filament is not the new slot's), so P2 purges it. `mark_unit_unknown`
   is removed.
4. **Slot refilled (flag empty -> present) on a slot a record names.** Never applied to a printing head
   or inside the runout chain (`select.py:490-530` owns that). Idle, sensor clear: the head is empty and
   the new spool loads normally from rest. Idle, sensor present: the old tail is in the head: P2.
5. **Unreadable sensor** is neither a demotion nor a waiver: the record stays; every check that needs a
   reading (I6 commit `select.py:2691`, `resume_destination_problems` `select.py:1073-1075`, the unload
   clear edge) fails with an alert until it reads. `Evidence.CONTINUITY_UNESTABLISHED` is dropped.
6. **Persist before motion**, verified: every motion records `in_transit` (and RB-25 parked) first and
   refuses to move if the save fails.
7. **No deliberate sourceless unknowns.** FORGET (R-k) is removed; `hold_unknown` only for records with a
   source; a restored sourceless unknown (`state_store.py:301`) is R-l.
8. **Sensor required (Q3).** `[openace_head]` without a qualified `toolhead_sensor` is a config error
   naming the head (`openace/binding/config_model.py`); sensorless code paths are deleted (§5).

---

## 3. Procedures (inside the person's press or the print's tool change; no question)

### P0. Settle by the sensor (every record with a source, and single-route heads)
- Record names a slot, sensor present, slot flag present, unit connected: that filament is there; a change
  away from it unloads it normally.
- Record names a slot, sensor present, but its flag reads empty or its unit is gone: P2.
- Record names a slot, sensor clear: an interrupted change may have left it in the tube; existing
  in-transit handling (brought to the sensor and unloaded clear of the hub while its slot grips it,
  `select.py:962-988`), else P3.
- **Single-route head** (one ACE slot, or hand-fed only), sensor present, no source: loaded from that
  route (a hand-fed head with its recorded hand identity, reported as assumed). Sensor clear: empty.

### P1. Identify the occupant (Q1/Q9): sourceless filament at a head with 2+ ACE routes
Trigger: head sensor present, record has no source (R-j filament appeared at a verified-empty head, or
R-l never recorded). Runs at the start of the tool change or Unload, **before the head is heated**.
0. **Skip** a route whose parked record places it behind its hub merge by at least the push length +
   `hub_margin_mm` (an RB-25 staged slot): it cannot be the occupant and counts as free; it does not move.
1. For each other ACE route of the head, one at a time, two independent tests (owner, 2026-11-30):
   - **push**: a slow measured 20 mm forward, stopping at a stall (a step that delivers under half its
     command);
   - **pull**: then a slow measured pull back **regardless of how far the push went**, also stopping at
     a stall. A pull-back is a retreat, so it is always safe to make. Its length is
     `max(measured forward, 20 - p1_net_back)`, where `p1_net_back` (>= 0, persisted in the slot's parked
     record) is how far P1 has already left this slot behind its start. So the slot ends at most 20 mm
     behind where it was before P1 first ran, however many presses rerun P1; `p1_net_back` resets when
     the slot next moves forward in a load or a localize.
   A direction "moved" when it delivered the full push length; it "stalled" when it stopped under
   `tip_identify_moved_mm`; anything between is a **partial stall**. 20 mm and 5 mm are starting values:
   HW1 sets `tip_identify_moved_mm` above the occupant's measured slack absorption on the head's longest
   route, and the push (`tip_identify_push_mm`) stays at least that threshold + 10 mm (if the slack
   exceeds about 15 mm, the push grows). A misidentification still ends safely: unloading the wrong slot
   leaves the sensor present, which is P2's alert.
2. Classify each slot:

   | Push | Pull | Meaning | Record |
   |---|---|---|---|
   | moved | moved | free bystander, behind the hub | back where it was (net 0) |
   | stalled | moved | **wedged at a hub** against another filament passing through; not the occupant; the 20 mm retreat clears that hub | parked, bounded: 20 mm behind where it was |
   | stalled | stalled | **the occupant**, gripped by the extruder or held at the cold nozzle | (see 3) |
   | anything else (moved/stalled, any partial stall) | | not identified | measured travel recorded |

3. Exactly one slot stalls both ways, and every other route is free or wedged-and-cleared: that slot is
   the occupant. Its record is written (`IN_TRANSIT`, identity = the slot's record) and the change carries
   on, unloading it normally.
4. Anything else (no slot or two slots stalling both ways, any unidentified slot, a route whose unit is
   disconnected or whose flag reads empty): **alert**, the tool change pauses, nothing else moves:
   "Head 2 has filament openACE did not load and could not match to a spool: A1 moved freely, B1 would
   not move either way, B2's ACE is disconnected. Remove the filament from Head 2, or check B1's spool,
   then press Resume." The next press runs P1 again.

### P2. Filament the slot does not pull back (Q2/Q4/Q6): runout purge
Trigger: an unload's inlet-clear reverse (`unload.py:526-575`, bounded by `inlet_clear_limit_mm`) ends
with the head sensor still present; or P0 finds the named slot no longer holding it (flag empty, unit
gone or replaced).
1. Run the runout purge (`purge_runout_tail`, `select.py:486-535`: purge position, print temperature,
   `runout_purge_mm` in 10 mm steps), watching the head sensor.
   (`purge_runout_tail` today refuses unless the sensor reads clear, `select.py:497-498`; P2 calls its
   motion with the sensor present and stops on the clear edge.)
2. Sensor clears during it: purge one more `runout_purge_mm` (the tail between sensor and nozzle), record
   the head empty, and carry on with the change.
3. Sensor still present after it: **alert**, the change pauses:
   "Head 2 still reads filament after pulling A1 back and purging 100 mm. There may be broken filament
   in Head 2's tube, or Head 2's filament sensor may be faulty. Check them, then press Resume."
4. **Broken strand** (the pull-back trigger, where slot X still grips the spool-side piece, whose tip may
   sit below the hub): before any other slot Y moves, X is **localized forward** (RB-25 N10 edge feed:
   the head is empty and its sensor clear, so X's path is free and the sensor stops it), then goes home by
   its now-known record. Only then does the change load Y. This step does not apply to the runout-tail
   or replaced-unit triggers, where nothing upstream grips a piece.

### P3. A strand short of the head that no slot grips (sensor clear)
The head is recorded empty and gets a **saved head-level marker**: "a strand no slot grips may be in this
head's tube, from <slot>" (`strands` in saved state). While the marker stands, every incoming load on
that head first probes its slot forward with the RB-25 localization (measured chunks; on contact it backs
off margin + spring) -- never the normal edge feed with its re-pushes against a loose strand at the hub,
on any press and across a restart. Contact: **alert** "Something blocks Head 2's tube about 420 mm from
B1's spool. Check Head 2's feed tube, then press Resume", and no feed retries. Arrival at the head's
sensor (the probe's, or a load's) clears the marker; a clear path without arrival lets the load go on, and
its own arrival clears it. The second-press-as-the-person's-word rule (`STRANDED_WARNED`) is removed.

The marker replaces the stranded slot's unknown-position record (revision 9.4, review): with that record
RB-25's hub-jam rule tried to localize a slot that reads empty and refused the load, and nothing grips the
strand anyway, so nothing could move it to look for it; a spool put back in that slot starts at rest. What
has to be remembered is about the head's tube, not the slot, and it must outlive the press that found it:
an in-memory flag consumed by the first probe let the second press run the normal load into the strand.

### P4. Hand-fed / ACE kind changes (sensor-equipped heads only)
Recorded hand load, ACE tool wanted: heat, tip-shape, one extruder reverse out of the gears; alert "Head 2
has hand-loaded filament. Pull it out of Head 2 to use A1." (openACE has no motor behind it); the sensor
clearing settles the head empty. ACE load, hand-fed tool wanted: openACE unloads it to rest, then the
screen's hand-load flow.

### P5. Unreadable sensor
Records kept; alert "Head 2's filament sensor cannot be read. Check it, then press Resume."

---

## 4. Safety flags in these procedures

- **Hub jam (P1).** A non-occupant whose tip sits near the hub merge meets the filament passing through
  during its push and stalls there. That case is now **detected** (stalled forward, moved back) and
  **cleared**: its 20 mm pull-back retreats it out of the merge before anything else moves, and the
  occupant is unloaded only after every other route has been classified. 20 mm is shorter than the
  hub-jam note's "real clearance" (approach + spring travel); RB-25's localisation backs the slot off
  further on its next use. A partial stall either way is not classified and ends in the alert, so the
  occupant never moves after an unexplained contact.
- **Eject (P1, P2, Q6).** P1's cumulative pull-back is capped (`p1_net_back` <= 20 mm across every rerun),
  so a slot that stalls forward at rest ends at most 20 mm behind rest even after many presses, well inside the rest margin ("well over 100 mm past
  the feeder grip"); the slot flag stays a stop. P2's pull-back is
  the unload's bounded inlet-clear phase (<= `inlet_clear_limit_mm`, 50 mm); the long withdrawal to rest
  only starts after the sensor clears, so a broken strand cannot drag its slot past rest. After a unit
  replacement (Q6) that phase pulls the new spool <= 50 mm behind rest, inside the rest margin; its parked
  record notes it so RB-25 does not learn `head_mm` from that start.
- **Wrong answer from heat (P1).** Pushing into a hot nozzle extrudes, so the occupant would "move freely"
  and P1 would end in the alert rather than mis-identify. P1 therefore runs before the head heats in the
  tool change. Not a safety problem; noted because a print's tool change preheats.
- **Print-killing.** Every outcome is a pause with an alert inside the tool change, never a cancel;
  P1/P2/P3 run at the swap's park.
- **Purging a strand still attached to a bound spool (P2).** If the pull-back failed because the spool
  is bound (not broken), the purge pulls against it: bounded at two `runout_purge_mm`; the sensor stays
  present and P2 ends in the alert. No damage beyond extruder clicking.

---

## 5. Impact on OPENACE_RECOVER and the screen

**Stays** (non-moving): `OPENACE_RECOVER [HEAD=] [UNIT=]` (confirm stops, reopen units, settle heads by
P0), and `CLEAR_PAUSE=1`. No message names it.

**Removed:** `CONFIRM=1` with `UNIT=`/`SLOT=`, `FORGET=1`, `EMPTY=1` (`openace.py:5288-5366`,
`recovery.py:465-524`, `assist.py:533-573`), `_head_options` (`recovery.py:637`), the `questions`
vocabulary (renamed `waiting`, plain physical preconditions); `Evidence.CONTINUITY_UNESTABLISHED`,
`STRANDED_WARNED`, `USER_CONFIRMED`, `LENGTH_ONLY`; the D3 refusal and its `attribution` pause stage
(`adaptive_flow.py:31`, `select.py:1405-1414`); `mark_unit_unknown`; every sensorless branch (A8, A10, the
sensorless half of A27, `_confirm_direct`'s sensorless path `select.py:1294-1299`). All "run
OPENACE_RECOVER" hints become retry words. `docs/commands.md` lines 48, 51, 100, 133 rewritten.

**Screen (WM+):** WM+ `main` sends none of these commands today. It must not add confirm/forget/
mark-empty controls; shows `contents: present_unknown_source` as information ("Not loaded by openACE;
checked at the next load or unload"); drops the `attribution` stage; P1/P2/P3 alerts arrive as normal
attentions with the message above.

---

## 6. Tests

Rig tests (`tests/coordinator`, `rig` / `rig2`):
- T-S1 persist before motion: every motion has a saved record naming its source first; failed save -> no
  motion.
- T-R root causes: R-a..R-f each keep the destination (or write nothing for R-e); next press settles by
  P0.
- T-Rh unit replaced: record `PERSISTED`; next Unload: inlet-clear reverse leaves sensor present -> P2
  purge -> empty; the new slot's parked record notes its <= 50 mm withdrawal.
- T-B5 slot refill: during a print / runout chain untouched; idle clear -> normal load; idle present -> P2.
- T-Ri unreadable sensor: record kept; RESUME and the I6 commit refuse with the alert.
- T-Cfg a head without a toolhead sensor: config error naming the head.
- T-P0 single-route heads (ACE and hand-fed) settle by the sensor; hand identity reported as assumed.
- T-P1a two-route head: B1 stalls both ways, A1 moves both ways: B1 identified; A1 net 0; change
  continues.
- T-P1b wedged bystander: A1 stalls forward and moves back, B1 stalls both ways: B1 identified; A1's
  record is 20 mm behind its start (bounded); the occupant's unload starts only after A1's pull-back.
- T-P1c pull is independent of the push: a slot that stalled forward at 0 mm pulls back 20 on the first
  run.
- T-P1h repeated presses on a forward-only obstruction (push stalls at 0, pull moves): the slot's
  position never passes -20 mm from its start (run 1 pulls 20, later runs pull 0); `p1_net_back` survives
  a restart and resets after the slot's next forward load or localize.
- T-P1e none or two stalling both ways / a partial stall / moved forward then stalled back / a
  disconnected route: alert lists each slot's result; no other motion; next press reruns P1.
- T-P1d P1 runs before the head's heat command in a print's tool change.
- T-P2a inlet-clear leaves sensor present; purge clears it at 60 mm -> second purge -> empty -> change
  continues.
- T-P2b sensor still present after the purge -> alert "broken filament ... sensor may be faulty"; total
  purge <= 2 x `runout_purge_mm`.
- T-P2c broken strand: after the purge clears the head, X is localized forward to the sensor and taken
  home before Y moves; Y's feed starts only after X is home. Not run for the runout-tail or
  replaced-unit triggers.
- T-P1f a route parked behind its hub by >= push + `hub_margin_mm` is not pushed and counts as free.
- T-P1g `tip_identify_push_mm` < `tip_identify_moved_mm` + 10 is refused at config.
- T-P3 strand short of the head: arrival continues; contact -> alert; no "person's word" second press.
- T-P4 kind changes on sensor-equipped heads.
- T-R5 `OPENACE_RECOVER CONFIRM=1` / `FORGET=1` / `EMPTY=1` rejected as unknown parameters.
- T-L lint: no user-facing string contains `CONFIRM=1`, `FORGET`, `EMPTY=1` or `OPENACE_RECOVER`.

Hardware (ZR-Ultra, a two-route hub head; not run until approved):
- HW1 P1 thresholds: occupant loaded with the ACE's own button, nozzle cold; record push and pull travel
  for the occupant slot, a free slot, and a slot pushed into the hub against the occupant (sets
  `tip_identify_moved_mm` above the occupant's slack absorption on the longest route, and the push to at
  least that + 10 mm; checks the occupant's tube slack does not let it "move" the full push either way, and
  that the wedged slot's 20 mm pull-back frees it).
- HW2 P1 end to end: request the other slot's tool; the occupant is identified and unloaded.
- HW3 P2: a pre-cut strand in the head (no slot holds it): purge clears it; a long strand ends in the alert.
- HW4 unit replacement with a head loaded (Q6): next Unload ends empty via P2.

---

## 7. Review log
- Revisions 1-8 (2026-11-30): adversarial review rounds 1-7 on the probe design (W/H/C, withdrawal
  budget); verdict YES on revision 7. Superseded by the owner's answers; the root-cause fixes (§2) and
  the safety rules that still apply (§4) are carried over.
- Revision 9: owner's procedures (P1, P2), sensorless support removed, Q6 simplification.
- Revision 9.1: owner's P1 note: push and pull tested independently (20 mm each, both stopping at a
  stall); stalled-forward/moved-back is a wedged bystander, detected and cleared.
- Revision 9.2 (review of 9): P2 broken strand localizes the gripping slot forward and home before
  the incoming slot moves; P1 threshold and push length set by HW1 (push >= threshold + 10); staged
  slots behind their hub skip P1; section 2.3 wording.
- Revision 9.3: P1's cumulative pull-back capped at 20 mm per slot (`p1_net_back` in the parked record,
  reset on the next forward move).
- Implementation (wip/rb28-impl, 2026-12-01), deviations accepted by the team lead:
  - **R-b/R-c on a loaded head stay PERSISTED, not IN_TRANSIT (§2.1).** A buffer assist pushes from
    behind; it never moves the filament the extruder grips. So an assist fault, an unconfirmed assist
    stop or a purge whose motion did not settle, on a head LOADED from the assisting slot, keeps that
    record as PERSISTED history, corroborated by the head sensor at the next press. IN_TRANSIT is used
    only when the assist was cut short during a load. Reason: with IN_TRANSIT, the next RESUME treated an
    uncertain assist on a printing head as an interrupted change and pulled the filament out and loaded
    it again mid-pause. A printing head's filament is never recycled because of an assist fault.
  - The Evidence values are removed in the steps that drop their last users (LENGTH_ONLY step 2,
    STRANDED_WARNED step 8, CONTINUITY_UNESTABLISHED step 10, USER_CONFIRMED step 11), so every step
    lands green.
  - Known gaps: after a unit replacement (Q6) the pull-back trigger cannot tell the new spool from a
    broken strand across a restart, so it also localizes the new spool forward and home (one harmless
    move); the parked-record note that keeps RB-25 from learning `head_mm` from that start is not built.
    P2's broken-strand localization runs only on RB-25 routes. P3's contact alert is the feed's own
    "stopped about N mm from the unit" text.
  - Revision 9.4 (review of the implementation): P3's loose strand is a saved head-level marker
    rather than the slot's unknown record (see P3); a fixed-path broken strand (P2) is fed to the sensor
    and withdrawn its configured clearance, never rolled back blind; pause stages `retained` and
    `sensor_unreadable` key the screen's message.
  - `_p3_probe` is skipped for a unit that cannot measure its moves (ACE 1): without measured travel a
    probe cannot tell contact from progress, so the load's own checks apply on that head (the marker
    stays until filament reaches the sensor). A malformed saved marker (no unit) is kept on its head, and
    its contact alert says "a loose strand may still be in it". A marker that cannot be saved is said on
    the console, not only in the log.
  - P4 additions found in review: a second press before the hand-loaded filament is pulled out moves
    nothing more (it is freed once), and an unreadable sensor frees nothing (P5's alert instead).

---

## 8. Implementation plan

Written against `rebuild` merged into `wip/rb28` (ad6f6a1, AUD-04 in: `qualify.py`/`measure.py` gone,
`hold_extruder` in `operations.py`). **RB-28 lands after TIP-01** (`wip/tip01-impl`): start the
implementation branch from `rebuild` once TIP-01 is merged. Steps marked **[TIP-01 overlap]** edit a
function TIP-01 also changes; each keeps its edit to the part TIP-01 does not touch, so the merge is
textual only. Each step lands with its tests green.

1. **Record model (Invariant S).** `openace/model/loaded.py`: add `mark_uncertain(head, destination,
   moved)`; delete `Evidence.CONTINUITY_UNESTABLISHED`, `STRANDED_WARNED`, `USER_CONFIRMED`, `LENGTH_ONLY`
   (`:16-35`, `VERIFIED` `:47`), `mark_stranded_warned` (`:208`), `mark_continuity_unestablished`
   (`:216`), `mark_unit_unknown` (`:224`); `hold_unknown` (`:169`) only for records with a destination.
   `openace/binding/state_store.py:300`: a restored sourceless unknown is not held (R-l). Tests: new
   `tests/model/test_loaded_invariant_s.py`; rewrite the evidence cases in
   `tests/coordinator/test_head_evidence.py`.
2. **Sensor required (Q3).** `openace/binding/config_model.py` `parse_config` (`:293`): an
   `[openace_head]` without `toolhead_sensor` is a config error naming the head; drop
   `sensorless_load_mm`. Delete the sensorless branches: `select.py` `_load_attempt` (`:1860-1868`),
   `_confirm_direct` (`:1259`, the no-sensor tail), `preflight_destination` (`:1104`, direct sensorless
   branch); `klipper/extras/openace.py` `cmd_LOADED_DIRECT` / `cmd_UNLOADED_DIRECT` (`:2455`, `:2563`,
   the "on your word" branches). Tests: T-Cfg; delete sensorless cases in `test_capture.py`,
   `test_head_evidence.py`, `test_manual_submission.py`, `test_contracts.py`. **[TIP-01 overlap:
   `parse_config` — TIP-01 removes the `unload_prep` setting there; different lines.]**
3. **Root causes R-a..R-f, R-h, slot refill.** `openace/coordinator/assist.py` (`:145`, `:359`, `:378`,
   `:464`, `:472`), `select.py` manual prime (`:461`, `:465`) and reservation failure (`:766`, no write),
   `adaptive.py:407` (maintenance: `IN_TRANSIT` or a parked record for the moved slot),
   `klipper/extras/openace.py` `_mark_unit_heads_unknown` (`:1033`, Q6: `PERSISTED`, not unknown) and the
   UNIT_ACCEPT text (`:1444`); slot refill handling in `recovery.py` `on_unit_event` (`:248`), never for a
   printing head or inside the runout chain. Tests: T-R, T-Rh (record part), T-B5; rewrite
   `test_buffer_assist.py` unknown cases.
4. **Persist before motion.** A coordinator check that every ACE or extruder motion submission has a
   saved record naming its source (assert in `motion_executor.py` submission path, test-only hook).
   Test: T-S1.
5. **P0 settle by the sensor.** `recovery.py` `_recover_heads` (`:452`) and `settle_direct_heads`
   (`:603`, generalised to every single-route head, ACE or hand-fed, identity reported as assumed);
   `select.py` `_corroborate_persisted` (`:926`): drop the `STRANDED_WARNED` branch; a named slot whose flag
   reads empty or whose unit is gone routes to P2. Tests: T-P0; rewrite `test_stranded_incoming.py`.
6. **P2 runout purge for unretrieved filament.** `select.py` `purge_runout_tail` (`:481`): factor its
   motion into `_purge_tail(head, op, total_mm, stop_on_clear)` usable with the sensor present; P2 =
   purge until clear, then one more `runout_purge_mm`, else the alert. `unload.py`
   `_automatic_unload_steps` (`:403`): the two "inlet still present" exits (`:557`, `:590`) return a P2
   trigger instead of an INSPECT failure. Broken strand: `slot_distances.py` `_localize` (`:708`) on the
   gripping slot X, then its pull-home, before the incoming slot moves (`select.py`
   `_select_destination_once` `:625`, before the incoming feed). Tests: T-P2a/b/c, T-Rh (purge part);
   rewrite `test_stranded_unload.py`, `test_runout_tail.py` (shared purge). **[TIP-01 overlap:
   `_automatic_unload_steps` — TIP-01 replaced its tip-shape call (`:465-530`) with `TipShaper.run`;
   RB-28 edits only the inlet-clear exits after it.]**
7. **P1 identify the occupant.** New `openace/coordinator/head_identify.py` `HeadIdentifyMixin`:
   `_identify_occupant(head, op)` (skip staged routes, per-route `_p1_push` / `_p1_pull` with stall
   detection on the measured S2 chunk mechanics, classification table, cumulative `p1_net_back` cap);
   `loaded.set_parked` and `persistence.validated_parked` (`:113`) gain `p1_net_back`; config
   `tip_identify_moved_mm`, `tip_identify_push_mm` (with the `push >= moved + 10` check) in
   `config_model.py` and `CoordinatorConfig`. Call sites: `select.py` `_change_filament` (`:1381`,
   replacing the `_unattributed_head_refusal` branch) **before** the selection's heat commands (`:800`,
   `:804`), and `unload_only.py` `unload_head` (`:23`, sourceless branch). Tests: T-P1a..h.
   **[TIP-01 overlap: the `Coordinator` base-class line (`select.py:188`) gains `HeadIdentifyMixin` next
   to TIP-01's `TipShapingMixin`; `CoordinatorConfig` gains fields next to `tip_cool_timeout_s`.]**
8. **P3 strand short of the head.** `select.py` `_corroborate_persisted` stranded branch and
   `_stranded_path_text` (`:1006`): contact -> alert text; no person's-word second press. Test: T-P3.
9. **P4 kind changes.** `select.py` `_source_conflict` (`:534`) loses every CONFIRM/FORGET/EMPTY text;
   hand-fed in a head wanted for ACE: heat, tip-shape and one extruder reverse through TIP-01's
   `TipShaper` with the head's hand identity, then the alert; `unload_only.py` (`:50`, `:53`);
   `openace.py` hand-loaded message (`:1516`). Test: T-P4. **[Depends on TIP-01's `TipShaper`.]**
10. **Unreadable sensor.** `recovery.py` `_recover_heads` unreadable branches (no demotion);
    `select.py` `resume_destination_problems` (`:1038`) and `_inlet_continuity_lost` (`:2708`): alert
    text, no CONFIRM. Test: T-Ri.
11. **OPENACE_RECOVER and wording.** `klipper/extras/openace.py` `cmd_RECOVER` (`:5185`): remove
    `CONFIRM`/`UNIT`/`SLOT`, `FORGET`, `EMPTY`; `recovery.py` `recover` (`:310`) loses `confirm`,
    `_head_options` (`:630`) removed, `RecoveryReport.questions` -> `waiting`; `assist.py` `forget_head`
    (`:534`) and `confirm_empty` (`:546`) removed; `adaptive_flow.py` `_unattributed_head_refusal` (`:31`)
    removed; every "run OPENACE_RECOVER" hint -> `wording.retry_words` (`unload_only.py:53`,
    `openace.py:1444`, `:2980`, adapter unit-action texts). Tests: T-R5, T-L (lint over user-facing
    strings).
12. **Status and screen text.** `openace/binding/ui_status.py` `build_ui`: `present_unknown_source`
    wording, no `attribution` stage, the stuck-unload text (`:373`) becomes the P2 alert. Contract
    fixtures under `docs/contracts/openace-status-v1/`. **[TIP-01 overlap: `build_ui` and the fixtures —
    TIP-01 adds `tip_profile`; regenerate the fixtures after both.]**
13. **Docs.** `docs/commands.md` (lines 48, 51, 100, 133), the RB-28 flowchart in `docs/diagrams/`
    (7bca004) moved from proposed to accepted.
14. **Hardware** (after deploy, printer idle, owner present): HW1 (thresholds; sets
    `tip_identify_moved_mm` / `tip_identify_push_mm`), HW2, HW3, HW4.

Conflict summary with TIP-01: `unload.py` `_automatic_unload_steps` (step 6), `select.py` `Coordinator`
bases and `CoordinatorConfig` (step 7), `config_model.parse_config` (step 2), `ui_status.build_ui` and
the status fixtures (step 12), plus the dependency of step 9 on `TipShaper`. No RB-28 step touches
TIP-01's `tip_shaping.py`, `tip_recipe.py`, `tip_profiles.py` or the tip commands.
