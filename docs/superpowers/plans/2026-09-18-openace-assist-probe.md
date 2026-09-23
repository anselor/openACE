# Supervised assist probe — approved

Edits only; Claude reviews/commits/deploys. No automatic calibration, firmware writes,
SET_FEED_CHECK changes, preload triggering, macro changes or new runtime dependencies.

## 1. Entry and bounds

`OPENACE_QUALIFY STAGE=measure_probe TRIAL=n MODE=assist PROBE_TIME_S=20`.
Omitted MODE means assist; missing qualifications refuse, never silently fall back to feed.
Existing bounded probing remains available only through explicit `MODE=feed`; reject
PROBE_TIME_S for feed. Assist time must be finite, 1..60 seconds. One invocation starts
one assist session, with no D18 continuation, automatic restart or deadline extension.

Require ACE 2 buffer-mode support, existing per-source `assist_buffer:<unit>:<slot>`
qualification and stop-race qualification, connected unchanged sources, no stop obligations,
and all existing measurement reservations/guards. Keep feed arrival qualification for A's
reference. For B assist, use a distinct `probe_assist_arrival:<unit>:<slot>:<head>` token
rather than treating the bounded-feed speed token as evidence for fixed-speed assist.
Its supervised row verifies stopping at the inlet without reaching the gears. When this
arrival token is absent, `QUALIFY_ASSIST_ARRIVAL=1` on measure_probe authorizes the first
supervised run, at most once per trial. Arm the same inlet stop before submission. Publish
its observed edge/stop outcome separately from the operator's assessment of capture margin;
never write a token automatically. It does not bypass telemetry credit qualification.

PROBE_TIME_S is a host intervention deadline from submission, including ACK latency.
Assist has no wire length limit and uses firmware-selected speed; PROBE_LIMIT is NOT
an enforced distance cap for this mode. Keep it as a post-stop observation acceptance cap:
travel beyond it stops the experiment, grants no credit, and names the exceeded cap.
Conservatively reserve 100 mm/s × selected seconds against the existing cumulative B
travel accounting before submission (protocol maximum, not a guaranteed physical bound).
Keep independent probe-count and cumulative assist-time accounting (maximum 60 seconds
per trial); no replenishment, including after errors. Publish time limits separately from
observed distance. Abort, disconnect and shutdown retain their existing stop obligations.

## 2. One owned assist session and immediate stop

Record the attempt and arm a fresh inlet-edge waiter BEFORE starting assist. Preserve
source/printer sessions, trial/half-step op id, identity and routing revision. Re-read a
clear inlet before submission. Reuse ACK/ownership bookkeeping without leaving a persistent
loaded-head assist owner. Every wait yields to the reactor and checks both sources and abort.
A synchronous inlet event during submission/ACK must trigger stop, not be lost.

On fresh inlet presence, time expiry, guard failure, fault or abort, issue immediate
assist-off through the existing reserved stop path. Keep stop-race follow-up and confirmation;
do not delay an urgent stop for ACK, telemetry, or the setup guard. Every exit must disarm
or retain an unresolved stop with reservations held. Neither ready status nor elapsed time
means disarmed. Wait for the stop-associated telemetry before permitting another B move;
no periodic GET_FEED_INFO polling. Safety stops can preempt capture as today.

After confirmed stop, report `inlet_arrival`, `no_inlet_arrival`, or `indeterminate`, with
raw telemetry and reason. Re-read inlet evidence, session and both-source guards. Timeout
plus low travel is not `obstruction`, `blocked`, `hub clear`, or proof of buffer settling.
An operator may record a witnessed unsuccessful probe through the existing confirmation
stage only when withdrawal is complete; never manufacture a bracket from a timer.

## 3. Assist telemetry and withdrawal credit

Keep the existing driver report labelled assist-session observation. Validate the exact
assist op/session/identity/generation, write/read timing, confirmed stop, direction and all
three siblings. Do not manufacture requested_mm or apply bounded-feed validation unchanged.
Reject torn/nonfinite, wrong-sign, stale, superseded, missing or implausible values; compare
plausibility to actual elapsed time at the conservative protocol speed ceiling and to the
post-stop PROBE_LIMIT acceptance cap. Counter resets within assist remain an uncertainty.

Before assist telemetry can grant withdrawal credit, require a separate operator-recorded
`probe_assist_telemetry:<unit>:<slot>` token. Its row measures marked-filament travel over
multiple buffer refill/hold cycles and stopping, establishing that the captured value is
usable as a conservative forward-travel credit on this source/firmware. Reset/sign/attribution
ambiguity leaves that row unqualified. Existing assist_buffer evidence does not qualify it.
Without that token, allow a diagnostic assist probe, publish observation, then stop the
measurement with zero credit and no bracket/withdrawal/next probe. Escape is stop/abort/recover.

With qualification and trustworthy positive travel, credit floor(max(0, decoder_mm - 3)).
Keep provisional cumulative debit and reverse observation reconciliation from measure-fixes.
Zero/one-mm, motor advance without encoder advance, or invalid evidence stops the experiment
with zero credit and `obstruction location not established`; no repeated pushing or inferred
return-to-start. A later invalid observation invalidates the bracket. No force override.

## 4. Evidence-only preload note

Use the existing MIT-reviewed source pin, no vendoring:
[Simon-CR motion/preload notes, 87c6c3bb](https://github.com/Simon-CR/ace2-pro-firmware-research/blob/87c6c3bb172c815d798bf6c1ba9b4bc6473b44e3/docs/08-motion-and-preload.md).
The notes describe insertion-triggered autonomous preload, affected by printer-status and
RFID state, with internal distance limits and parking behavior. They do not establish a
safe host-callable insertion-equivalent primitive for openACE. Record this distinction;
do not simulate insertion or change printer/RFID/feed-check state. External idle-assist
error claims still require reconciliation with this unit's observed idle hold.

## 5. Tests, worksheet and delivery

Coordinator + full-extra/real-codec tests: mode/default/token checks, nonfinite/out-of-range
time, cumulative budgets; armed-before-start synchronous inlet/ACK races; time expiry and
inlet stop; abort/fault/disconnect/shutdown; stop-race confirmation; source changes during
wait; no owner/timer leak; late callbacks cannot affect a new trial; stop failure retains
reservations. Assert mode 2 on the wire, never mode 0/D18 for assist. Preserve explicit feed
regressions. Telemetry tests cover reset ambiguity, no-token diagnostic, credited observation,
0/1/torn values, wrong attribution and no credit reuse/overspend.

Worksheet distinguishes host time from physical travel; no promise that assist prevents
all grinding. Supervised rows: buffer hold/free advance, inlet stop, multicycle counter
behavior, marked forward/withdrawal credit, operator-observed obstruction without locating
it from telemetry, and confirmed off on fault/abort. Hardware rows remain pending.

Update correspondence, run lint and all four interpreter suites; report changes/deviations
in .superpowers/assist-probe/report.md. Implementation follows one-message plan approval.
