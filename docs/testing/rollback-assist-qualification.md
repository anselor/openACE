# ACE 2 rollback-assist qualification (not yet run on hardware)

Implementation is available for review; this document grants no qualification token. Buffer-regulated
assist has no encoded distance/time bound and no general USB-loss stopping guarantee. Existing
`assist_buffer` evidence is not reverse-assist evidence. V1 refuses rollback assist.

## First: qualify the stop contract

Record device firmware, source, transport timing and operator observations against the pending rows
in `phase3-acceptance.md`. In a supervised, physically controlled setup check immediate inlet/abort
stops near startup, follow-up delivery, post-follow-up idle samples, subsequent movement, shutdown
and USB loss. The driver initially uses a **300 ms setup guard, two distinct idle observations and
at least 200 ms quiet time**. These are qualification starting values, not proven firmware bounds.
A single idle sample or ACK is never confirmation. Status includes each unit's `motion_diagnostics`
(write time, requested direction, armed state, raw slot word and confirmation progression).

Do not record `stop_race:<unit>` until the operator accepts the stop behavior and its limits. Without
that token neither a rollback trial nor automatic rollback assist can start. A new firmware/cable or
contradictory observation requires reconsidering the qualification. The host issues immediate safety
STOP even inside the setup window; it does not wait 300 ms before stopping. Shutdown retains its
original budget and reports immediate/follow-up writes separately; written is not confirmed stopped.

## Held-strand trial

Prerequisites: printing idle, motion explicitly enabled, current mounted/parked head, qualified inlet
presence, source identity and frozen temperature, and the strand **physically held in the extruder's
gears**. An inlet signal alone cannot prove the last condition. Existing `unload_begin` reservations,
sensor quieting, temperature/mount/session checks, attempts and recovery rules apply. Do not use the
clear-inlet/hub-only entry for reverse assist.

1. Record the operator's held-strand assessment, then open the existing reverse trial with
   `OPENACE_QUALIFY STAGE=unload_begin UNIT=ace0 SLOT=0 TEMP=<qualified temperature> LIMIT=<bound> CONFIRM=1`.
   The head must already be mounted and parked; this entry does not rehome, reposition or reheat it.
2. `OPENACE_QUALIFY STAGE=rollback_begin TRIAL=<id> CONFIRM=1` arms reverse assist for observation.
   Watch held-strand idle behavior. `rollback_end`, `stop` or `abort` can disarm it, even when motion is
   disabled or a print-state guard changes. Do not leave this unbounded mode unattended.
3. `OPENACE_QUALIFY STAGE=rollback_pull TRIAL=<id> MM=1 CONFIRM=1` commands the first extruder step,
   checks its barrier and confirms assist off. Confirm actual take-up/no skipping separately.
4. Each subsequent step requires a new `rollback_begin ... CONFIRM=1`, then a `rollback_pull` no larger
   than `min(5,capture_step_mm)`. The frozen reverse LIMIT includes attempted reverse travel; it is an
   extruder-command envelope, **not** a bound on ACE assist. No forward moves or implicit paired fallback.
5. A fresh clear inlet event sends immediate ACE STOP. Completion still needs the printer barrier and
   guarded stop confirmation. Assess the downstream path/hub; `cleaned` is not proof of slot arrival.
   Use the existing bounded `unload_more`/resolve or abort/recover procedure as applicable. Never
   substitute `MOTION_DONE` for physical path clearance.

A refusal/fault/disconnect leaves uncertainty and reservations as required. Stop/abort/recover are
escape paths; reconnect never resumes assist automatically. The trial does not write tokens.
Run the pending idle, opposite-direction, abort/shutdown, USB and inlet-to-hub rows before recording
`rollback_assist:<unit>:<slot>`. Also run the several-minute **feed** assist idle row watching for 0x83;
the existing “whenever loaded” policy has not been silently changed by the external notes.

## Explicit automatic mode

After the source's tip shaping, rollback and path clearance are qualified, choose:

```ini
[openace_path ace0:0]
path_clear_mm: <measured and validated source distance>
unload_mode: rollback_assist
```

Omitting `unload_mode` preserves `pairs`. Existing tip-shaping and path-clearance tokens remain required;
reverse mode additionally needs the unit stop-race and source rollback-assist tokens. The complete
operator tip macro runs **assist off** because it contains mixed moves. Mode 3 starts only for monotonic
extruder retraction and stops before mode 1 path clearance. Any failure prevents the next source feed;
it never switches to paired retraction automatically. Per-source observed validation is still required.
