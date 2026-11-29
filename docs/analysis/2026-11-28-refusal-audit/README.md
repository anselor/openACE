# Refusal audit, 2026-11-28

Every place openACE can refuse to act, fail an operation or end one early, read against the owner's
rules (nothing kills a print; retry then pause; no strict bands; trust the head sensor; no
proof-of-state gates; never pull filament out of the ACE; obey stop). Read-only: nothing here was
run on hardware. Six reports, one per area, written against commit 0d4f5cd.

| report | keep | soften | remove | unsure |
|---|---|---|---|---|
| select.md (load/unload/retry flow) | 44 | 26 | 3 | 5 |
| coordinator-motion.md (feed/retract primitives, assist, recovery) | 38 | 46 | 10 | 6 |
| host-a.md (host: start-up, edits, dryer) | 26 | 17 | 3 | 1 |
| host-b.md (host: print lifecycle, pause/resume) | 30 | 27 | 4 | 4 |
| target-and-config.md (ZR-Ultra layer, ACE driver) | 29 | 21 | 4 | 5 |
| editing-and-qualify.md (edits, RESUME admission, qualification) | 43 | 37 | 14 | 2 |
| total (445) | 210 | 174 | 38 | 23 |

Classes: keep = prevents physical harm or is plain input validation; soften = real condition, wrong
response; remove = bookkeeping, proof-of-state, strict band or leftover; unsure = needs a fact the
reader did not have. Three top findings were checked against the code by hand (capture failures
bypass the retry loop; "Repair the implementation" after one internal error; "restart the job"
after one interrupted vendor RESUME).
