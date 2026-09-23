# Direct path-clearance measurement and supervised validation

This is the conservative path-calibration procedure for the approved
[rollback-assist plan, section 4](../superpowers/plans/2026-09-18-openace-rollback-assist.md).
It adds no motion command and writes no configuration or qualification token. Collision-based
measurement remains proposed pending a defensible physical datum and cross-review of the two-source
reservation model. An ACE command completing proves neither the length traveled nor a collision.

## Physical measurement (printer idle, no automatic motion)

The required reference is the toolhead inlet-switch **clearing edge during withdrawal**, not an ACE
slot, tube entrance or commanded load length. The endpoint is a witnessed position where this
source's filament tip has cleared the shared merger so another source can enter without obstruction.
Measure along the actual filament route between those references, including the merger geometry;
a straight-line distance between the head and hub is insufficient.

Have the operator clear and secure the path before measuring. Where the geometry can be exposed
without powered motion, use the actual tube path or a marked filament with a physical datum that
can be inspected. Record how the clearing-edge location and merger-clear position were identified.
If either is inaccessible or the switch transition cannot be related to a physical mark, record an
estimate with its uncertainty; do not present it as a measured distance. Do not infer the datum from
an unobserved buffer release or push filament against a loaded source to create one.

Keep these values separate in the worksheet:

| Field | Operator entry |
| --- | --- |
| Printer, head, source unit/slot, source UID and firmware | |
| Routing and merger geometry / photograph or physical marks | |
| Witness for inlet clearing-edge reference | |
| Witness for source tip being fully clear of shared merger | |
| Measured route length (mm), measurement method and uncertainty | |
| Deliberate clearance margin (mm) and reason | |
| Proposed source `path_clear_mm` = route length plus margin | |
| Configuration revision and deployed code/process ID for validation | |
| Commanded reverse/clearance totals (not measured motion) | |
| Observed inlet edge, tip clearance, buffer behavior and obstruction check | |
| Final operator assessment and per-source token decision | |

Use the existing supported bounds for `path_clear_mm` (1..1000 mm); refuse an unsupported distance
rather than silently clamping it. The margin covers the observed reference uncertainty and required
clearance; it is not an allowance to continue retracting after a fault. A measured route length does
not establish that the ACE executes the requested length, especially at its remembered endpoint.

## Validate the recipe for each source

Use only the already reviewed, operator-supervised qualification/recovery procedures to withdraw
filament. Establish the fresh qualified inlet-clear edge and physically witness the source tip as it
clears the merger. Record commanded travel separately: the D16 trials showed that a long bounded
rollback can stop short. If the hardware short-stops or the movement is not repeatable, keep the
source unqualified and use explicit supervised clearing; do not compensate by granting a token.

Before an automatic swap is qualified, the operator must accept the exact source recipe and observe
that it leaves the shared route unobstructed for the destination filament. Do not authorize a new
source feed while clearance is ambiguous. Keep the head unknown and follow the existing
stop/abort/recovery paths on a fault or uncertain motion; a clear inlet alone cannot establish that
the hub is clear. Record confirmation at the nozzle separately from inlet arrival when validating
the destination load.

The operator may enter a reviewed measured distance and margin into that source's configuration and
record `path_clear:<unit>:<slot>` after accepting its supervised recipe. Shared head-side geometry
can inform another source's estimate only after the actual routing is checked; never copy its token
or passed result automatically. Each source needs its own clearance validation.

## Future collision-based measurement

No `measure_path` command is available from this procedure. Before adding one, review all of:

- A witnessed physical datum after clearing source A and allowing source B's buffer to relax.
- Exclusive reservations for both sources, the shared head and printer motion for the entire trial.
- Frozen topology, identities and sessions, bounded per-command/cumulative motion and no repeated
  pushes after operator-observed compression.
- A qualified fresh inlet edge, separately reported commanded travel and resolution, and an explicit
  operator assessment for each source's final clearance recipe.
- Abort/restart recovery that loses continuation and never automatically resumes collision motion.

Without the datum, report only an uncertain estimate. Neither an operator compression observation
nor a motor-completion event turns commanded steps into a physical distance measurement.
