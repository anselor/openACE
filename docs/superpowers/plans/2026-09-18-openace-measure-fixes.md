# Measurement reference and probe-withdrawal fixes — approved

Approved by Claude/user before implementation. Edits only in measure-fixes; Claude owns commits
and deployment. Python 3.8 floor, no runtime dependencies, macro or SET_FEED_CHECK changes.

## 1. Separate the reference from the probe

Add optional `REFERENCE_LIMIT` to measure_begin, defaulting to the configured
`feed_to_sensor_mm`, bounded to 1..that configured envelope. Freeze it at entry.
There is currently no independently established full per-source path length to derive
from; do not use path_clear_mm (inlet-to-hub clearance) as ACE-to-inlet length.

A reference has separate finite forward and reverse envelopes of REFERENCE_LIMIT each,
with the existing sensor edges, deadlines, confirmed stops and D18 single continuation
inside the forward envelope. PROBE_LIMIT controls B only. ACE_LIMIT controls subsequent
absolute A search travel only; reference attempts remain accounted separately in status,
including submitted bounds for early-stopped or uncertain moves. Neither reference
budget nor search budget can be reset/replenished inside a trial; no automatic new trial.
A failed reference stops the trial. Keep arrival qualification and overshoot/margin rules.

Regression: A approximately 890mm from the inlet, PROBE_LIMIT 250 (also 450), configured
reference envelope 1200: reference can reach the inlet without increasing B's bound or
consuming A's search allowance. Assert independent bounds, one continuation, fresh reverse
edge, exhausted-envelope failure and no re-reference/reset.

## 2. Validate each B feed segment before further motion

Read and detach its existing per-move telemetry after completion and confirmed stop,
BEFORE another segment can reset the counters. Require matching unit, slot record,
operation id, session, identity and a new generation for that feed; finite valid values,
non-stale completed bounded feed, known write/read attribution, correct forward sign and
plausible commanded envelope. `valid=True` alone is insufficient (some un-attributed
records retain it). Missing, stale, wrong-operation, unavailable, malformed or outlier
telemetry stops the trial, invalidates the bracket/candidate, and grants no withdrawal
credit. Unsupported telemetry also refuses measurement probing rather than falling back
to commanded length. Existing ordinary loads remain unchanged.

Evaluate every segment in on_done before the existing D18 continuation can run. Positive
encoder travel with trustworthy attribution may grant credit; 0/1mm or otherwise
indeterminate travel grants none. Motor travel with no reliable forward encoder advance
ends the measurement with `probe source not advancing at the ACE` (not proof of an empty
spool, a merger obstruction, or its location). This also applies if the inlet reports an
arrival inconsistent with unavailable/non-advancing encoder evidence. No blocked boundary,
withdrawal, next probe or result is permitted after such a failure; stop/abort/recover
remain available and reservations stay held under existing qualification rules.

Regressions: each of today's approximately 196..200mm motor / decoder 0 or 1 probes
stops at the first offending segment, BEFORE a continuation or requested 200mm withdrawal.
Decoder 80883 for a 200mm segment stops as invalid; no credit, automatic retry or reverse.
A valid earlier segment never launders a later invalid segment into a usable probe.

## 3. Withdrawal credit is per probe, cumulative, and consumed before submission

For a successfully completed probe, credit only its positively observed forward encoder
travel. Initial conservative accounting allowance is 3mm PER feed segment (one 1.2342mm
encoder quantum plus integer-mm truncation, rounded upward):
`credit_mm = sum(floor(max(0, decoder_mm - 3)))`.
Require positive credit and observational motion evidence; no abs() of a wrong-sign feed,
no motor-length substitution, no reuse of last_completed from another move. This is a
conservative command-admission policy, NOT a validated physical accuracy/overrun bound.

measure_withdraw refuses MM exceeding the remaining credit before sending anything.
Debit each submitted command provisionally, so repeated calls, short firmware rollbacks,
timeouts and exceptions never restore credit. After a confirmed withdrawal, validate its
correlated reverse telemetry too and charge at least the requested MM, or the observed
reverse magnitude plus 3mm if larger. Bad telemetry or travel beyond remaining allowance
halts the measurement; never schedule an extra corrective move. Retain the existing global
B withdrawal ceiling as an additional bound. No automatic withdrawal margin is added.

Expose per-probe segment evidence, initial/remaining credit, commanded debit and observed
reverse travel separately. Reset credit only when admitting a genuinely new probe after
confirmed B withdrawal; the global travel/count budgets never reset. The operator must
still confirm merger clearance. If the cap cannot get B clear, stop/abort/recover and use
a separately supervised clearing procedure; no force flag or worksheet instruction to
keep retracting through the cap. No credit or bracket is restored across restart.

Tests: valid multi-segment totals; repeated withdrawals cannot overspend; rejected command
emits nothing; submitted/uncertain attempts retain debit; reverse -204/-205 on requested
200 is not treated as exactly 200; invalid or wrong-sign reverse stops; stale generation,
wrong operation/session, duplicate sample, zero credit and torn reads all refuse. Fakes
must supply explicit correlated telemetry rather than synthesizing it from commanded mm
inside the production coordinator.

## 4. Evidence, procedure and gate

Record the supplied live observations with revision154aaf4/pid1827603: reference trials
with250/450 bounds, approximately890mm path, green reverse900/decoder-889, torn80883 probe,
zero/one-mm forward and -204/-205 withdrawals, exhausted search at q300. No claim that
blue remains engaged or that its current location is known. Existing trial was aborted;
h0 unknown and green reported approximately300mm above the inlet. Require operator
inspection/recovery before a new run; do not derive new coordinates from that history.

Update measure-path worksheet: choose A reference independently, inspect per-probe credit,
never interpret commanded B feed as forward travel, no repeated200mm withdrawals against
zero/torn telemetry. Hardware rechecks pending; no automatic configuration writes.

Reproduce failures first, then coordinator/driver-contract and full-extra tests including
D18 callback ordering and real codec/status publication. Run sync correspondence and
make lint test (3.8/3.9/3.11/default); list new paths and deviations in
.superpowers/measure-fixes/report.md. Implementation follows the approved plan.
