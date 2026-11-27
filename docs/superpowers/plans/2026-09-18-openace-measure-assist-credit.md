# D25 — supervised withdrawal from unqualified assist observations

Approved scope from the user/Claude; implementation proceeds in measure-assist-credit.
Edits only, Python 3.8 floor, no macro, runtime dependency or firmware-setting changes.

A confirmed-off assist probe with valid, positively advancing, correlated telemetry stays
in `measure_probed` even without `probe_assist_telemetry:<unit>:<slot>`. Automatic credit
remains zero. Publish a separate operator-authorizable allowance of
`floor(max(0, decoder_mm - 3))` with source/session/op provenance. Merger contact remains
an independent operator observation; 96 motor / 96 encoder and no inlet edge do not prove it.

`measure_withdraw TRIAL=n MM=n CONFIRM=1` explicitly authorizes each such withdrawal.
Require literal 1 at the command boundary; no confirmation still refuses without motion.
Both the automatic path and this supervised path share the same cumulative, provisional
debit and reverse-observation reconciliation, including the existing extra 3 mm reverse
allowance. A repeated confirmation never refills credit. No command exceeds the current
allowance or the global budget. Distinguish automatic versus operator-authorized allowance
in status and record authorization with the submitted attempt. Definite non-submission is
the only debit refund. Session/config changes, interrupted motion and uncertain stops
remain guarded; no state/credit restoration across restart.

Missing/stale/torn/wrong-sign/nonadvancing telemetry, missing start ACK or inconsistent
inlet evidence remains a failure: confirmation cannot override it. A failed stage
invalidates all remaining allowance. Qualified assist and explicit MODE=feed behavior
remain unchanged. The first-arrival exemption remains once per trial, with tokens written
only by the operator after their rows; marked-filament counter checks are still required.

Tests cover live 96/96 -> zero automatic / 93 authorizable; no-confirm refusal; capped
confirmed withdrawal, repeated confirmations and observed reverse debit; invalid evidence
and stale session refusing; qualified-path regression; command parsing/status. Update D25
and worksheet, retaining pending hardware status and independent merger/token assertions.

Separately reproduce the reported abort/recovery/reverse-stop sequence. Do not clear a
stop obligation without fresh confirmation, or label a new post-stop fault as stale.
Fix only a reproduced defect with regression; otherwise document findings and the exact
additional diagnostics needed. Run correspondence sync, lint and four interpreter suites;
report in .superpowers/measure-assist-credit/report.md. Claude owns commits/deployment.
