# Architecture diagrams

Use [Archify](https://github.com/tt-a1i/archify/releases/tag/v2.16.0) to visualize and review openACE designs. The project-local installation is stable **v2.16.0**, installed from `tt-a1i/archify`, path `archify`, tag `v2.16.0` using a release-source download. Node.js >=18 is required; the packaged renderer needs no npm install.

## Agent setup

- Codex: `.agents/skills/archify/SKILL.md`.
- Claude Code: `.claude/skills/archify` links to the same installation.
- Both agents should read that skill when creating or revising diagrams. Keep editable JSON and generated standalone HTML together here. Label proposed architecture as proposed until accepted; diagrams should reflect the design discussion rather than silently decide it.

Ask either agent: **“Use Archify to draw the proposed openACE architecture.”** For interactions, ask for a sequence diagram; for load/recovery states, ask for a lifecycle diagram.

## Viewing from Windows

- [Unknown positions](openace-adaptive-hub-flow.html): as deployed 2026-09-20 — heat, retract each source 50 mm (the one that clears the inlet is the occupant), roll the occupant back by the saved clearance, discover one source at a time; budgets exhausted PAUSE the print.
- [Normal filament swap](openace-filament-swap.html): as deployed 2026-09-20 — tip-shape unload A with rollback assist, retract the head's saved clearance in one measured command, load B with a fast leg then the auto-advance; a stalled B retreats before A goes further; in-print failures PAUSE and RESUME redoes the swap first. Validated live on the ZR-Ultra (17-swap print).
- [Section 1 architecture](openace-proposed.html): accepted module layout and hardware feedback interfaces.
- [Section 3 mapped print start](openace-job-start.html): the approved Orca/Moonraker job-start sequence.
- [Current deployed architecture](openace-asbuilt.html): the merged module structure (extra, runtime, coordinator, drivers, transport, ZR-Ultra actions) with views for the command path, configuration, abort/stop evidence, and what is verified versus pending on hardware.
- [Status by phase](openace-status.html) and [roadmap](openace-roadmap.html): merged implementation versus partial hardware acceptance, reviewed 2026-09-18.
- [Latest diagram audit](review-2026-09-18.md): evidence, remaining hardware checks, validation and exact delivered hashes.

For any diagram, use the Windows path below with the corresponding HTML filename. During review, the updated copies are under `.worktrees/unload-tip/docs/diagrams/`; they replace the main-checkout copies only after merge.

[Open the bundled Archify demo](archify-demo.html). This is upstream's sample web application, used to verify the installation; it is not an openACE design.

Open this path in Windows Chrome (Ctrl+O or paste into the address bar):

```text
\\wsl.localhost\Ubuntu-24.04\home\anselor\source\openACE\docs\diagrams\archify-demo.html
```

The HTML is self-contained. No web server is needed. The viewer provides themes, diagram navigation, and an Export menu.

## Authoring commands

Run from the openACE root, replacing `name` and the diagram type as needed:

```bash
node .agents/skills/archify/bin/archify.mjs doctor
node .agents/skills/archify/bin/archify.mjs validate architecture docs/diagrams/name.architecture.json --quality showcase --json
node .agents/skills/archify/bin/archify.mjs deliver architecture docs/diagrams/name.architecture.json docs/diagrams/name.html --quality showcase --json
```

For automated browser checks in this WSL environment, an existing Playwright Chromium was verified:

```bash
ARCHIFY_CHROME="$HOME/.cache/ms-playwright/chromium-1228/chrome-linux64/chrome" \
  node .agents/skills/archify/bin/archify.mjs visual-check docs/diagrams/name.html --json
```

That cache path may change after a Playwright update. It is separate from Windows Chrome, which is used for interactive viewing. `visual-check` produces browser measurements and screenshots; inspect screenshots separately before claiming visual review.

## Installation verification

Verified on 2026-09-12 with Node.js v22.22.0:

- `doctor`: all checks passed.
- Bundled architecture example: 9/9 showcase checks, zero errors and warnings; successful deterministic delivery.
- Browser verification of the delivered demo bytes: passed at 1440×900, 1600×1000, 1920×1080, and 2048×1320, with light/dark captures. Large light-theme screenshot inspected.
- Demo JSON/HTML hashes and delivery checks are recorded in `archify-demo.receipt.json`. Browser captures from setup remain under `/tmp/openace-archify-setup-v2.16.0/` and can be regenerated with the command above.

The bundled skill retains its MIT license and third-party notices. Updates should be deliberate so both agents use the same version.
