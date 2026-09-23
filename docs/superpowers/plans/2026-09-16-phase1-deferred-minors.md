# Phase 1 deferred minors (triaged by the final review as safe to defer to phase 2)

Source: SDD ledger for docs/superpowers/plans/2026-09-15-openace-phase1-core.md, 2026-09-16.

- Task 2: minor (deferred): unused `Set` import in openace/model/topology.py:3; has_destination() rebuilds the destinations list per call.
- Task 3: minor (deferred): max_sliced non-default path untested (openace/model/maps.py:184-186).
- Task 4: minor (deferred): LoadedRegistry.set() KeyError undocumented.
- Task 5: minor (deferred): no test for jagged purge matrices.
- Task 6: minor (deferred): _ident_from defaults missing temp/source fields rather than treating them as unreadable (persistence.py:114-117).
- Task 8: minor (deferred): no test for CRC-failure-then-valid-frame sequence; Response.result None coercion undocumented; single CRC-collision reroll vs upstream 10 retries.
- Task 9: minor (deferred): response_to_common drops upstream try/except around pb_decode (benign; pb_decode does not raise).
- Task 12: minor (deferred): cancel_all reason not stored on Waiter; no direct Waiter.cancel() test.
- Task 13: minor (deferred): unused List import in select.py (plan-verbatim).
- Task 14: minor (deferred): reservations released mid-unwind ordering (recovery.py:74); slot count from caps not topology (:111); unreadable sensor downgraded to USER_CONFIRMED path wording (:153-161).
- Final fix wave: all 8 addressed (commits d694f04..e882732); 5c duplicate-event test is weak (redelivers only after the op ended) — minor (deferred).
