# UX-11: step messages and the head after a failed load

Owner, 2026-11-29 (photos): during Load the panel said "Preparing filament" while the printer homed;
during Unload it said "Preparing filament" while step 3 "Retract filament" was active. A load printed
"T6 -> h3<-ace1:0 (purge unknown: no provenance)". After a failed load whose last pull-back had
completed with the head sensor clear, the head stayed "in transit" and Unload was offered: "Why is
there confusion at all about the state?"

## What was there

- `openace_progress.operation.message` was `""` for the whole run (set only with a non-complete
  result, and by RESUME's heat wait). WM+ shows its own fallback for an empty message.
- The console success line is already "B1 loaded into Head 4" on this base (`abcc96e`, tested in
  `tests/klipper/test_plain_stop_and_success.py`); the T-line went to the log. Nothing to change.
- A failed load ends through `abort`, which leaves the head `IN_TRANSIT` (recorded before motion).
  Recovery keeps an in-transit record with a clear sensor as "in the tube" while its slot grips it
  (the 2026-11-29 Stop-during-feed case), so nothing ever settled it.

## Step messages (acceptance 1, 2)

`Progress` gains `step(key, text)`: the running row carries `step` (a key) and `message` (the
sentence). Keys: `homing`, `pick_up`, `park`, `heat`, `unload`, `tip_shape`, `pull_back`, `feed`,
`repush`, `reposition`, `return`, `hub_check`, `capture`, `purge`.

- The coordinator says which step starts: `_progress("step", (key, source))`. `source` names the
  slot that moves when it is not the operation's own (the outgoing slot of a swap's pull-back).
- A phase that starts sets its own default step (`heat` -> "Heating Head 4", `feed` -> "Feeding B1 to
  Head 4", `capture` -> "Loading B1 into Head 4", `purge` -> "Purging", `unload` -> "Unloading A2
  from Head 4"); `position` has none, its steps say it (`homing`, `pick_up`, `park`).
  A `detail` sets the matching step (`pull_back` -> "Pulling B1 back to ACE B", ...).
- The binding writes the sentence from internal ids and runs it through `_say`, so it reads in labels.
- No stale text: a phase change clears `step` and `message` before setting the new default; a phase
  with no sentence leaves `message: ""` and no `step`, and WM+ shows that phase's name. `finish`
  drops `step`.
- Homing is said only when it happens: the printer target answers `unhomed_axes(axes)`; `_park`
  says "Homing" when that is not empty.
- Feature `step_message` in `openace_ui.features` tells WM+ that a running row's `message` is the
  step text.

## The head after a failed load (acceptance 4)

The evidence: the attempt's last motion was a pull-back that `_load_pull_back` reported complete
(back within the counters' resolution), nothing moved forward after it, and the head sensor reads
clear. `_load_pull_back` marks `(d, rows, len(rows))` of `adaptive_status["attempts"]`; any later
feed appends a row and spoils the mark; each attempt starts with no mark.

When the final attempt fails (no retry left, or the retry is not made) with that mark intact, the
sensor clear, the operation neither closed nor aborting, and the slot an RB-25 (measured) slot, the
pull-back's end is worked out from this attempt's own measurements:

- from a rest start: the "near rest" record a withdrawal home writes (`out_mm 0`, `back_mm` the
  reverse reading, `from_mm` the forward);
- from a known non-rest start (a retry, RB-27): the range `hi + forward - reverse*f` ..
  `lo + forward - reverse/f`, recorded `exact`, `approx`, `low_mm`, only when it is at most
  `BOUNDED_SPAN_MAX_MM` (250 mm) wide;
- otherwise (an unknown start, or a wider range): no position.

Only with a position, saved to disk first (`_save_parked`), is the head recorded
`HeadLoad.empty(Evidence.TOOLHEAD_SENSOR)`, so `heads[].state` is `empty` and no Unload is offered.
Without one the in-transit record stands, and the next press settles it the established way (the
strand is brought to the head's sensor and back).

Review 2026-12-02 (blocker): writing a wide range, or an unknown record, and recording the head empty
was worse than the in-transit record. A wide EXACT+approx range read as rest in `_pull_home` (its
low end <= 10 mm), so a later reload learned a short head distance and another slot jammed at the
hub; an unknown record's localization used the pull-back's reverse reading as its budget. So:

- the rule above never writes a wide or unknown record;
- `_pull_home` now localizes any EXACT+approx record wider than `BOUNDED_SPAN_MAX_MM` (as it already
  did a wide BOUNDED one) instead of trusting its low end; this covers every approx writer.
- `_pull_home` (slot_distances.py, EXACT branch) applies the N10 rule to every writer's approx record
  (the swap withdrawal, `_set_parked_from_reverse`, staging, the hub check, this rule): wider than
  `BOUNDED_SPAN_MAX_MM`, it is localized, never taken home by its low end.
- When a narrow range's farthest estimate is at or below rest (`upper <= 0`), the rule writes the same
  near-rest record as a rest start (`out_mm 0` with `back_mm` and `from_mm`). It reads as rest, true
  within a reading error, and the next load learns a head distance from it only when that error is
  small enough (`_rest_info`, as after a withdrawal home). (Review 2026-12-02 asked for a note that a
  bare `out_mm 0` record here was harmless; it was not quite: with no `back_mm`/`from_mm`, the next
  load would have learned from it as from an exact rest. It now carries them.)
- A fixed-path ([openace_path]) slot has no position record, so its head is not settled either.

In the tube model, after several attempts the retry start is a wide range (the RB-27 outward ratchet
across retries; RB-26 is to bound it), so today only a single-attempt failure, or a retry from a
narrow start, settles the head. The rest keep the in-transit record, as before.

More stale text (review): after "reposition" and after a short re-push the step returns to the feed;
the retry pull-back's heater wait says "Heating Head 4"; each RB-26 hub-check probe says "Checking B2"
(step `hub_check`; the `hub_check` detail alone says "Checking the slots of Head 4").

## Contract changes (WM+)

- `openace_progress.operation.message` while running: the current step, in labels, or `""` = show
  the active phase's name. New optional `operation.step` (key above), present only while running.
- `openace_ui.features` gains `"step_message"`.
