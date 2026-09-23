# Adaptive swaps through OPENACE_SELECT

The normal tool change owns the complete loop. No measurement trial or per-attempt operator command is required. Existing hardware capability qualifications remain; measurement-specific tokens are not required.

1. Reserve all candidate sources on the destination head. Freeze their wiring, identities and sessions. Park and quiet the inlet as for a normal change.
2. If A is verified loaded, run its tuned unload recipe and coordinated reverse to the inlet-clear edge. Apply a valid cached or configured clearance if available; otherwise perform the normal 900 mm ACE rollback as consecutive 150 mm commands, measuring every command, BEFORE probing B. No B probes interleave this initial rollback.
3. If source positions are unknown and the inlet is clear, advance one source with finite mode-0 commands of at most 50 mm. After every confirmed stop, read correlated motor and decoder telemetry before permitting another chunk. Healthy chunks continue on that same source. A slipped chunk (`decoder + 3 < 0.5 * motor`) is contact/obstruction evidence without claiming its location; retract that source by `adaptive_backoff_mm` and verify the reverse travel before another source may advance. An already-present inlet with unknown attribution requires recovery.
4. When B slips, retract B by the configured measured backoff, withdraw known A another 100 mm in one measured command, then retry B. During unknown-source discovery, if a second distinct source also slips after the first was backed clear, stop with a merger-contact/operator-recovery reason rather than alternate again. If the other source A reaches the inlet during discovery, immediately perform its normal long rollback before retrying B. If requested B reaches the inlet, continue normal capture and load; feed assist begins only after inlet arrival, where the buffer behavior is useful and qualified.
5. Every reverse is checked against fresh correlated encoder travel (at least 80% of command minus 3 mm; no more than command plus 3 mm). Missing, torn, wrong-session or implausible telemetry fails with an operator-facing reason. After at least one full healthy reverse chunk, a short or zero chunk with valid telemetry, confirmed stop, idle motion and slot still present ends further A retraction as a possible endpoint (park OR obstruction). Probe B once from there; further contact stops for inspection. No idle/partial sample proves parked, and slot becoming empty is a fault, never park. Obstruction location is never inferred from absent forward travel. Retry count, total travel and operation time are bounded. Safety stop/abort retains existing uncertainty reservations.
6. Only successful capture/purge/load commits the learned source clearance from the post-gear-clear reference (or inlet arrival for discovery, a conservative overestimate). Cache entries carry a route/configuration fingerprint; edits invalidate them. Failed persistence is reported separately from the physically successful load. A cached clearance is a starting estimate; the same retry loop increases it if necessary.

The ordinary direct/sensorless/ACE1 paths retain their existing behavior. Adaptive probing requires ACE2 per-move telemetry and a qualified inlet; post-arrival loading retains the existing buffer-assist qualification. No SET_FEED_CHECK changes. The printer remains unchanged until review and deployment.

Ordinary single-source ACE2 edge feeding is capped to 50 mm commands. Before another chunk, correlated telemetry must show decoder travel at least half motor travel (3 mm quantization allowance); invalid readings stop. Qualified inlet arrival remains authoritative. An 1800 s adaptive deadline, 300 submitted probe/backoff actions, 30 clearance increments, 3000 mm added clearance and 6000 mm observed forward travel bound automatic retries. These are implementation defaults, not physical precision claims.

Live correction: ACE 2 mode-2 assist restores the lane's remembered position and then holds; it does not probe resistance. Observed runs restored 36→36, 100→96, 106→102 and 116→111 mm, while a freshly fed source restored 0 mm. Discovery therefore uses finite mode-0 chunks and slip telemetry. The configured post-contact backoff is `adaptive_backoff_mm` (default 20, range 5..50); discovery no longer walks A back from the inlet in 5 mm steps. The initial rollback uses CoordinatorConfig.retract_mm (900 mm default), in measured 150 mm commands; corrections are 100 mm. The other validated phase controls are adaptive_timeout_s, adaptive_probe_s, adaptive_attempts, adaptive_corrections, adaptive_clearance_mm and adaptive_travel_mm.

## 2026-09-19 structural correction and evidence

The old implementation started clearance at zero and probed B between small A retracts. This was wrong: normal ACE rollback must precede probing B. D27 stopped correctly on reverse disagreement but did not establish successful clearance. The new flow runs the long rollback first. Live motor counts are magnitudes and decoder is signed. A full ACE slot remains present at park; empty means the strand left that sensor. There is no native park-result field in the current driver contract. Partial motion after prior healthy reverse is therefore labelled possible park or obstruction, ends further A reverse, and permits one bounded B loading attempt; a second obstruction cannot prove its location or grant loaded state. Clearance is persisted only after B really arrives and finishes loading. Cache fingerprints change with this algorithm so old zero-based entries are not reused.

## Completed-move stop confirmation retry

The driver completes its GET_FEED_INFO capture before delivering MOTION_DONE; the
coordinator's later telemetry lookup reads that captured result and does not send a
new diagnostic request. Adaptive backoff now permits one additional stop_confirm_s
window when the first stop confirmation expires after a completed move and the same
connected, fault-free session still reports the slot idle. It issues a distinct
:stop:retry and still requires the driver's correlated guarded-idle confirmation.
It never repeats the retract, accepts snapshot idle as confirmation, or clears peer
stop obligations. Abort, unfinished motion, disconnect, session changes, motion/fault
or other unresolved stops prevent retry. Two unsuccessful windows fail the selection.
