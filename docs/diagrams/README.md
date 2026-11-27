# openACE diagrams

Start with the [diagram index](index.html), or go directly to the
[swap and recovery guide](openace-recovery-catalogue.html).

The guide separates **current behaviour**, **proposed recovery**, and the **historical failure audit**.
You do not need to read the entire catalogue to understand a swap. Expand or search its technical
sections only when you need a failure ID or implementation detail.

## Recommended reading order

| Question | Page | Scope |
|---|---|---|
| What happens during a normal swap? | [Overview](openace-recovery-overview.html) | Five stages; current audit baseline |
| How does old filament leave? | [Unload](openace-recovery-unload.html) | Disengage from the head, then withdraw past the hub |
| How does new filament arrive? | [Hub load](openace-recovery-adaptive-load.html) | Approach and inlet evidence |
| What finishes the load? | [Capture and purge](openace-recovery-load-finish.html) | Verification is observational today |
| What happens after a pause? | [Pause / RESUME](openace-recovery-pause-resume.html) | Current successful path; known gaps called out |
| How should recovery change? | [Recovery contract](openace-recovery-contract.html) | Proposed; operator decisions pending |
| What makes a contact retry safe? | [Bounded retry](openace-recovery-contact.html) | Proposed; incoming source clears first |
| What works now? | [Status](openace-status.html) | Implementation and hardware evidence as of 2026-09-29 |
| What gets built next? | [Recovery roadmap](openace-roadmap.html) | Tracks 1–6 and independent hardware gates |
| Which software owns what? | [Implemented architecture](openace-asbuilt.html) | Simplified component contracts, not an exhaustive import graph |
| What architecture remains planned? | [Target architecture](openace-target-architecture.html) | Implemented foundations versus remaining extraction |
| How does a print get its map? | [Mapped start](openace-job-start.html) | Implemented command contract; retired commands removed |

Sequential arrows without labels mean “next successful stage”; they do not encode a hidden retry or
an unconditional permission to move. Failure handling is described on the separate recovery page and
in the catalogue. Each detail omits unrelated branches deliberately.

Current recovery flow pages summarize the deployed `2e27bdc` catalogue baseline. Subsequent document
commits and uncommitted position-ledger work are not silently described as deployed fixes. The
[recovery-track index](../design/2026-09-29-recovery-tracks/00-README.md) governs proposed changes;
its operator decisions are not treated as approved by these diagrams.

## Historical pages

The [original architecture sketch](openace-proposed.html),
[September 20 swap](openace-filament-swap.html), and
[September 20 unknown-position flow](openace-adaptive-hub-flow.html) remain at their old paths for
existing links. Their titles and notices explicitly mark them historical. In particular, blind
pre-clear and extra occupant extension are not current repair instructions.

[September 18 audit](review-2026-09-18.md) is historical.
[September 29 refresh evidence](review-2026-09-29.md) records this update's checks and hashes.
[Archify demo](archify-demo.html) is upstream's example, not an openACE design.

## Open from Windows

Paste this in Chrome's address bar, or use Ctrl+O:

```text
\\wsl.localhost\Ubuntu-24.04\home\anselor\source\openACE\docs\diagrams\index.html
```

The HTML works from local files without a web server. The index and catalogue use relative clickable
links. Individual Archify viewers provide zoom, search, themes and export; use the browser Back button
to return to the guide. Markdown links open the editable source documents.

## Regenerate and validate

The project-local renderer remains **Archify 2.16.0** at `.agents/skills/archify`;
`.claude/skills/archify` links to it. Use the installed skill before authoring. Editable JSON lives
beside the generated HTML. Diagrams are static by default. Keep proposals visibly separate from
implemented and hardware-observed facts.

Run from the repository root; substitute the type and filename:

```bash
node .agents/skills/archify/bin/archify.mjs validate workflow docs/diagrams/openace-recovery-overview.workflow.json --quality showcase --json
node .agents/skills/archify/bin/archify.mjs deliver workflow docs/diagrams/openace-recovery-overview.workflow.json docs/diagrams/openace-recovery-overview.html --quality showcase --json
ARCHIFY_CHROME="$HOME/.cache/ms-playwright/chromium-1228/chrome-linux64/chrome" \
  node .agents/skills/archify/bin/archify.mjs visual-check docs/diagrams/openace-recovery-overview.html --json
```

A successful delivery requires all nine artifact checks and zero composition errors/warnings.
`visual-check` captures four desktop sizes in light/dark; inspect the screenshots as well as the
containment receipt. Its automated `visualReview: pending` field is not a human visual approval.
The browser cache path may change after a Playwright update.

The index and catalogue are hand-authored navigation/reference HTML, not generated Archify diagrams.
They intentionally scroll vertically, and have separate link, search and responsive-layout checks.
No printer commands or production tests are needed to regenerate documentation.
