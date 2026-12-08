# RB-31: the runout tail advance belongs to the assist it replaces, and a held tail is released at re-select

Status: rev 4c (built). Rev 4c, from the code review of 3f2aa9b, settles what an error clear does to a held note (**[C-S3]**). Rev 4b fixes the R2 mechanism (**[R2b]**). Rev 4 takes in the delta review of rev 3 (5b31255): **[R1]**..**[R3]**. That review
closed X1, X4, X5, X6 and X7. Rev 2 took in the independent review of rev 1 (0347a0f, verified against ab44abd):
one blocker and four should-fix findings, marked **[B1]** and **[S1]**..**[S4]** below. Rev 3 takes in
the delta review of rev 2 (285a2ee): **[X1]**..**[X7]**. Nits from both reviews are marked **[N]**. Base: `wip/rb25conv` ab44abd (deployed as int-16). Tracker item RB-31, raised by the
RB-25C rev 10b code review. This commit is design only; no code changes.

**Pending owner confirmation:** the held-tail release in §B. It is one tracked push of
`TAIL_WORST_MM`: a placeholder of 90 mm, never more than 100 mm, taking about 2 s. It happens only
right before the head extrudes again, never just because a print paused. `TAIL_WORST_MM` is a
dev-time measurement, shipped as the default.

## The rule

A. The 100 mm tail advance is how the driver answers **the unit itself letting go** of a spent
   spool's tail while openACE's assist is still on. It is sent only in that situation, under the
   assist's own operation token. If openACE acts on the slot first, the watch ends without
   advancing: a stop of any kind, a new move openACE starts, a disconnect, or a session change.

B. **[B1]** If openACE **stopped the slot while the unit was still feeding it**, the tail can be left
   gripped in the unit's gears. The driver notes this for the session. The next time the print
   selects that head while the head runs on its tail (a tool change back to it, or RESUME), the
   coordinator first asks whether a tail is held (`holds_tail`). Only if one is, it asks the unit
   to release it. On an ACE 2 that is one **tracked** `feed_regardless` of the worst-case length,
   then waited for and stop-confirmed like OPENACE_UNIT_FEED. The push happens only
   right before this head extrudes: the print's selection of the head, RESUME's re-selection, or a
   screen Extrude. openACE never pushes just because a print paused.

The stop engine, `_busy_reason`, captures and telemetry do not change.

## The failure as traced

### The pieces

- **Arming.** The slot that feeds a printing head reads empty, which raises `SLOT_REMOVED`.
  `_on_buffer_event` (`openace/coordinator/assist.py:376`, branch at :388) then calls `_spool_spent` (:350),
  which calls `unit.watch_spent_slot(slot)` once per owner (:363). The driver stores one dict,
  `_tail_watch = {slot, until: now+300 s, seen, engaged, advanced}` (`openace/drivers/runtime.py:924-935`),
  and polls at 0.5 s while it is set (:597).
- **Firing.** `_apply_status` calls `_observe_tail(status)` **first** (`runtime.py:984`), before the
  sample is normalised and before any slot is settled (:986-1002). `_observe_tail` (:937-959)
  reads the raw `slot_status` and `feed_assist_count`. It sets `engaged` while the count is
  non-zero or the word is `assisting`/`feeding`. On the first sample after that with neither, it
  calls `feed_emptied(slot, 100, "tail-advance:<slot>:<seq>")` once (:957-959).
- **The advance is untracked.** `feed_emptied` (:961-979) calls `session.send("feed_filament", ...)`
  directly: no `_moves` record, no `_track_start`, no `parent_op`, and no `_busy_reason` check.
- **How motion is judged.** `_settle_move` (:1004-1017): if `_moves` has no record for the slot (and
  there is no capture), it calls `_watch_stopped(slot, entry)` (`openace/drivers/stop_engine.py:554-573`).
  That function treats any `moving` or `error` sample as unexpected motion when `_recent_stops[slot]`
  holds a stop confirmed in this session. `_recent_stops[slot]` is set only when a stop is confirmed
  (`stop_engine.py:546`). The only thing that creates a stop record is `stop()` (:227-265, record at :244).
  The record is cleared only by `_track_start` (:377-381) or a new session (`_reset_stop_session`, :328).
- **Unexpected motion.** `_watch_stopped` adds the slot to `_unexpected_motion`, sets `_fault`, sends
  `stop(slot, <stop_op>:unexpected)` and emits `MOTION_FAULT{unexpected_motion: True}` under the
  confirmed stop's op id (:563-573). After that, `_busy_reason` refuses motion on the slot, and on
  the whole unit with `concurrent_slots` off (`runtime.py:759`). The coordinator
  (`openace/coordinator/recovery.py:256-284`) then:
  - adopts a hold `unexpected:<unit>:<slot>`;
  - marks the head's record uncertain with `moved=True` (:275-277);
  - calls `request_abort` (:282), which aborts **whatever operation is running**;
  - calls `assist_fault`, which on the binding requests a pause of a running print
    (`klipper/extras/openace.py:6930-6956`).

### Why a runout with no openACE stop is safe today

The case verified on hardware on 2026-11-27 (d90cce6):

1. The print's buffer assist on the slot is live. Its `_move` record (kind `assisting`, deadline
   `inf`, `runtime.py:553`) was started through `_track_start`, which cleared `_recent_stops[slot]`.
2. The slot reads empty, the watch arms, and the unit keeps assisting.
3. The unit lets go (count 0, `ready`), and `_observe_tail` sends the advance.
4. The advance's `feeding` samples land under the still-live assist record. Buffer assist never
   completes on idle (:1031-1036), so `_watch_stopped` is never called. If the unit had ended the
   assist with an error state, the record would be dropped (:1022-1028; the coordinator ignores
   that for a spent owner, `assist.py:403-409`). Even then `_recent_stops[slot]` is empty, and
   `_watch_stopped` returns at its first line.

### [B1] The common path: openACE stops the spent slot before the unit lets go

The watch cannot tell **the unit letting go** from **openACE stopping the assist**. Both end in
`feed_assist_count == 0` and `ready`. After the slot reads empty, the following paths stop the
spent slot while the unit is still assisting. The first is the common one.

- **Any tool change.** `_prepare_buffer_selection` (`assist.py:743-756`, called from
  `openace/coordinator/select.py:1208` on every selection) stops **every other** buffer owner
  (`_stop_buffer(head)`, :754). On a multi-head print, the next tool change after a runout
  usually comes within the ~80 mm between the slot emptying and the unit letting go. So this is
  the **usual** case, not a rare one.
- **Any PAUSE of the print**: `pause_print` (`openace.py:7033`), then `_pause_print_for_fault`
  (:7129), then `stop_buffers(...)` (:7148) on the print's own assist (`pause_assist_ids`,
  `assist.py:609-618`). Sources: the person, the vendor tangle switch, another head's fault, a
  WM+ M600 pause. **[N]** On a head-sensor runout this is also the path that stops the assist.
  The pause's `stop_buffers` runs **before** `_runout_after_pause` (:7047) calls `purge_runout_tail` (:7070),
  so by the time `purge_runout_tail` (`select.py:965`, :986-987) runs, it normally finds no owner left.
- **A swap that unloads that head**: `_stop_buffer(old.head)` (`openace/coordinator/unload.py:535, 704, 946, 1109`).
- `OPENACE_ASSIST_OFF` (`assist_off`, `assist.py:530`), and recovery (`recovery.py:187, 404`).

Each of these goes through `_stop_buffer` (`assist.py:496-528`) and reaches
`unit.assist(slot, False, ...)`, then `stop(slot, ...)`. There are two orderings. Which one happens
depends on when the unit zeroes `feed_assist_count` after a stop, and that has not been observed:
`docs/reference/ace-hardware-observed.md:151` says the counters' reset scope is unestablished, and
the emulator's counter only ever increments (`tests/emulator/ace2_device.py:235, 287`).

**Ordering B: the stop is confirmed first, then the count drops** (the RB-25C reviewer's case):

| # | Event | Code |
|---|---|---|
| 1 | assist live, slot reads empty, watch armed, `engaged = True` | `assist.py:363`, `runtime.py:954-956` |
| 2 | a tool change (or a pause or swap) stops the assist: `stop(slot, "<owner>-off")` | `assist.py:754`, `stop_engine.py:227` |
| 3 | two idle samples ≥200 ms apart after the ack, count still > 0: stop confirmed, `_moves[slot]` popped, `_recent_stops[slot]` set | `stop_engine.py:529-552`, `:301-319` |
| 4 | next sample, count 0, `ready`: `_observe_tail` sends the untracked 100 mm feed | `runtime.py:957-959` |
| 5 | next sample, `feeding`: no record in `_moves`, `_watch_stopped` runs → unexpected motion | `runtime.py:1013-1017`, `stop_engine.py:556-573` |
| 6 | `stop(slot, "<stop_op>:unexpected")` cuts the advance short (on int-15 the UNIT_FEED version moved 7-27 of 300 mm); `MOTION_FAULT{unexpected_motion}` | `stop_engine.py:570-573` |
| 7 | coordinator: hold, head record uncertain, `request_abort`, which on ab44abd **aborts the tool change itself** (the selection that issued step 2 is the running operation), then `assist_fault` pauses the print | `recovery.py:256-284` |

**Ordering A: the count drops at the stop, before it is confirmed.** Because `_observe_tail`
runs before `_settle_move` in the same sample, the advance goes out while `_stops[slot]` is
pending. The pending stop's idle samples see `feeding`, so the quiet interval restarts
(`stop_engine.py:534-537`). After that, one of two things happens:

- the ACE 2's duplicate stop (`DelayedDuplicateStops.service`, `stop_engine.py:74-100`) is written
  after the advance and cuts it short, with nothing reported;
- the duplicate stop was written before, and the push runs its full 100 mm (about 2 s at the
  default 50 mm/s, `runtime.py:91`).

There is no fault, but openACE has started motion on a slot it is in the middle of stopping. In a
pause, that pushes into a head that is not extruding. In a swap, the push lands next to the unload's
pull-back on the same slot.

**The tail stays gripped in both orderings, and in any correct fix of them.** After an openACE stop
inside the window, the tail is still in the unit's gears, because an idle ACE 2 grips its filament
(`assist.py:79`). Re-selecting that head (the print's next tool change back, or RESUME) finds the
head on its tail: `_on_tail` is true (`assist.py:54-71`), so `_start_buffer` returns "" with no
assist (:426-427). The head then pulls against the gripping unit, and the vendor tangle switch
pauses the print. That is the 2026-11-27 failure the advance exists to prevent. Ending the watch
without a release would therefore turn the common tool-change case into a tangle pause.

**A queued advance cannot be cancelled.** The advance has no `parent_op`, so neither
`_stop_runtime_prepare`'s `cancel_operation(move.op_id)` (`runtime.py:518`) nor the coordinator's
`cancel_pending(owner_id)` (`assist.py:516`, `runtime.py:641`) can cancel it while it is still unwritten.

### How likely, in a real runout

- **Single-head print, no pause in the window:** not affected (the 2026-11-27 path).
- **Multi-head print:** the next tool change stops the spent head's assist. If that falls in the
  ~80 mm window (tens of seconds of extrusion), the race happens, and on the return to that head
  the tail is held. This is likely, not rare.
- **Pause in the window:** rare, but real.
- **Consequences on ab44abd:** never a cancelled print. Ordering B aborts the tool change and
  pauses with a recovery hold and an uncertain head record. Ordering A pushes unasked-for motion
  into a stopping slot. In both, the held tail makes the next pull on that head a tangle pause.

## Options considered

**1. Make the advance a tracked move** (the UNIT_FEED fix pattern, a0c633d/bd80b89). Rejected
**for the advance**:

- In the normal case the assist record is still in `_moves` (deadline `inf`, `runtime.py:553`;
  it never completes, :1031-1036). `_busy_reason` therefore returns "slot N is already moving"
  (:764), and the advance would never be sent.
- Getting past that means a confirmed stop in the middle of a print, followed by a capture that
  blocks the unit (:757). The acceptance forbids changing busy and capture behaviour.

**[B1]** It is the right tool for the **release** (§B), though: there, the assist is already gone,
so the slot has no `_moves` record and a tracked `feed_regardless` is admissible.

**2. An expected-motion window in `_watch_stopped`.** Rejected:

- It covers ordering B only.
- It is a timing guess, and it masks real unexpected motion in the one check that exists for it.
- It leaves the advance firing after openACE's own stop, and it does nothing about the held tail.

**3. Move the advance into the coordinator.** Rejected for the advance: noticing that the unit
let go is ACE behaviour, so it stays in the driver. The **release** goes through one contract
method. The coordinator decides *when* (re-select of a head on its tail). The driver decides
*whether* anything is held and *how* to release it.

**4. Push the held tail during the pause, right after the stop.** Rejected: up to ~80 mm of push
into a head that is not extruding, at 50 mm/s, into a tube and hub whose tolerance is unknown.

**5. Leave it.** Rejected: B1.

## The design

### A. The advance (driver, `openace/drivers/runtime.py`)

**A1. Arming records the assist and the session.** `watch_spent_slot(slot)` also stores:

- `token`: `parent_of(op_id)` of the slot's live `_moves` record when that record is `assisting`,
  otherwise `None`;
- `session`: the driver's own `_session_id` (`runtime.py:684-690`). **[N]** This is used everywhere
  in this design, never the transport's live counter (`self.session.session`), which moves before
  the driver has been told about the new session.

**[N]** There is one `_tail_watch` dict per unit, so a second `watch_spent_slot` overwrites the
first. That is kept. With `concurrent_slots` off (the default, `runtime.py:88`), `assist()` admits
only one live assist record per unit (`_busy_reason`), so only one slot can be spent under a live
assist at a time. Before overwriting, arming calls `_end_tail_watch(old, "another slot ran out",
held=False)` (A2), so the first slot's state is not silently lost. **[N]** It passes `held=False`
because the first slot was not stopped by openACE.

**A2. Any openACE action on the slot ends the watch.** A new private `_end_tail_watch(slot, why,
held)` does the following when the watch is on `slot`:

- sets `_tail_watch = None`;
- cancels an advance that was sent but not yet answered (`session.cancel_operation(advance_op)`),
  which is a no-op once the advance is written (see A4 for that case);
- **[S1, N]** when the tail was not advanced, logs one INFO line that names the slot by its label
  from the host's `slot_text` (for example "A2"), never `ace0:1`: `"openace: the watch on A2 ended
  (<why>) before the unit let go; the tail was not advanced"`. `<why>` is one of "stopped by
  openACE", "openACE moved the slot", "disconnected", "session changed" or "another slot ran out";
- **[B1, X4]** when `held` is true and the advance is **not known done**, records the slot in
  `_held_tails` (B1). Nothing is read from the unit here **[R1]**: a `get_feed_info` request
  inside `_stop_runtime_prepare` would overlap the priority stop, and the ACE drops overlapping
  requests. "Known done" means a known-idle sample
  arrived after the advance's ack poll. So the slot counts as held if any of these is true:
  - no advance was sent;
  - the advance was cancelled (`cancel_operation(...) > 0`);
  - the advance was still unanswered;
  - the advance was acknowledged but cut short. This includes S2's case, where a stop lands in its
    300 ms setup window.

  If the tail was in fact free, releasing it only spins the feeder (`runtime.py:919-922`).

  **[N]** "Known done" carries the same post-ack setup-window risk the driver already accepts for
  every tracked move (`_settle_move`, :1039-1042). A `ready` sample after the ack could come
  before an ACE 2 start that is still inside its setup window. At worst, the tail is then noted as
  not held when it is. The tangle switch and RESUME stay the backstop.

It is called from four places:

| Call site | `held` |
|---|---|
| `_stop_runtime_prepare(slot)` (`runtime.py:506`), before its `_usable` check | True: openACE stopped the slot while the unit was still feeding it |
| `_move` (:706), `assist(on=True)` (:530) and `_clear_error` (:460), where each installs its `_moves[slot]` record | False: openACE is moving the slot itself, for example an unload's pull-back |
| **[S3]** `on_connection` (:661-703): the disconnect branch and the connected branch, for any watch whose `session` is not the new session | False |
| `_observe_tail`, at its top, when `watch["session"] != self._session_id` | False |

`_stop_runtime_prepare` covers every stop, including the tool-change stop of B1. **[S3]** While
the unit is disconnected, `stop()` returns at `_usable` (`stop_engine.py:232-234`) before reaching
it. The two session call sites cover that, and they also cover `_reset_stop_session` clearing
`_recent_stops` (:328), which would otherwise leave a watch armed against a session whose stops
are forgotten.

This is the whole fix for the race. `_recent_stops[slot]` comes only from a `stop()`
(`stop_engine.py:244, 546`). After arming, every such stop has already ended the watch, so the
advance can meet neither a confirmed stop (`_watch_stopped`) nor a pending one (`_stop_sample`).
A new move ends the watch too, so the advance never lands inside an unload's pull-back.

**A3. A check when the advance is sent.**

- **[N]** The advance is sent only when `profile.feeds_unflagged` (`runtime.py:420`). Without it,
  the watch only logs, as today.
- If the slot has a stop record, a stop obligation or unexpected motion, or `_recent_stops[slot]`
  is set for this session, the watch ends via A2 with `held=True`. This is state that existed
  before arming.
- **[N]** With `concurrent_slots` off, if **another** slot of the unit has a stop record, a stop
  obligation, unexpected motion, a `_moves` record or a capture, the sample is skipped and the
  watch stays armed. This is the same unit-wide rule `_busy_reason` applies (:765-768 and the
  following lines), applied to this one untracked command. `_busy_reason` itself is not changed.

**A4. The advance goes out under the assist's token, and its start is recorded.**

- `feed_emptied` becomes the private `_send_tail_advance(slot)`. The op id is
  `"<token>:tail-advance"`, with `parent_op=<token>` from `parent_of` (`runtime.py:629-639`), so the
  coordinator's `cancel_pending(owner_id)` and `request_abort` also drop it while it is unwritten.
  With no token, the op id is `"tail-advance:<slot>:<seq>"`.
- **[S2]** When `send` accepts it, the driver calls `_track_start(slot, accepted)`
  (`stop_engine.py:377-381`). That makes the advance's handle the slot's `_last_start`, retained
  for delivery like any start; the `_recent_stops` pop inside it is already a no-op by A3.

  Why S2 needs this: once the advance is written, `cancel_operation` cannot stop it
  (`openace/transport/session.py:521-541`). Without the call, `_last_start[slot]` is still the
  assist's handle, written long ago. A stop issued in the same poll (a tool change) would get
  `_guard_due` (`stop_engine.py:386-394`) = `created`. Its ACE 2 duplicate stop would then go out at
  once, inside the advance's 300 ms setup window (`SETUP_GUARD_S`), where the ACE 2 ignores stops.
  With the advance recorded as the start, the duplicate stop waits until the advance's write time
  plus 300 ms. The stop engine is not touched.
- The watch then sets `advanced = True`. It stays armed until the advance is **known done**: a
  known-idle sample after the poll at which its reply arrived (recorded by the reply callback), the same
  test `_settle_move` uses for tracked moves (:1037-1042). Until then,
  a stop can still cancel the advance, and is noted as held by X4. Once the advance is done, the
  watch ends silently.

**A5. The unit contract loses `feed_emptied`.** Core never calls it: its only caller is
`_observe_tail`, since UNIT_FEED moved to `feed_regardless` in bd80b89. It is removed from:

- `FilamentUnit` (`openace/interfaces/filament_unit.py:60-63`);
- `tests/emulator/unit_sim.py:350-352`;
- **[N]** the `feed_regardless` docstring (`runtime.py:422-425`), which names it.

The row in `docs/design/2026-11-28-unit-driver-interface-review.md:61` gets a "removed by RB-31"
note. **[N]** The `watch_spent_slot` docstring (`filament_unit.py:71-74`) is updated: the unit
watches for **its own** release of the tail, and any stop or move openACE makes on the slot ends
the watch.

### B. The held-tail release **[B1]** (pending owner confirmation)

**B1. The driver's note.** `_held_tails: Dict[int, HeldTail]` records each slot that openACE
stopped while the unit was still feeding a spent spool. Each `HeldTail` carries:

- `session`: the driver's `_session_id`;
- `done`: the release's `MOTION_DONE` has been seen and its stop is still to be confirmed (R2b).

The note is set only by A2 with `held=True`: the stop path, A3's case where the stop came before
arming, and **[X4]** a stop that lands before the advance is known to be done.

**[X3]** The note is dropped only when one of these happens:

- **[R2, R2b]** a release ends in `MOTION_DONE` for its commanded length, **and** a stop on the
  slot is then confirmed. The mechanism has two steps, because `_settle_move` pops the release's
  `_moves` record when it completes (`runtime.py:1043`). The coordinator's confirming stop then
  finds no record (`runtime.py:513, 523`), and `stop.origin` is None (`stop_engine.py:236-239`).
  1. On the tagged release's `MOTION_DONE` in `_settle_move`, the driver sets `done = True` on
     that slot's `HeldTail`.
  2. When a stop on a slot whose note is `done` is **confirmed**, the note is dropped. The runtime's
     `_settle_move` notes the stop record before it calls `_settle_stop`. If that record has gone
     afterwards, the stop was confirmed: `_settle_stop` removes it only on confirmation, and every
     other end of a stop is a MOTION_FAULT, which clears `done`. (As built, there is no separate
     verdict check; it would be redundant with that.)

  Any fault on the slot, any unconfirmed stop (a fault or expiry verdict), a second release, and an
  error clear on the slot all clear `done`. The stop engine is unchanged. Decoder travel is **not** used: the slot encoder
  is blind once the end is past it;
- the slot reads present again (a new spool);
- **[C-S3]** an unload or another takeover move is installed on the slot: the pull-back, or a
  person's `OPENACE_UNIT_FEED`. An **error clear does not drop the note.** `_clear_error`'s 1 mm
  unwind ends the watch, but it does not free a gripped tail, and recovery's step 0
  (`recovery.py:381-386`) would otherwise forget the hold. The clear does reset `done`;
- the session changes or the unit disconnects (`on_connection`).

What does **not** drop the note:

- a release that `send()` refused;
- a release that faulted;
- a release whose stop was not confirmed.

In those cases the note stays, so the next selection of that head releases again. The note is session-scoped
because after a reconnect openACE cannot say what the unit did with the slot. In that rare case the
tangle switch stays as the fallback, as today.

**B2. The release length [R1].** Every release asks for `TAIL_WORST_MM`, capped at
`TAIL_ADVANCE_MM` = 100.

| Constant | Meaning | Value |
|---|---|---|
| `TAIL_WORST_MM` | the stop lands the instant the slot reads empty: the whole distance from the slot sensor to past the gear exit | placeholder **90 mm** (about 80 mm to let-go was observed on 2026-11-27, plus clearance), measured once in walk 3; capped at 100 |

**The length, stated plainly:** about **90 mm**, never more than **100 mm**, at the default
50 mm/s, so about 2 s, on every release.

Why one worst-case length rather than one sized from the unit's counters (the rev 3 design,
withdrawn):

- Under a `REGULATED_PULL` assist, the feed counters are burst-local (`openace/drivers/telemetry.py:210-213`;
  `docs/reference/ace-hardware-observed.md:184`). `_probe_counters_qualified` qualifies only
  `UNLOADED_PROBE`, so there is no qualified evidence for how far the strand moved.
- An over-count gives a short release. The tail stays held, the tangle switch pauses, and the next
  short release repeats it, every RESUME.
- A `get_feed_info` read in `_stop_runtime_prepare` overlaps the priority stop, and the ACE drops
  overlapping requests.
- The physics makes the extra length free. Once the end leaves the gears, the feeder spins on
  nothing (`runtime.py:919-922`). Asking the worst case adds no compression beyond the real
  remaining distance. It costs about 2 s.

**B3. The contract [X1].** `FilamentUnit` gains two methods:

```python
def holds_tail(self, slot: int) -> bool:
    """Side-effect free: openACE stopped `slot` while the unit was still feeding a spent spool, in
    this session, and the tail has not been released yet. False for units without this behaviour."""

def release_held_tail(self, slot: int, timeout_s: float, op_id: str) -> OpResult:
    """Push a held tail clear: one tracked feed of the unit's worst-case tail length (completion and
    stop as `feed`). Refused (ok=False) when nothing is held, so a caller's waiter never waits on it."""
```

- **ACE (runtime).** `holds_tail` reads `_held_tails` against `_session_id`.
  `release_held_tail` returns `feed_regardless(slot, TAIL_WORST_MM, timeout_s, op_id)`:
  the tracked, empty-slot-allowed move from a0c633d, under all of `_busy_reason`'s normal admission.
  It tags the move so the completion path can apply B1.
- **Other units** (`unit_sim` by default, any non-ACE driver): `holds_tail` returns False, and
  `release_held_tail` returns `OpResult(False, op_id, UNSUPPORTED)`.

There is no `NOT_HELD` result. `motion()` (`motion_executor.py:179-211`) arms a
MOTION_DONE/MOTION_FAULT waiter before it calls `issue`. On `ok=True` it waits the full timeout for an
event, so a "nothing to do" success would stall every on-tail selection and pause the print.
Asking first, with a query that has no side effects, avoids that.

**B4. The coordinator, in this order.** `_start_buffer` gains `release_tail=False`. In its on-tail
branch (`assist.py:426-427`), when `release_tail` is true, it does the following before returning "":

1. `if not unit.holds_tail(d.slot)`: return "". No progress step, no waiter, nothing sent.
2. Show the progress step "Freeing the end of the A2 spool" (labels, never ids).
3. `self._motion(unit, d.slot, op + ":release-tail", lambda t: unit.release_held_tail(d.slot,
   timeout, t), timeout)` (`select.py:3259`). **[N]** `timeout` is `float(self.config.retract_timeout_s)`,
   as `ace_feed` uses.
4. Confirm the stop with `_adaptive_stop_completed` (`openace/coordinator/adaptive.py:569`), as
   `ace_feed` does.
5. Handle the outcome:
   - **Done, refused, or faulted with the stop confirmed:** log the result and return "". The driver keeps or drops its note by B1. The print goes on. If the tail is still
     held, the tangle switch is the backstop, and the next selection releases again.
   - **Stop not confirmed:** return the standard unconfirmed-stop text (`retry_words`). The
     selection fails, the print pauses, and RESUME retries (owner rule: pause, never cancel).

There is at most one release per selection: the branch runs once per `_start_buffer` call.

**Callers [X6, N].** Each caller passes `release_tail=True` only where this head extrudes next:

- `select.py:1300`: the no-change re-select of a head in a print. This is a tool change back to
  it, and also RESUME's selection, which runs while the print is still paused
  (`klipper/extras/openace_runtime.py:750-751`, `print_active` includes `_resuming`). Extrusion
  follows the selection.
- `assist.py:681`: `run_with_assist`, the screen's Extrude while paused. The extrude follows at
  once. **[N]** That includes a 1 mm screen jog on a held head (`klipper/extras/openace.py:4393`, and the
  purge button at :4888). The jog triggers the full release first. That is acceptable: the head is
  about to pull on the tail, and the release costs about 2 s once, after which the note is dropped.

Not `select.py:2565` (a load's purge) and not the unload paths (`unload.py:912, 1065`, the
rollback direction). In a load, the head's record is in transit for the strand being fed, so the
head is not "on its tail" of a spent slot. Passing nothing there keeps it that way explicitly.
**[N]** The same applies to `select.py:1300` reached after a `needs_change` load. There the head has
just been loaded from a present slot, so `_on_tail` is false (the slot does not read empty), and
`holds_tail` is never reached.

So the rule is: **openACE never pushes just because a print paused.** It pushes only right before
this head extrudes: a tool change to it, RESUME's re-selection, or a screen Extrude.

**B5. RB-28 Invariant S does not apply, and why [X7].** Invariant S says the slot that moved is the
source in play for the head whose record names it (`docs/design/2026-11-30-never-ask-head-contents.md:112`,
`recovery.py:269-277`). OPENACE_UNIT_FEED therefore marks the head uncertain (`adaptive.py`, `ace_feed`).

The release is exempt for these reasons:

- it pushes **the same strand** into **the same head**;
- `_on_tail` has just confirmed the head sensor reads filament and the record names this slot
  (`assist.py:54-71`);
- the strand's end only moves toward a head that already holds it.

So the record stays `loaded` from this slot, and no `mark_uncertain` call is made.

A release whose stop is not confirmed fails the selection, and `abort()` runs
(`recovery.py:166-217`). Checked against ab44abd, abort:

- pops `_head_tool[head]`, the purge provenance, as it does for every aborted selection of the head;
- does not touch `loaded`;
- calls `_record_stranded_fed(head)`, which returns at once unless the record is in transit
  (`slot_distances.py:1287-1290`). An on-tail record is `loaded`, not moving, so no stranded-fed
  record is created.

Test 17 asserts this.

**B6. User-facing text.** One new progress step, "Freeing the end of the A2 spool", shown only after
`holds_tail` returned true. Log lines use labels.

### What does not change

- `_watch_stopped`, `_stop_sample`, `_settle_stop`, `_guard_due`, the stop strategies, `_busy_reason`.
- Captures, telemetry and `next_poll_interval`.
- `_spool_spent`, `purge_runout_tail`, `_stop_buffer`, `_prepare_buffer_selection`, the pause path,
  and the load and unload paths.

## Tests (written first; marked ones fail on ab44abd)

### Driver: `tests/drivers/test_tail_watch.py`, rewritten onto the ACE 2 pty rig

The tests use the `rig` fixture and `Rig` from `tests/drivers/test_ace2_driver.py`, with
`Ace2Config(assist_mode=ASSIST_BUFFER)`. The current stub test (`object.__new__`, with a `send` that
takes no `parent_op`) cannot exercise the stop engine. It is replaced, and its assertions move into
test 3.

**[S4, X5] Determinism.** These tests never call `Rig.run`, which polls the real emulator
(`test_ace2_driver.py:40-50`). The emulator's `feed_assist_count` only increments
(`ace2_device.py:235, 287`), so a real poll would contradict the injected count. Instead:

- **One injectable clock.** `Rig(clock=None)` gains a clock. When one is given, it is passed as
  `SerialSession(..., now=clock)` (`session.py:331-346`; the session stamps `delivery_time` from it,
  :558), and the same callable is assigned to `driver._now`. `_guard_due` (`stop_engine.py:386-394`)
  then compares the session's write time and the driver's time on one clock. Existing tests pass no
  clock and are unchanged.
- Acks and replies are delivered with `r.marshal.drain()`, which runs queued callbacks and does not
  poll. Tests call `drain()` **before** reading `delivery_time` or `r.device.moves`.
- Status is injected with `r.driver._apply_status(sample, poll_id=r.driver._poll + n)`, as
  `test_a_feed_regardless_of_the_flag_is_tracked_motion_not_motion_after_a_stop` (`test_ace2_driver.py:888`)
  does.
- `r.driver.service_stops()` is called explicitly wherever `poll()` would (`runtime.py:608`).

The emulator refuses a feed on an empty slot (`ace2_device.py:214-215`), but it records the feed in
`moves`, so "was it sent" is observable.

The cases:

1. **Ordering B (fails on ab44abd).**
   - Setup: start a buffer assist `"own:start"` (drain until `ASSIST_READY`), then
     `r.device.remove(0)` and `watch_spent_slot(0)`. Inject `assisting`/count 1. Then
     `stop(0, "own:off")`, and confirm it with injected `ready`/count-1 samples on the clock until
     `MOTION_STOPPED`. Then inject `ready`/0, then `feeding`.
   - Expected: no `feed_filament` for slot 0 after the stop; no `MOTION_FAULT{unexpected_motion}`;
     `0 not in _unexpected_motion`; `snapshot().fault is None`; the watch has ended; `holds_tail(0)`
     is true; and the log line reads "the watch on A1 ended (stopped by openACE) before the unit let
     go; the tail was not advanced".
2. **Ordering A (fails on ab44abd).** As in 1, but `ready`/0 is injected while the stop is still
   pending. Expected: no advance; the stop confirms from the following samples; no fault;
   `holds_tail(0)` is true.
3. **Normal runout: one advance, under the token, and no false log [S1].**
   - Inject `assisting`/1, `ready`/1, then `ready`/0. Expected: exactly one `(0, 100, feed, 50)` on
     the wire, with op id `"own:tail-advance"` and `parent_op == "own"` (spy on `session.send`). A
     further `ready`/0 sends nothing.
   - Then inject `feeding`, then `ready` after the ack (the advance is done). Expected: no fault,
     and the assist record stays.
   - Then `stop(0, "own:off")`, as the head-sensor pause would. Expected: the "not advanced" line is
     **absent**, and `holds_tail(0)` is false.
   - Finally, a spool insert ends any watch.
4. **The unit ends the assist with an error, then lets go.** Inject `assist_error` (the record is
   dropped and the fault goes to `own:start`, as today), then `ready`/0. Expected: the advance is
   sent, and its `feeding` samples raise nothing.
5. **A stop cancels a queued advance and notes the tail held [X4].**
   - Hold the writer as `test_stop_cancels_the_superseded_moves_unsent_requests`
     (`test_ace2_driver.py:528`) does, then stop. Expected: `cancel_operation` is called for the
     advance (spy) and returns > 0; the advance is not on the wire; and `holds_tail(0)` is true.
   - Separately, `cancel_pending("own")` drops a queued advance.
   - Separately, a stop after the advance was acked but before a post-ack `ready` sample (the
     advance is not known done) also gives `holds_tail(0)` true.
6. **[S2, X4] A stop in the same poll waits out the advance's setup window, and notes it held.**
   - The advance is written at clock time T. `drain()`, then assert
     `session.delivery_time(_last_start[0]) == T` and that `_last_start[0]` is the advance's handle.
   - `stop(0, "own:off")` at T + 0.1. Run `service_stops()` at T + 0.1, T + 0.29 and T + 0.31.
   - Expected: the duplicate stop is **not** sent before T + 0.3; it is sent at T + 0.31; and
     `holds_tail(0)` is true, because the advance was cut short in its setup window. (On ab44abd the
     duplicate is due at once.)
7. **Another slot's activity defers; it does not end the watch.** `concurrent_slots` is off. The
   test is parametrised over slot 1 having a pending stop, a stop obligation, a `_moves` record, or
   a capture when `ready`/0 arrives on slot 0. Expected: no advance, and the watch is still armed.
   Once slot 1 is clear, the next `ready`/0 sends the advance once.
8. **A later move on the slot ends the watch without noting it held.** After arming, run
   `feed_regardless(0, ...)` with no stop in between, and separately `_clear_error`. Expected: no
   advance during or after the move, and `holds_tail(0)` is false.
9. **[S3] Reconnect.** Arm, then deliver a disconnect and a new session through `on_connection`.
   Expected: the watch has ended, nothing is held, and a `ready`/0 on the new session sends nothing.
   Also: a watch armed under an older `_session_id` ends at the next `_observe_tail`.
10. **[N] Overwrite and no `feeds_unflagged`.**
    - A second `watch_spent_slot(1)` ends slot 0's watch with `held=False` (no note), with the log
      line "(another slot ran out)".
    - With a profile without `feeds_unflagged`, `ready`/0 logs and sends nothing.
11. **The release [R1, R2].**
    - With a held note, `release_held_tail(0, timeout, "sel:release-tail")` installs a tracked
      `feeding` record of `TAIL_WORST_MM` with `parent_op == "sel"`.
    - No `get_feed_info` is sent at arming, or when the watch ends held (spy on `session.send`).
    - **[R2b]** `MOTION_DONE` sets `done`; the record is popped. A following
      `stop(0, "sel:release-tail:stop")`, confirmed by idle samples, drops the note, even though the
      stop's `origin` is None.
    - `MOTION_DONE` followed by an unconfirmed stop (the ack fails, or the stop expires) keeps the
      note and clears `done`.
    - `MOTION_DONE`, then a second release, clears `done`.
    - **[C-S3]** A non-release tracked move (an unload, a person's feed) drops the note entirely.
      An error clear keeps the note.
    - A stop that is still confirming keeps the note.
    - A fault keeps it.
    - A refused send keeps it.
    - `holds_tail` is false for a note from an older session, and false once the slot reads present.
    - With nothing held, `release_held_tail` returns ok=False and nothing goes on the wire.
12. **Unchanged (existing tests, untouched):**
    - `tests/drivers/test_stop_race.py`;
    - the busy and serialisation tests in `test_ace2_driver.py` (:259, :269, :334, :499);
    - the capture tests in `tests/drivers/test_motion_telemetry.py`;
    - `test_a_feed_regardless_of_the_flag_is_tracked_motion_not_motion_after_a_stop`.
13. **Contract.** The interface and no-private-reach checks pass. `grep -rn feed_emptied openace
    klipper tests` is empty (A5 also removes the docstring mention).

### Coordinator: `tests/coordinator/test_runout_tail.py`

`unit_sim` gains:

- `holds_tail(slot)`, which returns a test-controlled flag (`hold_tail(slot)`);
- `release_held_tail`, which records `("release_held_tail", slot)` and refuses when nothing is held.
  When something is held, it runs a tracked feed through the sim's normal move path.

14. **[B1] Tool change inside the window (fails on ab44abd: no release exists).**
    - Setup: select tool 0 (head h0) with buffer assist, then `unit.remove(0)` (spent;
      `watch_spent_slot` called). Select a tool on another head, and assert that h0's assist was
      stopped by `_prepare_buffer_selection`. Then `unit.hold_tail(0)`, and select tool 0 again
      with `print_active`.
    - Expected: `_on_tail` is true; the progress step is shown; `release_held_tail` is called once,
      and its feed completes before the selection returns, with the stop confirmed; no assist is
      started on slot 0; the selection is ok; and the head record is unchanged (loaded from slot 0,
      not uncertain; B5).
15. **[X1] Nothing held: no waiter, no stall.** As in 14 without `hold_tail`, with the sim set to
    deliver motion events **asynchronously** (on the next scheduler turn, not inside the call), so
    a wrongly armed waiter would wait its full timeout.
    - Expected: `holds_tail` is called; `motion_executor.motion` is **not** called (spy); there is no
      release progress step and no move; the selection is ok.
    - Elapsed scheduler time is well under `retract_timeout_s`.
16. **[X6] RESUME and screen Extrude.**
    - Extend `test_a_pause_while_printing_on_the_tail_can_be_resumed`: `hold_tail(0)` is set before
      the pause. Expected: no move is recorded between the pause and the RESUME call (no push just
      because the print paused); RESUME's re-selection releases once; the selection is ok.
    - `run_with_assist` on that head with a held tail releases once, before the extrude macro.
    - A load's purge (`select.py:2565` path) with a held flag set never calls `holds_tail`.
17. **[X7] The release's stop is not confirmed.** Expected:
    - the selection fails with the unconfirmed-stop text;
    - `abort()` runs, and the head record is still `loaded` from slot 0, not uncertain and not
      in transit;
    - `loaded.set_fed` is not called (spy): no stranded-fed record;
    - `holds_tail(0)` is still true;
    - Resume releases again.

    A **refused** release returns "", the selection continues, and the note is kept.
18. The existing tests in this file pass unchanged.

## Acceptance

- A runout during a dry-run print advances the tail without an unexpected-motion stop.
- **[B1]** A tool change inside the window, followed by a return to that head, releases the held
  tail and continues with no tangle pause. This depends on the owner confirming §B.
- No change to busy or capture behaviour: tests 12 are unchanged, `_busy_reason` and telemetry are
  untouched, and the release goes through normal admission.
- Full gate green.

### Hardware walk (after review and build, not part of this commit)

Physical steps for the owner, batched. I read the logs.

1. **Single-head dry-run runout:** let a spool run out, or cut it between the spool and the ACE
   slot. In `klippy.log`, expect:
   - "emptied slot", then the assist count lines;
   - one "100 mm feed on slot ... regardless of its filament flag", with a success reply;
   - **[N]** the slot then reads `ready`, not an `*_error` (`runtime.py:463-472`: an error would
     need clearing);
   - no "motion/error observed after confirmed stop", and no "not advanced" line;
   - the head-sensor runout purge and pause, as on 2026-11-27.
2. **[B1] Tool change inside the window:** a two-head dry-run print with a tool change soon after
   head A's slot empties. Expect:
   - "the watch on A<n> ended (stopped by openACE) before the unit let go";
   - no unexpected-motion fault;
   - the tool change completes;
   - on the change back to head A: "Freeing the end of the A<n> spool", then the stop confirmed, then printing with no tangle pause, and the slot reads `ready`.
3. **[R3] Measuring `TAIL_WORST_MM`** (once, with the owner, **outside a print**). Not with
   `OPENACE_UNIT_FEED` on a paused print's head: `ace_feed` marks that head uncertain
   (`moved=True`). Instead:
   - With no print, cut a strand and park its end exactly at the slot sensor: feed it in by hand
     until the slot reads present, then back it off until the slot reads empty. This is the moment
     the stop is worst.
   - Push it with `OPENACE_UNIT_FEED` in 10 mm steps until the end has cleared the gears: the
     strand moves freely by hand from the outlet side.
   - Ship the total plus 10 mm as `TAIL_WORST_MM`, capped at 100.
4. **[X6] Look at the part at the RESUME position:** check for a blob after the release on
   RESUME. The release pushes into the tube against the extruder; it must not reach the nozzle.

Report the purges.

## Open questions for the owner

1. **Confirm §B.** When the print is about to extrude on a head whose tail openACE left held,
   openACE makes one push of a held tail of the worst-case length: about 90 mm, never over 100 mm,
   about 2 s. That happens at a tool change back to it,
   at RESUME's re-selection, or at a screen Extrude, and never just because the print paused.
   Is that acceptable on the ZR-Ultra's tube and hub? The alternative is to leave the held tail to
   the tangle switch and `OPENACE_UNIT_FEED`. B1 shows that would make the usual multi-head runout
   pause.
2. **Walk 3 measures the worst case once with you, outside a print,** and the result ships as the
   default `TAIL_WORST_MM`.
