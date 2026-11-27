# Track 8 — operator filament change during a print

**Status: draft (Claude), 2026-09-30, for Codex audit and cross-review. Design only.**
Vocabulary: [00-evidence.md](00-evidence.md). Builds on track 2 (pause/RESUME transaction), track 4
(identity and attribution), track 7 (runout and replacement) and the zero-unit design
([2026-09-30-zero-unit-manual-mode.md](../2026-09-30-zero-unit-manual-mode.md)).

## Operator requirement (verbatim)

> We should also make sure to allow mid-print material unload/load without cancelling the print.
> Useful to replace an empty spool or allow the user to do a mid-print color change.

## Goal

While a print is paused, the operator can unload a head, replace a spool or change material/colour,
reload, and RESUME. The print continues with the new filament, correctly purged and recorded. It
provides the same operator outcome for ACE-fed and hand-fed heads, through different qualified
physical procedures. Filament-management failures preserve the print. (amended: Codex review)

## Use cases

| ID | Case | Example |
|---|---|---|
| C1 | **Spool replacement, same material** | An ACE slot ran out (track 7), or the operator swaps a nearly empty spool |
| C2 | **Colour change on a tool** | The operator pauses at a layer and swaps a head's colour, same material class |
| C3 | **Material change on a tool** | Like C2, but a different material (temperature, tip class) |
| C4 | **Slicer-requested change** | The file contains `M600` (or the target's filament-change macro) at a layer |
| C5 | **Hand-fed head change** | Vendor `UNLOAD_FILAMENT` / `LOAD_FILAMENT` on a manual head while paused |

## Flow (all cases)

1. **Pause.** The operator pauses, or an owned/wrapped C4 `M600` requests an intentional change
   through the pause transaction (not a fabricated filament fault). Confirm stream suspension and
   required motion barriers before offering repair actions. For a command inside a macro, merely
   calling PAUSE does not abort the macro remainder: use track 2's protected boundary or reject an
   unsupported nesting context before starting repair. (amended: Codex review)
   There is one pause record, with the print's `required_tool` and the saved resume coordinates.
2. **Unload** the affected head while paused:
   - ACE head with established continuous, feeder-gripped filament: `OPENACE_UNLOAD HEAD=` (tip shape,
     reverse, hub clearance; tracks 1 and 3 apply). An empty spool/detached tail goes through track 7,
     **not** this normal ACE reverse. (amended: Codex review)
   - Hand-fed head: a target-declared vendor unload procedure, guarded by the same operation and
     completion-evidence contract. A macro return or inlet-clear reading alone does not establish an
     empty extruder/path. Record empty only when the declared procedure's evidence or scoped manual
     confirmation establishes it; otherwise retain unresolved contents and request removal. Empty is
     an evidenced state, not a newly loaded manual provenance. (amended: Codex review; audit Z4)
   - The pause record's `required_tool` is unchanged by the unload (track 2, P4).
3. **Replace or edit.**
   - The operator swaps the spool and updates identity (material, colour, temperatures) by command or
     screen.
   - An identity edit on a source or head **not currently loaded** is allowed during a paused print
     (a repair edit). Wiring and tool-map changes stay refused while a job is active (`guards.py`).
     This track does not change routing. The repair exception belongs in a dedicated identity-edit
     admission path; do not relax the shared map/route guard. Confirm pause, quiescent affected
     head/source/shared-unit resources and stops, and an open repair episode before allowing edits.
     An absent load record alone is insufficient: an unknown record may hide an old strand. Preserve
     its historical identity separately from the replacement assignment, as track 7 requires. Check
     again after every yielding operation and persist transactionally. (amended: Codex review)
   - Retained identity after a reseat (track 4) shows "retained; check material". The operator
     confirms or edits it.
   - Insertion hazard (ACE 2 autonomous preload; track 7 OD-R2): do **not** assume unloading made
     insertion safe. A cleared inlet is not a cleared merger, another source may occupy the shared
     path, and autonomous preload can enter the now-empty head before a host stop. Require the
     qualified isolation/control procedure and path admission before inviting insertion. Unexpected
     preload invalidates dependent positions and must be contained; that response is not proof a
     collision was prevented. (amended: Codex review)
4. **Approve and reload.** Before any new-material heating/loading, validate the new identity and
   any required substitution approval against the frozen job. Reject incompatible requests while
   still paused, rather than spending a reload before discovering the conflict. Revalidate at final
   RESUME for edits/faults occurring during the repair. (amended: Codex review)
   - ACE head: the reload is performed by RESUME's reselect of `required_tool` (track 2 step 5), or
     explicitly with `OPENACE_SELECT` while paused.
   - Hand-fed head: the target-declared vendor load/prime procedure and its accepted terminal
     evidence establish manual provenance. ZQ1 requires identity **before printing resumes**, not
     before every standalone handling action. Unknown-material handling outside a print remains
     allowed with a report. (amended: Codex review)
5. **Purge before continuing.** New material, or a new colour, in the nozzle must be purged before the
   print continues:
   - A fresh ACE reload normally calls `finish_load`; reselecting an already verified destination
     does not. Track a purge obligation for the replacement generation independently of selection,
     and satisfy it explicitly before continuation if a previous explicit reload has not already
     done so. A normal pause with no replacement must not cause an unnecessary purge. (amended: Codex review)
   - For a hand-fed reload, the vendor load macro's own purge is used, or openACE's purge action when
     the target declares one.
   - Keep the old and new material-instance identities even when the tool number is unchanged.
     Today's slicer matrix is indexed by virtual from/to tools: its same-tool diagonal (often zero)
     is not a qualified colour-change flush volume. Use a target-approved transition/default or
     scoped operator-approved amount when the matrix cannot describe this physical replacement.
     Log the source of the chosen amount. Required purge is a bounded procedure with target completion
     evidence, not proof of actual nozzle flow; track 6 verification remains observational. Partial
     purge/failure retains the obligation and evidence; RESUME cannot replay it blindly. (amended: Codex review)
6. **Validate against the job.**
   - C1 (same material): still requires temperature/nozzle compatibility, current load evidence and
     resolved physical/purge obligations; equal material names alone do not make validation pass.
     (amended: Codex review)
   - C2 (colour only): passes. The slicer's colour expectation is informational unless the operator
     configured strict colour matching.
   - C3 (material change): refused at RESUME unless the operator explicitly accepts the substitution
     for this job, a scoped per-job override recorded in the pause record. The recipe then follows the
     new material: temperature and tip class for later swaps. This is track 7's OD-R4 policy.
     Acceptance must bind to job generation, physical source, old/new identity versions and affected
     tool aliases; editing again invalidates it. It changes the explicit effective job policy, not
     just a one-time validation return. Subsequent sliced M104/M109/temperature waits must not silently
     restore unsafe old-material temperatures. Preserve originals and show effective values; never
     bypass heater safety, nozzle limits or incompatible process constraints. Until a target/host
     policy covers those future commands, refuse that substitution with a reason. (amended: Codex review)
7. **RESUME** runs track 2's transaction:
   - recover;
   - acknowledge only the resolved fault generations;
   - reselect or verify `required_tool`, which must be `verified_loaded` with the new identity and
     purged;
   - restore the original print-resume coordinates only after the repair completes. Internal
     repair pauses must not overwrite that state with a loading/parking position. Existing start
     replay's post-replay state refresh is a different case and must not be applied indiscriminately
     to a mid-layer change. (amended: Codex review)

## Invariants

- **M1.** Recoverable filament-management failures leave the print paused with the next action
  named. Preserve the shared exceptions for Klipper safety/shutdown, failed suspension and unsupported
  unsafe macro unwinding; this track does not swallow arbitrary safety errors. (amended: Codex review)
- **M2.** `required_tool` survives every repair action (unload, identity edit, CLEAR_PAUSE,
  standalone commands).
- **M3.** The printed filament's identity is the loaded identity. Later swaps, temperatures and tip
  shaping use the new material; history keeps the old one for the part record.
- **M4.** No RESUME without current evidence that the required tool is loaded (track 1 I6/I7) and
  purged.
- **M5.** Material substitution is never silent: C3 needs an explicit per-job acceptance; a colour
  change is logged.
- **M6.** The same operator flow works with zero ACE units (hand-fed heads only).
- **M7.** The change episode records immutable required print intent, affected source/head, old/new
  identity generations, unload/load/purge completion, consumed budgets, approvals and outstanding
  fault generations. Repeated clicks, another colour edit, restart and a second repair cannot
  manufacture completion. Persist through track 4; restart restores historical evidence and remains
  held for re-establishment. Repairing another head does not fulfil the required-tool obligation.
  (amended: Codex review)

## Operator decisions recorded (2026-09-30)

Operator, verbatim:

> 1. Yes, openACE should take over M600. Agreed. An alert on the screen should indicate which
>    filament from and to so it's abundantly clear what the user should do. There should be a
>    corresponding Orca change so manual filaments are declared and it's clear what the filaments
>    involved in the swap are. I've definitely had problems before where it was unclear what the next
>    filament I was supposed to load.
> 3. Material substitutions for an incompatible type should not be allowed. So PLA, PLA+, PLA Matte
>    etc are okay but PETG should not be swapped in for PLA as they do not bond.
> 4. No material substitutions so temperatures should not need to be adjusted.

Resulting design rules:

- **OD-M1 decided: openACE owns `M600`.**
  - It pauses through track 2 and raises an on-screen alert that names the head/tool and the
    **from** and **to** filaments (material, colour, name), so the next action is unambiguous.
  - The alert stays until the change is completed or explicitly abandoned. Status carries the same
    from/to data, so the WM+ screen and front ends render it from one source.
  - **The "to" filament must come from the slicer.** Orca (the operator's branch) must declare
    hand-fed filaments in the print's map and emit the target filament with each colour change, so
    openACE can name it. This is a cross-repo requirement, to be recorded for the Orca branch. One
    example shape: `M600` preceded by, or carrying, the tool and the expected identity.
  - Without that data, the alert names the from-filament and says "next filament not declared by the
    slicer". It never guesses.
- **OD-M3/M4 decided: no cross-family material substitution, and no temperature override.**
  - A mid-print change (C1–C3) is admitted only when the new filament is in the **same material
    family** as the job's expectation for that tool. PLA, PLA+ and PLA Matte are one family; PETG is
    not compatible with PLA, because they do not bond.
  - A cross-family substitution is refused while still paused, before any heating or reload, naming
    both materials and the reason.
  - Because only compatible materials are admitted, sliced temperatures are kept as they are. openACE
    does not rewrite later `M104/M109`. If the sliced temperature falls outside the new filament's
    configured range, openACE warns but does not override.
  - Material-family membership is a persisted, command-editable table with shipped defaults (no
    config edits, per the zero-config decision). An unknown material type has no family and is
    therefore refused as a substitute until it is classified.
  - The earlier OD-M4 options (temperature replacement) are withdrawn.
- **OD-M2 decided: a colour mismatch needs explicit confirmation at RESUME.** Operator, verbatim:
  "I think leaning b - extra confirmation during resume. We can probably handle it in the WM+ UI
  customizations."
  - When a reloaded tool's colour differs from the slicer's expectation for that tool, openACE
    records a pending confirmation in the pause record. It names the tool and the expected and loaded
    colours (and names).
  - The confirmation is published in status, so the WM+ screen can present it as a dialog.
  - RESUME stays paused with a precise message until the operator confirms through an explicit
    command (name to be settled, e.g. `OPENACE_CONFIRM_CHANGE`). The screen calls the same command.
    No screen-only path.
  - The confirmation binds to the job generation, tool, and loaded identity version. Any later edit
    or reload invalidates it.
  - A matching colour, or a tool with no colour expectation, needs no confirmation.

## Operator decisions

- **OD-M1 — `M600` support.** Should openACE own `M600` (pause, name the head, drive the change flow),
  or leave `M600` to the vendor and only record the result?
  - Recommended: install a declared change entry point with explicit ownership/collision rules.
    Owning T commands is not authorization to replace an unrelated M600 handler. Where a vendor owns
    it, integrate only through an audited target wrapper/contract, not passive inference that its
    return means filament changed. Clarify virtual TOOL versus physical HEAD targeting and default to
    the captured print-required tool; do not infer from whichever head a repair last mounted.
    (amended: Codex review)
- **OD-M4 — temperatures after a material substitution (C3)** (Claude review). The file's later
  `M104/M109` for that tool carry the old material's temperatures. openACE already routes `M104/M109
  T=`, so there are two options:
  - (a) Once a substitution is accepted, replace that tool's sliced temperatures with the new
    material's configured temperatures for the rest of the job. Show the original and the effective
    value; stay within heater and nozzle limits.
  - (b) Refuse material substitutions and allow only same-material / colour changes.

  Recommended: (a), since it is what makes the requirement's "change material mid-print" usable, with
  (b) as the behaviour until (a) is implemented.
- **OD-M2 — strict colour matching.** Should a colour change mid-print pass validation without
  confirmation?
  - Recommended: yes, logged, with an optional strict setting.
- **OD-M3 — material substitution scope.** Is the per-job acceptance for a material change (C3) enough,
  or should the operator also be able to update the job map?
  - Recommended: per-job acceptance only. Routing stays frozen during a job.

## Tests

- **For each case C1–C5:** pause, unload, edit, reload, RESUME. The print continues on the new
  filament, purged, with the identity recorded, for both ACE-fed and hand-fed heads, and with zero
  units.
- **Faults during each step** (unload failure, insertion preload, identity conflict, reload failure,
  purge failure): the print stays paused and `required_tool` is preserved; no print ends.
- **C3 without acceptance:** RESUME refuses and names the substitution. With acceptance, later swaps
  use the new material's temperatures and tip class.
- **`M600` from the file:** pause at the line, and RESUME continues after it without replaying it
  twice (the track 2 replay rules).

## Does not do

It does not change the job's routing or tool map mid-print, does not allow edits while printing
(not paused), and does not auto-select a different slot as a substitute. That would be endless-spool,
a later feature.


## Committed-code audit (amended: Codex review)

Audited **e0976c8**, 2026-09-30. Production files match the previously isolated d24bbbb export
(`git diff d24bbbb..e0976c8 -- openace klipper` is empty); uncommitted ledger code is excluded.
This flow is proposed behaviour, not an assertion that the following gaps are implemented.

| Path | HEAD verdict | Evidence |
|---|---|---|
| OPENACE_UNLOAD during an ordinary user pause | **PARTIAL PASS for a verified ACE load** | `openace.py:2569–2595` permits print_stats paused, then calls the normal unload. `unload_only.py:27–29` instead refuses if a failed-operation coordinator pause already exists; it asks for CLEAR_PAUSE |
| Unload failure / P4 | **FAIL** | `unload_only.py:128` records `_pause(None, old, ...)`; `openace.py:2525–2543` chooses that None rather than `_current_tool` and may return from preparation without required-tool reselect after recovery. An earlier recovery question may block first; the lost intent is still real |
| Vendor LOAD/UNLOAD while paused | **PARTIAL** | ACE routes use selection/unload guards; direct routes immediately delegate at `openace.py:1696–1712`, without loaded-record reconciliation (Z4). Missing coordinator in a zero-unit boot also remains Z1 |
| Identity edits during a paused job | **FAIL: all three refused** | `commands.py:98–105` invokes `check_route_change` on every identity commit; `guards.py:35–36` rejects any active job even with unchanged routing. `_source_busy` independently rejects busy/held heads. `set_filament`/`patch_filament` also apply source, colour, persistence/read-only and supplied RFID/override checks; host currently passes rfid_present=False |
| M600 | **NOT IMPLEMENTED by openACE** | No M600 registration/handling in committed openace/, klipper/, config/ or tests/. A printer's own macro may exist externally; its body and safe nesting are not established by this repository |
| RESUME purge after reload | **CONDITIONAL, not guaranteed** | `select.py:330,438–445`: fresh ACE change invokes `_change_filament` and finish_load (`:962–978`); already verified ACE skips it; direct selection only confirms the load. No independent replacement/purge obligation. `_purge_for` (`:668–674`) uses tool-index matrix, not material-instance transitions |
| Colour expectation | **PASS colour-only change once editing is admitted** | `model/expectations.py:56–76` never compares color; there is no existing strict-colour option. Temperature/nozzle checks still apply |
| Material expectation | **REFUSED when declared and different; otherwise unchecked** | Same validator compares material case-insensitively and temperature with tolerance. No per-job substitution approval exists. If no expectation is declared, it returns unchecked warning; ZQ1/new substitution policy is not yet implemented. `select.py:389` prefers exp.temp to identity temp |

Four isolated checks passed in **0.26 s**: each of OPENACE_SET_FILAMENT, SET_COLOR and SET_MATERIAL
refuses a paused job even with the affected head recorded empty; colour mismatch passes while
material and out-of-tolerance temperature mismatches fail. Durable reproduction:
`/home/anselor/openace-review-artifacts/zero-unit-d24bbbb/test_midprint_audit.py`.
Run from that export with `PYTHONPATH="$PWD" /home/anselor/source/openACE/.venv38/bin/python -m pytest
-q -p no:cacheprovider test_midprint_audit.py`. Other audit entries are code traces, supplemented by
Z1/Z4 reproductions in the zero-unit audit, not new hardware tests.
