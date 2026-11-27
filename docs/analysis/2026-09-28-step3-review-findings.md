# Step 3 independent review: findings (2026-09-28)

An independent reviewer (a Claude subagent, not the implementer) reviewed `git diff 34b7509..6c4500e`.
Each finding below was reproduced against the emulator rig; each passes on 34b7509 and fails on
6c4500e. None is caught by the existing suite. The repro tests are now in the suite:
`tests/architecture/test_step3_review_regressions.py`.

The common root of findings 1–3: `_mark_stop_pending` (`recovery.py:38-49`) creates `kind="stop-hold"`
records through `records.ensure`, whose state stays `active`, never `held_for_recovery`. Recovery only
resolves records that satisfy `ready_to_resolve`, which requires `OP_HELD` (`operations.py:352-355`,
`recovery.py:349-360`). So these records are never removed; they accumulate across failed recoveries
(`recover:stop:<unit>[:n]`, `stop:<unit>`, `recover:error:<unit>`, `buffer-N`).

1. **HIGH. A unit stays leased, and print start is blocked, after a successful recovery.**
   - Lease: a stop-hold that took a free unit's lease (`ensure_lease`) never releases it. Repro:
     device error, then `recover()` succeeds, then `select_tool(0)` fails with
     `resources busy: ['unit:ace0']`. Mid-print: RECOVER, RESUME, the T-change fails and the print
     pauses; only a Klipper restart clears it.
   - Workflows: a leftover record with a tracked slot makes `has_workflows()` permanently true
     (`operations.py:196`), so `preflight_destination` says "an operation is in progress" and
     `openace_lifecycle.py:441` refuses every print start. `assist_off`, `forget_head`,
     measure/qualify begin and ace-retract are refused too.
2. **HIGH. Removing a spool from a slot held for recovery raises in the driver callback.**
   `on_unit_event` SLOT_REMOVED calls `abort()` and then `finish()` on a record that already holds a
   `HoldForOperator` decision, raising `RuntimeError: operation select-1 already finished`
   (`recovery.py:236-240`, `operations.py:467`). `runtime._emit` (`drivers/runtime.py:819`) has no
   try, so the rest of that status sample and later subscribers are skipped. Pulling the spool is how
   an operator clears the jam that caused the hold.
3. **MEDIUM-HIGH. An abort can cancel recovery's own stop waits.** `abort_scope_ids()` includes any
   non-assist record with slots, including leftover `recover:stop:*` records. `_settle` checks abort
   scope for every purpose before the purpose exemption (`select.py:1156`). After any
   `request_abort`, later recoveries' stop waits are cancelled, "could not confirm stop" is reported,
   and the abort never clears. The same happens to measurement's assist owner (`measure.py:442`), which
   has no record, when its immediate stop is NAKed (`measure.py:429-433`).
4. **MEDIUM. An unexpected-motion hold blocks operator commands on unrelated heads.** `has_workflows`
   counts headless records, so `forget_head` and `assist_off` on any head report "operation in
   progress".
5. **MEDIUM (from code). Measurement guard coverage narrowed.** `guard_reason` looks up the waiter's
   exact `operation_id`, and `_arm` callers do not pass one, so waits armed with a sub-token (e.g.
   `op+':source1'` in `_measure_move`, `measure.py:347`) skip the guard. The old override covered
   every waiter the trial owned by prefix.
6. **LOW-MEDIUM.** `finish(Commit|Abort)` ignores obligations on the record itself
   (`operations.py:478-487`). `_note_stop_confirmed` (`select.py:1369`) clears a whole unit's
   obligation relying on the driver's `stop_obligations()`, which the emulator never populates, so
   neither path is tested.
7. **LOW (latent).** A record's kind comes from the op-id prefix, not the `kind` argument: the
   reservation callback creates the record before `open()` sets the kind, and `ensure` never
   overwrites it (`operations.py:113-118,132-134`). Trial exclusions keyed on kind don't apply.
8. **LOW.**
   - If `after_release` raises inside `finish`, `select`'s except block calls `abort()`, which raises
     "already finished" and masks the original error.
   - A stale handle's write methods recreate their record through `records.ensure` instead of failing
     closed.

Clean on the review's other questions:
- Printer begin/end stays balanced.
- STOP and RECOVERY waits carry the right purpose.
- Assist owners are not independent abort roots, except the measurement owner in finding 3.
- A same-head abort still stops the assist owner.

## Resolution

Fixed by Codex, test-first. The reviewer ran two more passes on the fix: the second found five new
issues and Codex's own cross-review two more, all fixed; the third pass was clean to deploy.

- The stop-hold records are recovery-held from creation.
- A second finish is a no-op.
- STOP and RECOVERY waits are exempt from abort scope as well as guards.
- Only headless recovery holds are excluded from the workflow check, and held workflows and motion
  holds still block print-start preflight.
- Recovery clears only obligation generations it proved, so an obligation raised during its yields
  survives.
- An existing record's kind is never overwritten.
- A Commit that turns into a hold reports failure, and the assist is stopped first.
- A held record resolves once its last obligation clears.
- An abort is scoped to the affected operation.
- A stale handle fails closed.

Known and left as is (low): recovery resolves faulted assist owners without the generation check
(`recovery.py:329-332`); this is consistent with the stop evidence.
