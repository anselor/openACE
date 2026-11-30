# R0 interruption soak (tracker R0-01)

Every interruption at every stage of a filament change, on the owner's ZR-Ultra with ACE A feeding
Head 2 through a hub. A cell passes when one Resume continues the print with the filament the file
asked for (checked from the log line `re-selecting T<n>` and the head's source label), or, for a
print Stop, when the printer ends idle with the head clean or Unload offered and working.

Test file: `openace_dry_green_teal_five_changes.gcode` (dry run: real filament changes and purges,
no extrusion in the body, body moves 3 mm higher, `M221 S1` around START_PRINT; the bed does not
need clearing between runs). Script: scoped stop through the `openace/abort` endpoint with the
operation id, then Moonraker `print/resume`.

## Stop of the change (what PAUSE during a change does), then Resume

Pairing: openACE 03db069 + WM+ screen 0327f6ef, 2026-11-28.

| Stage at the stop | Change | Stop to paused | Required tool recorded | Resume to printing | Result |
|---|---|---|---|---|---|
| tip shaping (unload + 30 s) | Green to Teal | 10 s | T2 | 3 min 20 s | PASS: `re-selecting T2`, A2 loaded (21:18; real-print file) |
| pull-back (unload + 60 s) | Green to Teal | 4 s | T2 | 2 min 04 s | PASS: A2 loaded (21:40) |
| feed (+ 8 s) | Teal to Green | 4 s | T1 | 47 s | PASS: A1 loaded; feed continued from where it was (21:45) |
| capture (+ 3 s) | Green to Teal | 3 s | T2 | 2 min 44 s | PASS: A2 loaded; pulled back and fed again (21:48) |
| purge (+ 5 s) | Teal to Green | 16 s | T1 | 2 min 46 s | PASS: A1 loaded (21:54) |
| start (position + 0 s) | Green to Teal | 2 s | T2 | 2 min 49 s | PASS: A2 loaded; whole change redone (21:58) |

Before the fix (e44a374, 20:33) the tip-shaping cell FAILED: required tool recorded as T1, log
`re-selecting T1 before resuming`. Fixed in 2ca40c6 + 03db069.

Observations, not failures:
- A stop during the purge takes 16 s to take hold (the purge move in progress runs to its end).
- After a stop during capture or purge the resume pulls the filament all the way back and loads it
  again, although it was already at or in the head. Safe; costs about two minutes and a purge.
- Console lines still showing internal ids: `T1 -> h1<-ace0:0`, `(purge unknown: no provenance)`.

## Pause request (Moonraker `print/pause`, what a front end's Pause sends), then Resume

Pairing: openACE f889fe3 + WM+ screen 94a0262c, 2026-11-28 23:40 to 2026-11-29 00:01, dry-run file
with `START_PRINT PRIME=0` (filament counter 0.0 through the prime step).

| Stage when the pause arrived | Print wants | Pause to paused | Required tool recorded | After Resume | Result |
|---|---|---|---|---|---|
| printing | Green | 8 s | T1 | printing with A1 | PASS |
| pull-back (unload + 20 s) | Teal | 163 s | T2 | printing with A2 | PASS |
| feed (+ 8 s) | Green | 62 s | T1 | printing with A1 | PASS |
| purge (+ 3 s) | Teal | 25 s | T2 | printing with A2 | PASS |
| pull-back (unload + 70 s) | Green | 94 s | T1 | printing with A1 | PASS |

Observation for the owner: a Pause that arrives during a filament change waits for the whole change
to finish (up to nearly three minutes) before the print pauses; nothing visible happens meanwhile.
During a Resume's redo the screen's PAUSE stops the move within seconds. Whether an ordinary change
should behave the same is the owner's decision.

Also on this pairing: print Stop from the screen during a change, 23:33: "Print cancelled.", idle in
21 s, console shows only the stopped line.

## Still to run

| Interruption | Stages | Who |
|---|---|---|
| Print Stop | tip shaping, pull-back, feed, capture, purge | agent; pull-back done 2026-11-28 19:25 and 20:03 (PASS) |
| ACE unplugged | pull-back done 2026-11-28 19:20 on bf20a11 (PASS); repeat on current build, plus feed and purge | owner |
| Blocked feed (filament held) | feed | owner |
| The same during a Resume redo | tip shaping, feed | agent |
| The same during START_PRINT's first load | feed | agent / owner |
| Power cut | printing, mid-change | owner |
