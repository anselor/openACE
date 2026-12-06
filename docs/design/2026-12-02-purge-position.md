# PURGE-01: the ZR-Ultra purge position comes from `save_variables.purge_position`

Status: implemented on `wip/purge01` (code and tests only; nothing deployed).

## Why

The purge/park spot was hard-coded as X-13 Y80 in `config/openace-zr_ultra.cfg`
(`_OPENACE_ZRU_PARK`, `variable_park_x` / `variable_park_y`). The owner is building a purge bin on
the right side. The WonderMaker+ screen firmware is adding a Klipper `save_variables` entry
`purge_position`, a two-element list `[x, y]`, default `[-13.0, 80.0]`. openACE reads that same
variable, so the screen and openACE agree on the spot and one change moves both.

## Where the position was used (survey, 2026-12-02)

| Place | Use |
|---|---|
| `config/openace-zr_ultra.cfg` `_OPENACE_ZRU_PARK` | `variable_park_x: -13`, `variable_park_y: 80`; `G0 X{park_x} Y{park_y}` |
| `config/openace-zr_ultra.cfg` `_OPENACE_ZRU_FEED_POSITION` | the outside-of-bed loop starts and ends at `park.park_x` / `park.park_y`; its back lane stays its own `back_y` 270 |
| `klipper/extras/openace_printer_base.py` `_park_target` / `at_park` | reads the park macro's `park_x` / `park_y` to check the toolhead is still where park left it (0.5 mm) before an unload moves filament |
| `openace/` (core) | nothing: core only calls `printer.park()` / `printer.at_park()` |

`_OPENACE_ZRU_PURGE` makes no XY move. `WIPE_NOZZLE` is the vendor's macro and reads its own
`save_variables.wipe_position`; openACE only calls it.

## Design

The park macro's `park_x` / `park_y` stay the single contract every reader uses (the macro's own
`G0`, `_OPENACE_ZRU_FEED_POSITION`, and `at_park`). The ZR-Ultra target layer
(`klipper/extras/openace_printer_zr_ultra.py`) refreshes those two variables from
`purge_position` immediately before every `park()`.

So the value is read **at use time**, on every park: a change made on the screen takes effect on
the next park with no restart. Nothing else re-reads it mid-operation:

- `at_park` keeps comparing with the variables the last park actually moved to, which is "where
  park left it", even if `purge_position` changed since.
- `feed_position()` (the alternate-position loop of `_OPENACE_ZRU_FEED_POSITION`) is deliberately
  NOT refreshed (review of 0347ce4): its first leg starts from, and `POS=0` returns to, where the
  last park went. Re-reading there would make the first leg a straight move from the old spot to a
  new one, across the bed at print height once the spot can be on the right.

The variables are set on the macro object directly (`macro.variables`, what Klipper's own
`SET_GCODE_VARIABLE` replaces) rather than through a G-code command, so nothing is queued and
nothing can fail part-way.

Only openACE's own `_OPENACE_ZRU_PARK` is refreshed. An operator who points `park_macro:` at a
macro of their own keeps full ownership of its target.

Core (`openace/`) is not touched. The shared Klipper base gains one printer-neutral hook,
`target_status()` (returns `{}`); `openace.py` publishes it as `printer.openace.printer_target`
(guarded: a failing hook publishes `{}`, never an error).

## Validation

`purge_position` is accepted only when all of these hold:

1. it is a list or tuple of exactly two items;
2. each item is an `int` or `float` (not `bool`, not a string) and finite;
3. the point is inside the toolhead's travel limits on X and Y (`toolhead` status
   `axis_minimum` / `axis_maximum`, which Klipper takes from `[stepper_x]` / `[stepper_y]`
   `position_min` / `position_max`). The value is a G-code (G90) coordinate, the frame the macro's
   `G0` uses, so it is converted to the machine frame with the mounted tool's current offset
   (`gcode_move.position - gcode_move.gcode_position`), exactly as `_OPENACE_ZRU_FEED_POSITION`
   does. When the limits cannot be read, rule 3 is skipped (Klipper's own range check still
   applies to the move).

The value text in a problem is a short, never-raising rendering (at most 60 characters; `repr` of a
huge int raises on Python 3.11+, and is then shown as `<unprintable list>`). An int too large for a
float is "not finite".

**Not guarded: the dock zone, the brush, or anything else physical.** Validation covers only the
axis travel limits. A value inside the limits but in a dock's path, over the bed, or on the brush is
used as given; choosing a safe spot is the screen-side setting's job.

Absent variable, or no `[save_variables]` at all: the default `[-13.0, 80.0]`, silently.

Invalid value: the default `[-13.0, 80.0]` is used, the park proceeds normally, and nothing
raises. No pause, no error: a bad screen setting must never stop a print. One `logging.warning` is
written per distinct invalid value (not per park), and the state is published.

## Status

`printer.openace.printer_target.purge_position`, from the last park (documented in
`docs/commands.md` under "Not part of the contract"):

```json
{"x": -13.0, "y": 80.0, "source": "default", "problem": "purge_position [500.0, 80.0]: X 500 is outside the travel limits -15..312"}
```

`source` is `"saved"` (the variable was used), `"default"` (absent or invalid). `problem` is empty
unless the saved value was rejected. Before the first park the object is `{}`.

## Not changed

- `WIPE_NOZZLE` and `wipe_position`: no change in openACE. The wipe is the vendor's macro and
  already reads its own variable. If the bin moves to the right, `wipe_position` must be set to
  match on the screen side; openACE does not touch it.
- The alternate feed-position loop (`_OPENACE_ZRU_FEED_POSITION`) still goes purge -> back lane ->
  right side -> front -> left side -> purge. It was drawn for a purge spot at the left. With a
  right-side spot the loop still stays round the outside of the bed, but the return from the front
  (POS 2) runs back along the front towards the right instead of continuing round. Open question for
  the owner once the bin position is known.

## Interim spot behind the brush: `[-13, 285]` (owner, 2026-12-02)

Until the bin exists the owner purges just past the far end of the wiper brush (brush X-13
Y240..275; travel X -15..312, Y -3..350). (`[-13, 230]`, in front of the brush, was considered
briefly and dropped by the owner.) The code default stays `[-13.0, 80.0]`, matching the screen
firmware. **Superseded 2026-12-06:** the default is `[-13.0, 285.0]` (`DEFAULT_PURGE_POSITION` and
`variable_park_y` in `config/openace-zr_ultra.cfg`), so a missing or invalid `purge_position` also
purges by the wiper.

The owner's condition: "Y=285 is *probably* okay as long as motion stays front-to-back... Anything
within the bounds of the normal X/Y print travel range should be free of obstructions." Y285 is
behind the lane in front of the docks, so the travel is now constrained:

**Rule: the park never moves the tool sideways (any X change) behind the lane.** The lane is
`_OPENACE_ZRU_PARK`'s `variable_lane_y: 260`, a machine coordinate, corrected for the mounted
tool's Y offset when the macro renders. 260 is the screen firmware's own clamp for its first X move.
The lane is shared with the screen firmware: before every park openACE reads its save_variables
`dock_lane_y` (default 260.0) together with `purge_position` and copies it into `lane_y`. It must
be a finite number (int or float, not bool) inside the Y travel limits, unshifted, because it is a
machine coordinate. An invalid value uses 260, is logged once per distinct value, and is published
as `printer_target.dock_lane_y` (`{"y", "source", "problem"}`), the same way as the spot. A bad
lane never rejects a good spot, or the other way round. `feed_position()` keeps the lane of the
last park, like the spot.
The alternate-feed-position loop keeps its own back lane (`back_y` 270, proven on hardware), so
leaving for an alternate position still runs sideways at Y270, after a straight forward leg from
the spot.

`_OPENACE_ZRU_PARK` now:

1. from behind the lane, moves straight forward (Y only) to the lane;
2. if the spot is behind the lane, moves sideways (X only) to `park_x` at that Y, then straight
   back (Y only) to the spot;
3. if the spot is at or in front of the lane, keeps the single straight `G0 X Y` (both ends are at
   or in front of the lane). From in front of the lane to the default Y80, this is the same single move
   as before.

Steps 1 and 2 apply only when X has to change (more than 0.01 mm). Front-to-back travel behind
the lane is allowed, so a re-park from the spot (a retry park, back-to-back parks) or from the
wipe's end (X-13 Y275) goes straight there, with no dip forward to the lane and back through the
brush.

From an alternate feed position it returns round the loop, which ends at the spot (pure Y up the
left side), and the final `G0` does not move.

Checked by rendering the shipped macros and the screen firmware's `WIPE_NOZZLE`
(`tests/klipper/test_purge_position_paths.py`), for the spot and for the default, with the four
heads' real X/Y offsets from the ZR-Ultra's `saved_variables.cfg` (t0 0/0, t1 0.389/-0.05,
t2 0.858/0.197, t3 -0.034/0.658) plus a synthetic (2.5, 4.0), from a grid of starts X -13..310,
Y 0..350 (each start the head can reach):

- **Park:** no leg with an X change has either end behind the lane; the path ends at the spot and
  stays inside the travel limits.
- **Purge then wipe:** the purge makes no XY move. `WIPE_NOZZLE` moves Y first to `wipe_y` (240),
  forward along X-13 across the brush, then X (already -13), then four strokes 240..275. All of it
  is front-to-back.
- **Alternate feed positions:** leaving, the first leg is straight forward from Y285 to the loop's
  own lane (Y270), then right along it (behind the park lane by 10 mm, the loop's existing lane,
  left alone). Returning, the legs run along the front and straight up the left side to the spot:
  no sideways leg behind the park lane, for either position, with any of the offsets.
- **Not openACE's moves:** the return from the wipe (it ends at X-13 Y275, behind the lane) to the
  print is the slicer's next travel move, or the vendor `RESUME` after a pause. Either can be a
  diagonal behind the lane when the print is at the back of the bed. This was already true with the
  Y80 spot, because the wipe always ended at Y275. openACE does not issue that move.
- **Not guarded:** validation checks only the travel limits. A spot set behind the lane far from
  X-13 (e.g. under a dock) is still reached by "sideways in front of the lane, then straight back".
  The rule keeps the sideways part out of the dock zone; it cannot know what is behind the lane.
