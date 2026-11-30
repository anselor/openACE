# Per-slot hub and head distances, learned by discovery (RB-25)

Status: owner design, 2026-11-29. Replaces the per-head "learned hub clearance" and the zero-distance
unload (hardware 2026-11-29: Unload of Head 4 after B1 loaded withdrew only the 25 mm tip-shaping
pulls, recorded the head empty, and A3 then jammed into B1 at the hub). Supersedes the parked
branches wip/rb24-routes and wip/rb24-minimal (read them for ideas only).

## What openACE knows about each slot

Measured from the slot's **resting position** (where the ACE leaves the filament after its own
load: tip held at the unit's feeder), per (unit, slot, head) route:

| Distance | Meaning | Exists for |
|---|---|---|
| `hub_mm` | travel from rest to just short of the shared hub (stall point minus the margin) | slots whose head is fed by more than one slot |
| `head_mm` | travel from rest to the head's filament sensor | every slot |

Persisted with the state store, keyed so a rewire or a replaced unit invalidates the entry (reuse
the existing learned-path fingerprint, but NOT unit/head settings that do not change geometry).
Values are finite, whole mm, sane bounds (e.g. 20..5000). Logged once at info when learned or
corrected ("A2: hub 412 mm, head 1650 mm"). `hub_margin_mm` default 50 (config, whole mm).

## Where filament ends up

- **Swap A -> B on a shared head**: A goes back only to just behind the hub
  (withdraw `head_mm[A] - hub_mm[A] + hub_margin_mm` after tip shaping). Saves time.
- **Explicit Unload** (person's Unload, shared or single-slot head): all the way back to rest
  (withdraw `head_mm[X]`).
- Long withdrawals go in steps (<= 300 mm per ACE command), measured; the head sensor and slot
  flag are watched as today. Never one 1500 mm command.

## Discovery (owner's procedure)

Swap A -> B on a shared head, A in the head:

1. Tip-shape A as today.
2. If `hub_mm[B]` is unknown: advance B until it stalls against A in the shared tube (bounded by
   `head_mm[B]` if known, else the existing feed bound). Back B off `hub_margin_mm`; save
   `hub_mm[B] = stall - margin`.
3. Withdraw A:
   - `hub_mm[A]` and `head_mm[A]` known: to just behind the hub (above).
   - only `head_mm[A]` known: back to rest (`head_mm[A]`).
   - neither known: the existing adaptive learning rollback (today's behaviour, `retract_mm`).
4. Advance B to the head.
   - **B still blocked** before the head: A's hub distance is wrong (A not clear of the hub).
     Back A off gradually (e.g. 25 mm steps) and retry B until B passes; save the corrected
     `hub_mm[A] = head_mm[A] - total_withdrawn_of_A + margin`. Bounded by `head_mm[A]`; past that,
     hand over to the existing retry ladder / hub check.
   - **B reaches the head**: save `head_mm[B]` (from rest: B's total forward travel, including
     the travel before its step-2 back-off).
5. A's `hub_mm` unknown: it is learned naturally on a later swap where A is the incoming slot
   (step 2 with roles swapped). No extra motion is added just to learn it.

Both unknown: the existing "try each until one reaches the head" heuristic resolves them.

## Explicit Unload with unknown `head_mm`

Fall back to the configured `retract_mm` (the normal full rollback, already a config default),
stepped and measured. Never 0. Never report success or record the head empty after a 0 mm
withdrawal. No refusal, no "pull it back by hand" ceremony (owner: go straight to the designed
approach; no ceremony).

## Only first-attempt, from-rest loads set `head_mm`

A load that starts part-way (feeding on an interrupted or stranded record, a reseat, a retry after
a short pull-back, a RESUME redo mid-feed) does not set `head_mm`; it may only confirm or extend
knowledge via the discovery steps above. A later from-rest measurement replaces the old value
(latest wins), so a re-routed tube heals.

## Wording (carried from wip/rb24-minimal)

- Outside a print, an operator stop: "Stopped. Head 4 was not loaded." / "...not unloaded.",
  no pause or attention left behind. Inside a print unchanged.
- Load success console line: "B1 loaded into Head 4" / "Head 2 selected (hand-fed)"; the purge
  note goes to the log only.
- Learned distances are reported in plain words in the log; no screen text change needed.

## Acceptance (hardware)

- B1 loaded into Head 4, then Unload: B1 returns to rest (about its head distance withdrawn, in
  steps), then A3 loads first time.
- First swap A3 -> B1 on Head 4 learns B1's hub distance (log line), second swap pulls A3/B1 back
  only behind the hub.
- A deliberately wrong (too short) hub distance corrects itself on the next blocked load.
