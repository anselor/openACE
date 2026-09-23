# D10 supervised qualification resume — APPROVED by Claude 2026-09-18 (Codex proposal); implementation is separate work

No D10 runtime changes belong to the post-print branch. A temperature refusal between pair halves
happens AFTER an ACE push. Repeating pair from positioned would repeat that push.

## Proposed contract

1. Add a distinct `pair_pending` state only when the ACE half completed AND its stop was freshly
   confirmed, then observation-only thermal readiness refuses before any extruder submission.
   Freeze trial ID, stage/half-step IDs and integer MM as the single pending extruder half. Preserve
   attempts, cumulative bounds, reservations and unknown head state; do not refund ACE distance.
   Abort, disconnect/session/identity change, mount/park failure, barrier uncertainty, or any uncertain
   attempt retains today's stopped/recovery rules and is never resumable.
2. Expose explicit `STAGE=resume TRIAL=<n>` (no MM). Only pair_pending accepts it. Settle motion and
   re-read all existing lifecycle, motion, identity/session, topology, mounted, park and temperature
   guards. Transient thermal refusal leaves pair_pending with zero commands; other failures stop.
   Resume submits ONLY the frozen extruder half using a fresh unique submission ID, then follows the
   existing ACTION_DONE/barrier evidence contract. No heater command, repositioning or ACE feed is
   issued by resume. Successful completion becomes paired. Repeated/stale resume refuses.
3. Before either half has submitted, a thermal-only readiness refusal may leave positioned unchanged
   so pair can be retried. No general catch-all rollback of stage on errors. Make revalidation return
   typed refusal causes rather than matching human error strings.
4. Stop/abort remain available from pair_pending and use existing stop/restore bookkeeping. Stop
   discards the resume right but preserves completed ACE accounting; cleanup/resolve or abort/recover
   follows the existing rules. Recovery cannot resume. Restart loses the trial and demotes verification.
5. Status reports pending half, frozen MM, completed ACE submission, reason and allowed next commands.
   Resume is always operator-authorized; no automatic thermal retry. No temperature-band widening.

## Implementation / review gates

Coordinator tests reproduce overshoot after the confirmed ACE half, then readiness recovery and
exactly one ACE push plus one extruder move across both commands. Cover repeated thermal refusal,
wrong trial, injected MM, replay, stop/abort/recover/restart, insufficient bounds, changed identity,
print start, lost mount/park, barrier failure, timeout/shutdown and late/out-of-order events.
Full-extra tests invoke command parsing and inspect status plus reservations. Keep existing half-step
uncertainty regressions unchanged. Sync correspondence; lint and four-interpreter test gate; teammate
cross-review before merge. Hardware row: supervised overshoot refusal followed by one explicit resume,
observing that the ACE half is not repeated. No hardware action until operator approval.

Scope intentionally excludes general cleanup/assist-stage continuation: each has different irreversible
side effects. General resumable qualification is separate work.
