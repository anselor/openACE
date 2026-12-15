> **Replaced 2026-12-15 by the tackdown board** (`tackdown/` in the main checkout, web page http://127.0.0.1:8737/p/openace/). Every task was imported as a card titled with its old id (for example `RB-31 ...`). This file and `status.json` are frozen and no longer updated.

# openACE release tracker

Run `python3 -m http.server 8766 --bind 127.0.0.1 --directory docs/release-tracker` from the repository root. Open <http://localhost:8766/>.

Update `status.json` after a meaningful result. States: `working` (in progress), `verify` (built and tested off the printer, awaiting a printer check), `todo`, `blocked`, and `done` (seen on the printer, demonstrated scope only).

Structure: `releases` (R0, R1, Later; each with `milestones` that group `epics`), `epics` (major items, stable ids `EP-xx`, each listing its task ids), `tasks` (stable ids such as RB-25, UX-11, ID-01; each carries `release`, `epic`, and `joint: true` when the WM+ tracker shares it), and `owner` (the short "needs the owner" list). Every task belongs to exactly one epic. Ids never change or get reused, so the WM+ tracker can link `http://localhost:8766/#<ID>` instead of copying rows. Completion is the share of items `done`. Update the timestamp and cite concrete evidence. A green emulator result must not close a physical acceptance task. Put printer observations in the record only after a separate deliberate check. The board itself is read-only and serves only this directory.

Use focused regression and related tests for individual fixes. Collect changes into a
qualification batch, then run the full upstream-emulator suite once for that exact
batch and group its printer deployment and hardware checks. Record which changes
and paired WM+ build each result covers.

`wmplus` (on a task or epic) lists ids on the WM+ tracker (http://localhost:8765/#<ID>) that cover the same work; the page links them.
