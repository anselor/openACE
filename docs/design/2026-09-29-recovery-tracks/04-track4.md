# Track 4 — attribution, retained identity and usable continuation

**Status: Codex draft for cross-review, 2026-09-29. Design only.** Uses
[00-evidence.md](00-evidence.md) with the clarifications identified in
[track 3](03-track3.md). D1/D2 remain recommendations awaiting operator approval.

## Goal

After a failed swap, preserve what is legitimately known about material and source involvement,
invalidate what manual intervention or lost observations made unknowable, and provide an explicit
continuation for both printing and standalone use. Removing/reseating a spool during repair must
not demand re-entering its material settings, but retained settings must never authorise motion.

## Catalogue rows and boundaries

Primary: **P7, P8, P12, F2, N6, M12**. Evidence/provenance portions of **N1, N2, M7, M8, M9, M10,
P3, P4, P9, P10, P11, F8, F9**. Revision-3 corrections supersede the original rows' continuity tests,
old-source-first recovery and CLEAR_PAUSE reinterpretation.

Track 1 prevents unsafe continuation and fixes sensor contradictions. Track 2 owns the job-required
tool, pause generation, replay and vendor RESUME. Track 3 owns position validity/bounds. This track
supplies source/identity generations and a durable failed-swap record to those services; it must not
introduce another pause, stop or reservation manager.

## 1. Four facts with separate owners

| Fact | Owner / key | Meaning and limits |
|---|---|---|
| Assigned filament identity | Identity store + existing unit identity overlay, keyed by physical source | Operator/slicer/RFID assignment; not presence, tip position or load provenance |
| Head load provenance | LoadedRegistry, keyed by head | Source currently established at the head, or historical/uncertain source involvement; manual versus ACE is exclusive |
| Physical position and grip/merger evidence | Track-3 episode/source ledger | Current evidence and invalidations; never reconstructed from material/color/name |
| Interrupted intent and repair history | RecoveryEpisode / failed-swap record, keyed by episode | Requested destination, involved sources, completed/possibly executed phases, consumed budgets and outstanding questions |

Tool numbers remain aliases into routing; changing a tool alias does not relabel filament already in a
head. Source identity and episode records are not duplicated per tool. The frozen print map supplies
the required destination; the default map supplies inventory. Status and lane_data continue to use
the same identity overlay as workflows.

The failed-swap record contains at least:

```text
episode_id, generation, kind(select|unload), state(open|resolved|abandoned)
head, requested_destination, physical_sources[], dependency_resources[]
job_generation? / standalone_origin, required_tool_reference?
source_identity_versions, device/session, route/target geometry versions
phase_intent, completed_evidence_refs, possible_motion, physical_terminal
position_history, consumed_budgets, error_generations, operator_questions
```

Keep bounded diagnostic history. Do not persist Waiters, operations, driver objects or a second copy
of canonical identity data. Evidence references required to interpret the record must have a durable
summary; a reference to an evicted in-memory event alone is insufficient.

## 2. Invariants

1. **Retention scope matches the operator's rule.** On SLOT_REMOVED, retain assigned identity if a
   print exists (printing **or paused**) **or** an open failed-swap record covers that physical slot.
   Outside that scope, preserve today's removal-clears-identity behaviour. An unrelated open episode
   does not retain every slot. No age timeout silently closes a repair record.
2. **Install repair scope before yielding motion.** Register episode involvement before any command
   or callback can remove a slot. An active swap's removal turns that scope into an open failed-swap
   record before identity cleanup runs. Otherwise the triggering removal erases the very settings
   this feature is intended to retain. A successful operation closes its temporary scope.
3. **Presence is independent.** Retained identity on an empty/unknown slot is visible but not loadable.
   Reinsertion is not a new measured datum and does not restore a verified head load.
4. **Provenance is exclusive per head.** ACE filament cannot be relabelled as manual by selecting a
   manual tool; hand-loaded filament blocks ACE loading and automatic ACE unload on that head. Manual
   repairs involving an ACE strand and true hand-fed loading are different explicit confirmations.
5. **No sensor-only source inference.** Sensor present identifies neither source nor continuity.
   Clear after an unexplained loss does not prove an empty hotend. Retain the contradiction/history;
   do not collapse a held unknown into never-recorded empty during startup settling.
6. **No evidence resurrection.** A later same-level sensor reading, same UID, successful stop or
   unchanged material name does not restore an invalidated coordinate or provenance.
7. **Conditional error clearing.** Successful continuation clears only the episode's resolved
   error/latch generations. Persistence warnings, unrelated faults and newer faults survive. Loaded
   success with outstanding motion holds remains a hold, not an unconditional resume.
8. **No stale plan after an edit.** Source/geometry versions are checked after every yield and before
   motion. Deliberate operator repair may update identity after resources are quiescent, but the old
   attempt cannot continue with cached temperatures, unload class or routing.

## 3. Invalidation and re-establishment

Apply invalidations through a single evidence-update boundary. Expected measured motion advances a
record; unexpected/unattributed motion invalidates it. Preserve the invalidating event and scope.

| Event | Identity / provenance | Position and continuation |
|---|---|---|
| Removal/reinsert during print or covered repair | Retain assignment; record reseat, historical source involvement | Invalidate affected source datum, grip and merger claims; budgets survive |
| Removal outside retention scope | Remove assignment as today; do not pretend a possible tail disappeared | Position unknown; later load needs new assignment and safe establishment |
| Sibling slot edge on same merger | Do not delete or relabel the other source's material | Shared-path clearance invalid; preserve independently attributable displacement, but prohibit hub recovery until path admission is restored |
| Unknown-scope motor activity, driver/session/device change | Preserve assignments/history, invalidate relevant loaded verification | Invalidate potentially affected unit/route positions; retain all stop obligations |
| Known expected inlet transition during owned motion | Update target/source phase evidence only as the target contract allows | Establish/update datum with its tolerance; not generic wholesale invalidation |
| Unexpected inlet loss then return | Assignment retained; provenance remains disputed | Stop/recovery question survives the return |
| Material/RFID change | Apply existing RFID/override policy; invalidate the old attempt's material assumptions | Suspend continuation; revalidate temperature/tip recipe and possible old filament in head |
| Routing, geometry or target contract changes | Assignment may remain, but old path is not the new path | Historical record; no silent adoption of old physical coordinates |
| Pause with possible intervention, or restart | Retain identity/history; current verification demoted as appropriate | Positions historical; re-establish, never reset budgets |

An unrelated source event does not erase all heads. If the driver cannot identify which source moved,
use the conservative dependency set. This is a validity policy, not permission to resume while a
shared printer-motion hold remains.

Re-establishment paths are explicit and bounded:

- A fresh attributable forward arrival establishes an inlet datum only after independent clearance
  of the head/merger and grip prerequisites. It does not push through an unknown occupant.
- A target-owned disengagement establishes the evidence declared by that target, including a fresh
  clear transition when appropriate. It is not equivalent to reading clear once.
- Existing destination confirmation attests **source identity at the head**, corroborated by usable
  configured sensors. It does not attest feeder-route length or a park coordinate. A configured
  unreadable sensor cannot become a sensorless target through this command.
- If establishing a physical park requires hands-on work, present the exact source and qualified
  reference procedure. Do not add an implicit numeric position attestation to CONFIRM or CLEAR_PAUSE.
  A future explicit datum procedure belongs to track 3/5 and requires an inspectable reference.

If no safe automatic establishment exists, remain stopped with a specific instruction. Do not reverse
unknown candidate sources to discover which one trips the inlet, and do not claim a fragment or broken
sensor from an inconclusive candidate test.

## 4. Identity edits and RFID during repair

Use the existing `identity_from_tag`/store overlay and RFID precedence; do not add an independent
cached identity authority in the episode. A distinguishable new tag invalidates the old retry even
when the material string is identical. Respect an explicit override rather than silently defeating it;
surface the conflict before automatic continuation.

Non-RFID reseating retains the operator-assigned material under the authorised retention predicate;
display that it was retained and that the operator must update it if the spool changed. Do not invent
RFID evidence or silently copy a different source's temperature. Renaming/color edits do not imply
physical movement, but a material/temperature change forces recipe re-evaluation. Existing busy/print
edit guards remain until a deliberate repair-edit path is designed; retention solves the ordinary
same-spool reseat without needing to loosen those guards.

`FORGET` of a head, `CLEAR_PAUSE`, unmapping a tool, and forgetting a slot identity have different
meanings. Preserve their documented meanings. In particular, clearing head provenance must not delete
a slot's assignment or erase outstanding motion obligations, and unmapping the last alias does not
remove a possibly present filament from a physical tube.

## 5. Persistence and lifecycle

Use the StateStore's versioned document boundary. A new optional recovery section needs the existing
feature-counter/drop-path treatment. Old documents remain loadable; absent episode metadata after
restart is **unknown involvement**, not a completed cleanup. A rollback build cannot use retained
new fields as live physical proof.

Before motion that changes involvement/phase, persist the conservative intent and necessary budget
reservation. After completion, record evidence; a crash between the two leaves possibly-executed
motion and historical coordinates. Persist cumulative worst-case exposure before granting a new
physical allowance so a restart cannot restore spent headroom. Avoid a flash write for every telemetry
sample: bounded phase/envelope reservations can conservatively cover multiple commands.

Mid-print failure of this prerequisite write pauses without the new motion; standalone failure
reports an error. A skipped write is not success. The separate final-load-save policy is D5: keep
valid live load state, warn, retry the **current** document once, and block a subsequent physical
transition until its prerequisite write succeeds. A stale delayed save must not overwrite a newer
episode or identity change.

Lifecycle of retention scope:

- Success closes the resolved episode only after terminal evidence and track-2 continuation state
  agree. New faults arriving during closure retain their own generation and scope.
- Print completion/cancellation removes the print-exists retention reason. It does not itself prove
  an unfinished swap parked or resolve its hardware obligations; an open repair record can remain.
- Standalone reissue adopts only a matching open episode. A different requested source requires
  explicit reconciliation; it cannot silently abandon old involvement and budgets.
- An operator may abandon retry intent, but that action never clears a stop obligation, establishes
  position, or authorises the next move. The repair record remains conservatively unresolved until
  its physical questions are settled. Existing reset/discard behaviour must state what history is
  lost and leave involved hardware unknown.
- If record closure leaves an absent slot with no retention reason, clear its retained assignment
  under the removal policy. Do not depend on receiving another removal edge that will never occur.

Consumed budgets are not a permanent ban after a real physical repair. A declared repair procedure
may establish a **new physical episode** with new justified bounds (for example after damaged filament
is removed and a qualified reference is re-established). Archive the old exposure and record the
repair evidence. A plain RESUME, matching sensor level, new operation id, or CLEAR_PAUSE is not such a
procedure. The target/reference procedure and its acceptance evidence must exist before offering
that reset; do not strand the user behind an undocumented permanent counter.

## 6. Decision table and operator continuation

| Condition | Recovery / operator action | Terminal or continuation |
|---|---|---|
| Same non-RFID spool reseated during failed standalone swap | Keep assignment; invalidate position; reissue the original selection after repair | Reconcile matching episode, then retry only on established evidence |
| Same event during paused print | Track 2 preserves required print destination; run recovery/re-establishment | RESUME only after its transaction completes |
| Different RFID/material/source evidence | Retain conflict and possible old filament at head; require explicit correction | Remain stopped/paused; no cached recipe execution |
| Sensor contradicts loaded record, or is unreadable | Preserve historical provenance; no empty promotion or continuity guess | STOPPED_POSITION_UNCONFIRMED unless a stop is also outstanding |
| Head manually loaded while ACE selection remains required | Refuse ACE feed; explain remove hand-fed filament or explicitly change the intended job/tool | Remain paused; no automatic ACE unload of manual filament |
| CLEAR_PAUSE requested | Clear only its documented coordinator retry flag | Required print tool, replay requirements, evidence and obligations remain |
| Stop recovery succeeds, position/provenance remains unknown | Report exactly what RECOVER established and what remains | Not a successful selection and not permission to resume printing |
| Existing episode incompatible with new command/map/device | Reconcile affected resources and request explicit repair/adoption | No silently fresh retry budgets |
| Matching standalone command fails again | Same physical cleanup as print path, persist repair state, report G-code error | PARKED / STOPPED_POSITION_UNCONFIRMED / STOP_UNCONFIRMED, with any internal-error hold shown separately |
| Matching continuation succeeds | Clear only resolved episode error generations; close appropriate retention scope | Commit, then track 2 may resume the file |

Standalone UX uses existing commands: `OPENACE_RECOVER` resolves permitted obligations and reports
remaining questions; reissuing `T<n>`/`OPENACE_SELECT` or the original unload command requests the
continuation. RECOVER alone does not secretly load a tool or restart a print. Generic RESUME without
a print must not invoke the vendor print-resume macro as a workaround for a failed standalone swap.

Status separates: required destination, last established head provenance, assigned material, current
presence, position validity, physical terminal, internal-error hold, outstanding obligations and next
action. Never show an old parked snapshot as current measurement after reseating. A terse message can
name the source and next action while the complete evidence remains in status/logs.

## 7. Fault-during-recovery tests and gates

1. Removal identity matrix: idle/no record clears; active print retains; paused print retains;
   matching standalone record retains; unrelated record does not. Trigger removal during the first
   yielding motion to prove scope exists before the fault callback.
2. Reseat without changing switch endpoints still requires explicit intervention/episode invalidation
   at RESUME. Assignment remains; physical datum and budget do not reset. A same-level sensor read
   never re-verifies disputed provenance.
3. RFID changes during recovery, including same material with a different tag, and explicit overrides:
   old recipe cannot run after the yield; overlay, inventory and lane_data agree.
4. Two tools sharing a slot have one assignment and one ledger. Frozen job map versus default-map
   edit cannot change the print's required source or relabel a loaded head.
5. ACE-to-manual and manual-to-ACE confirmation/selection matrix remains exclusive. Sensorless
   declarations work; configured unreadable sensors refuse verification.
6. Persist failure before involvement write produces zero new motion; failure after motion retains
   in-memory evidence and a hold. Restart after each intent/completion boundary never assumes park
   or resets previously reserved exposure. Final-load-save failure follows D5 separately.
7. Late second fault or source removal while record closure/save yields: retain the new generation,
   stop obligation and identity-retention scope. Successful old selection cannot clear its message.
8. Double RECOVER, RESUME during recovery, repeated standalone command, and unrelated command during
   repair respect leases and track-2 admission. No second operation, no freshly minted physical budget.
9. Full standalone failure -> reseat -> RECOVER -> original command succeeds without re-entering
   unchanged material. The no-evidence variant remains stopped and gives an achievable manual step.
10. Print failure -> standalone unload/repair -> RESUME still uses the print's required tool; neither
    CLEAR_PAUSE nor a successful unrelated selection fulfils that obligation.
11. Cancel/terminal print/new job and record resolution exercise retention closure for present and
    absent slots, including no later presence edge. Clearing retry intent never releases physical holds.
12. Publication remains JSON-safe and reads the same identity authority as selection. Recovered fault
    clears, but persistence warning/newer fault remains. StateStore downgrade warnings name new paths.

Implement record/evidence ownership first, then event/identity handling, persistence, standalone
continuation and status. Run model/binding, coordinator, Klipper and architecture suites, then the full
upstream-emulator suite. Independent review covers lifecycle/stop integration. Hardware validation is
an operator-approved attended standalone failure/reseat/continuation, followed by a paused-print
repair and monitored print; never request intentional unknown-position reverse as a test.

## Explicitly does not do

- No unconditional identity retention outside the authorised print/repair scope.
- No sensor-only empty-head or source-continuity inference; no automatic stub purge.
- No implicit physical attestation via CLEAR_PAUSE, no redefinition of manual provenance.
- No recipe/routing editor that bypasses current busy guards, and no extra spool database.
- No new stop/replay engine, automatic verification retries or speculative target treatments.
- No claim that a restored persistent record describes present physical reality.
