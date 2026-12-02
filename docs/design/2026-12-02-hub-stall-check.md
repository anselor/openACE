# Hub stall check: find another slot's filament, or name the shared tube (RB-26)

Status: implemented on `wip/rb26` (from `wip/dry01-impl` c9ca5de), awaiting independent review and the
Head 2 hardware run. Supersedes the parked `wip/hub-check` (d5febe0, "unreviewed round 2"), which was
written before RB-25/RB-27/RB-28 and is kept for its history only.

## Owner's words (2026-11-29)

- "We should have a way to self diagnose this type of issue. If feeding gets an interruption in the
  vicinity of the shared hub, try feeding each of the other slots forward and pull back in sequence."
- "First you need to pull back A1 or it'll still be jammed against A2."
- "If multiple slots hit an obstruction without reaching the head in the vicinity of the same distance
  then there's likely an obstruction in the tube."
- Acceptance: "Head 2 with A2 left just past the hub: the next load finds it and clears it, or names
  the tube."

The hardware case: A2's filament was left in Head 2's hub by an interrupted change and the record did
not name it; five loads of A1 met resistance 193-285 mm out and paused. When the record names such a
filament, RB-25's hub-jam rule (`_clear_path_for`) already takes it back before anything moves. This
check is for the record being wrong or silent.

## What changed since d5febe0

RB-25 gives each route a learned `hub_mm` and `head_mm` and keeps every slot openACE leaves out of rest
on record (`parked`, with a measured position or a bound). RB-27 gives every load attempt a start
known as a range. RB-28 gives a bounded forward probe (`_localize`: measured 50 mm chunks, a stall
confirmed by a further 25 mm chunk, the head's sensor stopping it) and removed every "pull it back by
hand" exit. The check is rebuilt on those:

| d5febe0 | now |
|---|---|
| each other slot fed 20 mm, pulled back 20 + `preclear_mm`; "came back more than its forward" guessed it had been out | each other slot is probed forward with the localization chunks until it reaches the head's sensor or stalls: the sensor, not a reverse reading, says the path was open |
| `HeadLoad.offset_mm`, `loaded.hub_checked`, persistence feature 5 | RB-25 `parked` records (a bound before each stretch, the measured range after); no new record type |
| stall memory per head for the session, compared by raw distance or by learned route | the stalled slot and the probed slots stall within the same check; compared by distance short of the head (`head_mm`), else past the hub (`hub_mm`) |
| A1 "pulled back fully" judged from its own counts | A1's position range after the retry pull-back (RB-27) must be behind its learned hub |
| a slot that reached the sensor was unloaded by a bespoke heat/park/unload sequence | known `head_mm`: taken home by RB-25's `_pull_home`; unknown: the request is re-planned as a change from it (RB-25 round 4), the normal unload |

## Trigger

After a failed load attempt in `_change_filament`'s retry loop, once per selection, when all hold:

1. the route is an RB-25 route and its head has at least one other RB-25 route;
2. the attempt failed at `feed`, its feed met resistance (a contact in this attempt's rows) and the head's
   sensor reads clear: it stopped short of the head;
3. where it stopped is known as a range and is near the hub: at or past `hub_mm` when that is learned,
   anywhere otherwise. The range is the attempt's start plus the farthest its tip got (re-pushes are not
   double-counted). The start comes from the slot's parked record when the load began (rest, an exact or
   approximate position, or a bound: the normal case after RB-25 parked it behind the hub), then from
   each measured retry pull-back, RB-27's arithmetic, kept apart from RB-27's learning fields
   (review of 9cb1de5, B1: a parked start never ran the check);
4. the retry pull-back completed and left the stalled slot behind its hub: the range's upper end at or
   below its `hub_mm`; with none learned for it, at or below the shortest `hub_mm` learned on any route of
   the head, or with none learned there, near rest (at most min(250 mm, half the stall point)); and in
   those two cases also at least `hub_margin_mm + hub_spring_mm + 25` behind where it stalled (review Q3).
   Owner: pull A1 back first, or it is still jammed against A2.

A stall well short of the slot's own hub is in its own tube: the check does not run (the normal ladder
does). A feed with no recorded contact (a bound reached, a timeout) is not a stall.

## The check (`HubCheckMixin._hub_check`)

For each other route O of the head, one at a time, in slot order:

- **Skipped, nothing moves:** O's unit is disconnected or its slot reads empty (slot-empty is a stop);
  its position is unknown or not behind its hub (the hub-jam rule cleared those at the start; anything
  left is not safe to push); its unit is held by another operation. Each skip is listed in the status.
- **Probe:** O's unit is leased for O's own moves only and given back after (another unit's later link
  loss must not touch this load). Before each stretch of at most 200 mm, O's bound is saved to disk
  (persist before motion; a refused save stops the check and pauses). The chunks are RB-28's
  localization chunks (`_probe_forward`, shared with `_localize`). The budget runs to O's head distance
  plus margin, spring and slack when known, else `adaptive_arrival_cap_mm`.
- **O reaches the head's sensor** (the path past the hub is open): first the stalled slot's range is
  saved as its parked record and the head's record names O (persist before motion; a refused save pauses,
  review B2/S3). Known `head_mm` (or learned now, when O started from a clean ACE rest: review nit 9) ->
  O is recorded there exactly and taken home (`_pull_home`); once its sensor reads clear the head's record
  names the stalled slot again. A failure on the way leaves the head naming O, so the next press unloads
  O first. Unknown `head_mm` -> the request is re-planned in the same command as a change from O
  (`select_destination`'s RB-25 re-plan): O is unloaded normally, then A1 loads.
  The re-plan runs once per command: a second slot found that way on the re-planned pass pauses with
  the head's record naming it, so the next press unloads it first.
- **O stalls:** it goes back what it was fed, then home by its nearest-rest estimate (`_pull_home`). Its
  stall point is kept for the verdict. Like every RB-25 withdrawal home this is commanded
  `rest_withdraw_fraction` of the way (the ACE may under-read reverse travel), so it ends at or short of
  where it started by up to 1 - that fraction of its forward, never past rest; the record keeps that range
  (upper end = where it may be), and the hub-jam rule keeps the upper end behind its hub. It is not brought
  exactly home: no measurement says where exactly home is (review S5; see open question 5).
- **O runs its budget without contact or arrival:** it goes back the same way. With its head distance
  known, running past it without the sensor tripping is reported as evidence (route, tube or the head's
  sensor; review nit 8). A slot that started `clear` (behind the hub, distance unknown) is recorded
  unknown afterwards, never `clear` again without evidence.
- **A held stop** (a stop pressed during the check; the check opens the stop window as `_clear_path_for`
  does): the probe ends at the end of its chunk, what was fed comes back, and the load ends as the normal
  "stopped" pause (review S6). **A second stop, a link loss or any failure:** the check ends at once; O's
  saved bound stands, so the next press takes it back (RB-25 hub-jam rule) before anything else moves.
- Each probe has its own time budget (`adaptive_timeout_s`), not what is left of a swap's (review nit 7).

After every probe the head's sensor must read clear; if it does not, the check ends with that evidence.
A1 does not move during the check; the retry ladder's next attempt follows.

## The verdict: several slots stalling at about the same place

Two stalls (A1's and a probed slot's) are "at about the same place" when, on a reference both slots have
learned, their ranges come within `shared_stall_band_mm` (default 30, whole mm 1..300) of each other and
neither range is wider than twice that band (a wide range cannot say "the same place"; review S4):

1. distance short of the head (`head_mm - stall`) when both `head_mm` are learned (right for chained hubs);
2. else distance past the hub merge (`stall - hub_mm - hub_margin_mm`) when both `hub_mm` are learned;
3. else no verdict (raw distances from the spools mean nothing when the tubes to the hub differ): the
   pause lists each slot's stall distance as evidence.

No slot may have reached the head. Then the load's messages say, as evidence and possible cause (owner
2026-10-04: report what was seen, name possible causes, do not diagnose):
"A1 and A2 both stopped about 300 mm short of Head 2 without reaching it: something probably blocks the
tube they share after the hub (a broken piece or a kink). Check that tube, then press Resume."

With a verdict the load stops retrying and pauses at once (stage `path`, as RB-28 P3 on contact; owner
answer to Q1 via review): no more feeding into a blocked tube. Pause, never cancel. A slot that reached the head during the check is reported plainly:
"A2 reached Head 2 during the hub check and was taken home" (no claim that it was the cause).

## Rules kept

- No full-length retract without head-sensor confirmation: a probed slot goes back what it was fed and
  then home only by its nearest-rest estimate; only a slot seen at the sensor is taken home by its head
  distance.
- Slot-empty flag: a slot reading empty is not probed; a probe or return that sees it stops the check.
- Incoming before occupant: A1 is behind its hub before any other slot moves.
- A short move is progress: a chunk is contact only below half its command, confirmed by a second chunk.
- Pause, never cancel: every outcome is the existing `_pause` path inside a print.
- Labels: texts carry ids ("head h1", via `_label` for slots); the binding relabels them ("Head 2", "A2").

## Status and screen

`printer.openace.hub_check` (not part of the contract): `{head, source, state, stall, rows, verdict}`,
JSON only (rounded finite numbers or null). The progress `detail` is `"hub_check"` while it runs
(contract v1: "Ignore values you do not know").

## Review points carried from d5febe0 (round 1, 2026-11-29) and where they stand

No written round-2 findings were found (the branch was parked with the round "unreviewed"). Round 1:

- D1 nothing found is lost: a slot seen at the sensor is taken home or unloaded normally; every probed
  slot keeps a record of where it is. Kept.
- D2 a failed save stops the check before the slot moves. Kept (bound saved before each stretch).
- D3 a stop during the check leaves the moved slot on record and the next press withdraws it: now RB-25's
  parked bound and hub-jam rule; `HeadLoad.offset_mm` and `_withdraw_offset` dropped.
- D4 the check runs only when the stalled slot is fully back: now "behind its learned hub" (RB-27 range).
- D5 a bystander's unit is leased only for its own moves. Kept (`release_lease`, `untrack_slot`).
- Wording (c) no command names on the screen. Kept. Wording (b) a progress-row sentence while running:
  dropped; the `hub_check` detail says what is happening and the outcome is in the load's note or pause.
- `loaded.hub_checked` (each bystander once until next used): dropped. A probe returns a slot to where it
  started, so repeated checks cannot wind a spool out of its slot.

## Found on the way (fixed here, with tests)

- **Retries pulled an RB-25 slot out of its unit.** A stalled feed's own pull-back commands
  `rest_withdraw_fraction` of what it fed (never past rest when the ACE under-reads reverse travel);
  `_pull_back_for_retry` then took the uncommanded share as a remainder and pulled it back too. With a
  5 % under-read each retry ended further behind rest and the third attempt found the slot out of the unit.
  On RB-25 routes the retry pull-back now leaves that share alone.
- **The plain edge-feed load did not record contact.** Its feed row now carries `contact` (no progress),
  as the assisted load's rows do, so a stall there is recognised as one.
- `_localize`'s chunk loop is now `_probe_forward`, shared by RB-25 localization, RB-28 P3 and this check.

## Review of 9cb1de5 (2026-12-02) and what changed

B1 parked start ranges; B2 the head names a slot found at the sensor before it moves; S3 saves checked,
the head named before the found slot's record is cleared; S4 no verdict from wide ranges; S5 home by the
nearest-rest estimate and no `clear` without evidence; S6 a held stop is the normal stop; Q1 pause on a
verdict; Q3 the no-hub gate; nits 7 (own time budget), 8 (sensor-should-have-tripped evidence), 9 (learn
from a clean rest), 10 (the retry pull-back's intended share from the net forward). Nit 11 for WM+: the
progress `detail` `"hub_check"` needs a screen sentence, e.g. "Checking Head 2's other slots".

Re-review of 540de5a: R1 a stop held during the chunk in which a slot with no head distance reaches the
sensor is obeyed before the re-plan (RB-25 rule 4): the load pauses "stopped" and the head's record names
that slot, so the next press unloads it first. N1 a near-rest record left by openACE's own withdrawal home
(`out_mm` 0 with `back_mm`) is a start range [0, (1 - fraction) x back_mm], not exact rest; a failed return
to the purge position is added to the stop's message.

UX-11 review on wip/int-2: retries ratcheted the slot outward. Each failed attempt's pull-back is
commanded `rest_withdraw_fraction` of the way (so it never passes rest at any read >= that fraction), which
at a truer read leaves (1 - f / read) of the feed out, and those add up (tube model, 3000 mm feeds: 300 mm
per attempt at a 1.0 read). No command rule can stop that on its own: for a read anywhere in [f, 1], a
total reverse small enough never to pass rest at a read of f leaves at least (1 - f) of the total forward
out at a read of 1. Only a physical reference (an arrival, a known stall) or a truer f
(`rest_withdraw_fraction`, RB-25's calibration item) shrinks it. There is no ladder pause on any head
(rb26-review F1, team lead's decision, consistent with the owner's feed retry rule and their "keep retrying"
answer; the ladder pause of b58b7e6 cut ZR-U loads to 2 of 5 attempts with no alternate-position lap,
because the RB-27 upper estimate grows about (1 - f^2) of each feed while the real leftover grows
(1 - f / read)). The full retry rule runs (every attempt, one lap of the alternate feed positions, then the
pause). When the load finally fails short of the head, the head's in-transit record names the slot, as
the owner's "Auto-check" rule of 2026-11-29 has it: the next load or unload brings it to the head's sensor
and back clear of the hub, or, if that reseat meets resistance (its own tube blocked), pauses in plain words
before any other slot moves. (623e4cb parked the slot's range instead when it reached past its hub; that
range was always wider than 250 mm, so the next press localized it, its contact was recorded `clear`, and
the other slot was fed into it: rb26-review probe 5. Removed.) After an arrival (the tip at the sensor, a known head
distance) the retry's start is anchored at that head distance, in both the hub check's range and RB-27's,
so an approximate start's width and a capture miss's extra travel do not carry into later attempts. Reads
below f are outside RB-25's envelope (f must stay at or below the worst read): each pull-back then runs past
rest and retries add that up too. `rest_withdraw_fraction` stays 0.90; raising it (the reviewer suggested
0.97) is RB-25's calibration item for the owner.
N2: a near-rest record's upper bound is `from_hi_mm - back_mm x f` (rb26-review F2: `_pull_home` records the upper
estimate of where its withdrawal started as `from_hi_mm` beside the lower `from_mm`), else `from_mm - back_mm x f`.
RB-25 localization contact (rb26-review): a contact from an unknown position or a bound too wide to place
it, with the head EMPTY, may be a blockage past the hub (there was no other slot's filament to meet at the
merge), so it is recorded unknown, never `clear`, unless its upper end after the back-off is behind its
learned hub; `_clear_path_for` then moves nothing else on the head and pauses: "A2 may still be in Head 2's
tube past the hub (probing it forward met resistance about N mm on, with Head 2 empty); nothing else on
Head 2 moves until it is clear. Check A2's tube, then press Resume." With another slot's filament in the head
the contact is that filament at the merge, and `clear` stands (RB-25's design).
Reseat wording (rb26-review of 65a2c9c): a load that used all its attempts leaves its in-transit record
with `cause: "failed_load"` (persisted; only on an in-transit record). When the next press cannot bring that
slot back to the head's sensor it says: "A1 did not reach Head 1 on the last load and still cannot be
brought to Head 1's sensor (it met resistance about N mm on). Nothing else on Head 1 moves until A1's tube is
clear. Check A1's spool and tube, then press Resume." A genuinely interrupted change keeps RB-28's words
("filament from A1 was left in the tube by an interrupted change and could not be brought back to Head 1
(...)"). Both carry only labels and what was measured; the raw reason goes to the log. The narrow-bound
contact record uses `upper - back x f` so it stays a true upper bound at an over-read.
Near-rest records and a short hub (rb26-review, int-2 merge): a rest record left by openACE's own
withdrawal home (`back_mm`, `from_mm`/`from_hi_mm`) may still be up to `(from_hi_mm or from_mm) - back_mm x f`
out. Where that is past the slot's learned hub (hubs under about 240 mm), it is not "behind the hub": the
hub-jam rule takes it back first, just far enough (by `(upper - hub) / f` of reading) that its upper end
is at the hub, and the record's `back_mm` grows by what came back. Hubs like the ZR-Ultra's (412 mm and
up) are unchanged. With no hub learned the rest record still counts as behind the hub.
F3: when a localized slot is found at the sensor and the request is re-planned, the head's record names it first
(checked; a refused save pauses) and only then is its parked record dropped. When the localized slot is the
requested one, the re-plan still unloads it and loads it again; feeding it on from the sensor would need the
load to start with its inlet already triggered, which the load path refuses today (not changed here).

int-2 findings (UX-11 implementer):
- (a) The design's floor for the reverse read is `rest_withdraw_fraction` itself (default 0.90; RB-25: it
  must stay at or below the worst read seen; hardware read 1.02-1.07 on 2026-11-30). Every "never past
  rest" guarantee holds at reads >= f, and the tests run at that floor. A separate margin below f would
  only be a smaller f under another name, with the same cost (more left out at a true read), so the knob
  stays the one fraction; below it, pull-backs run past rest and retries add that up, and the slot-empty
  flag is what stops the load. The 1430-for-1400 learning was not caused by the read: RB-28's strand
  probe moved the incoming slot after its start had been planned as rest, and the load learned from that
  stale start. The start is now re-read after the probe (as after `_clear_path_for`).
- (b) A slot localized from a bound too wide to pull back, found at an empty head's sensor with no head
  distance, was backed out by its forward (commanded 90 %: up to 10 % of it further out than it started,
  1155 from 1100). Where a re-plan is possible it is now re-planned as a change from it, bounded start or
  not (RB-25 round 4's rule); an Unload or the strand probe, which cannot re-plan, still backs it out. The
  "inlet sensor already triggered" refusal itself was the tube rig clearing its sensor before applying the
  retract; the rig now applies the travel first.

## Decisions (owner answers via the team lead, 2026-12-02)

1. After a shared-tube verdict the load pauses at once (stage `path`), as RB-28 P3 does on contact.
2. Probing a free slot all the way to the head's sensor and home is accepted. Mid-print this takes a few
   minutes per probed slot with the nozzle hot.
3. The no-hub gate is the one in Trigger 4 (the head's shortest learned hub, else near rest; plus the
   margin + spring + slack rule).
4. With no hub learned for the stalled slot the check still runs: it is the only way nothing is left in the
   tube. The cost (a free slot found at the sensor is re-planned and unloaded; that load learns no head
   distance for the requested slot) is accepted.
5. How close to rest a probed slot comes is set by `rest_withdraw_fraction`, RB-25's open hardware
   calibration item (docs/design/2026-11-29-slot-distances.md, Acceptance: Calibration). It stays open
   there; it is not an RB-26 decision.
