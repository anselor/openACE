# RB-32: `OPENACE_UNIT_RETRACT` reports a short pull-back instead of erroring

Status: accepted (tracker RB-32, 2026-12-08; revised after code review the same day). Reporting fix only.

## What happened

Hardware 2026-12-07: `OPENACE_UNIT_RETRACT UNIT=ace0 SLOT=1 MM=300 CONFIRM=1` moved 289 mm by the
encoder and answered with a G-code error:

    openace: A2 retract: catch-up budget exhausted; observed 289 / target 300 mm, commanded 300 mm;
    inspect spool/rewind or filament path; ...

## Current behaviour

`AdaptiveCoordinator.ace_retract` runs one command (`MotionProgress(mm, mm, command_budget=mm,
command_limit=1)`). The move is "done" only when the observed travel is within 10 mm of `MM`. Any larger
shortfall leaves `next_mm()` at 0 and the result is `progress.refusal(...)`, so `cmd_UNIT_RETRACT` raises
a G-code error, even when the unit plainly moved (289 of 300 mm).

## Why it is wrong

Owner rules: a short move is progress (carry the shortfall forward, stop only on no progress); no strict
distance bands; no halting errors for progress; report evidence, do not diagnose. A maintenance pull-back
that moved 96 % of its length is not a fault.

## Target behaviour

- **Progress, any length.** The one command made progress: a reading at or above min(5 mm, 10 % of the
  command); when `MM` is under 5 the counters cannot judge, so any non-zero reading counts. The command
  succeeds and answers the evidence only. No catch-up move is made (MM authorizes commanded travel,
  unchanged).
- **No verdict on the shortfall.** Unlike `OPENACE_UNIT_FEED` (which keeps its "it stopped early" clause),
  the pull-back says nothing about being short: the ACE's reverse encoder under-reads by about 5 %
  (`edge_feed.py`), so a full 300 mm pull-back can read 285 and would be falsely called short.
- **No progress.** Still an error, now worded as evidence instead of "catch-up budget exhausted" (this
  move has no catch-ups). This wording is local to the maintenance pull-back; `MotionProgress.refusal`,
  shared with the load and back-off paths, is unchanged.
- The slot is named by its label (`A2`): command answers and errors pass through the labelled-command
  wrapper.
- Everything else (refusals, stop confirmation, record changes, telemetry failures) is unchanged. A
  success sets no error and leaves the head's record moved/uncertain (or the slot out of rest), as before.

## Exact wording

Success, any length that made progress:

    openace: A2 pull-back commanded 300 mm, observed 289 mm; stop confirmed

No progress (error):

    openace: A2 pull-back: no progress: observed 3 of commanded 300 mm (possible causes: slipping or blocked filament, a reading attributed to the wrong move, or the ACE motor or filament-encoder counters)

## Tests

- coordinator: 289/300 succeeds with `actual_mm` 289, one command, no error, the head's record unknown;
  300/300 succeeds; 3/300 and 0/50 fail with the no-progress wording; MM=3 reading 0 fails and reading 1
  succeeds; the maintenance-limit test still sees exactly one command of `MM`.
- G-code: 289/300 and 50/50 answer exactly the success line; 0/50 and 3/300 raise in labels, never `ace0`.
