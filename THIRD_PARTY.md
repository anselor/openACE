# Third-party provenance

This document records where openACE's code came from, what licence each source carries, and what
was and was not ported. It reconciles per-file header notices (task 3) with the actual upstream
grants, and is the table a reviewer checks each ported file's header against.

## 1. openACE's own licence

openACE is **GPL-3.0-or-later**, declared in `pyproject.toml` and with the full text at `LICENSE`
(added `e05c980`). This is the grant every ported file must be compatible with. multiACE's
GPL-3.0 is compatible with it; ACEResearch's CC0 is more permissive than it and imposes no
additional constraint.

## 2. Upstream sources

### multiACE

- **Licence:** GPL-3.0.
- **Pin:** local checkout HEAD `c4365cb4d5a20a8f058df016f8eb1b6925604eb3` (`~/source/multiACE`).
- **Declared lineage** (per multiACE's own README, provenance only — not a verified
  line-by-line ancestry for every function): SnapACE (U1 integration ancestor) -> DuckACE
  (utkabobr; original Klipper ACE Pro/V1 driver) and ACEResearch (printers-for-people; original
  ACE protocol research and V1 emulator) for ACE/V1 support; ACE 2/V2 firmware-updater work
  credited to hakimio.
- Its serial/socket bridge lives at `multiace/tools/multiace_v2d.py`.
- Not vendored into this tree: openACE ports specific files/functions from it (table below), it
  is not copied wholesale.

### ACEResearch

- **Licence:** CC0 (`third_party/aceresearch/LICENSE.CC0.txt`), **except** the `mjson` library it
  bundles under `tests/`, which carries its own MIT licence and is identified separately here
  rather than folded into the CC0 statement. `mjson` is not vendored by this task (only
  `emulator/` was copied; see below), so no MIT-licensed file is present under `third_party/`.
- **Pin:** commit `d7145cf57ede717a8d92506ea8acc05371e99e26`.
- **Vendored at:** `third_party/aceresearch/` (this task). Source:
  `https://github.com/printers-for-people/ACEResearch`.
- **Files copied and their sha256** (computed from the pinned checkout, verified equal to the
  files now under `third_party/aceresearch/`):

  | File | sha256 |
  |---|---|
  | `third_party/aceresearch/emulator/main.py` | `6f6add032b54252595c39bbfe2b45c2c98a3139391a0f65c8a4b5d501194a0b7` |
  | `third_party/aceresearch/LICENSE.CC0.txt` | `a2010f343487d3f7618affe54f789f5487602331c0a8d03f49e9a7c547cf0499` |

  `emulator/main.py` carries its own header: `SPDX-License-Identifier: CC0` /
  `SPDX-FileCopyrightText: Copyright 2024 Jookia`.

  Not vendored: `photos/`, `raw_data/`, `tests/` (including `mjson.c`/`mjson.h`), `diagrams/`,
  `HARDWARE.md`, `PROTOCOL.md`, `README.md`, `cleanup.sh`, `.clang-format`, `.gitignore` — the
  brief calls for the emulator only. The vendored tree is not modified: task 8 drives it from
  outside, through an isolated `XDG_RUNTIME_DIR`, so no upstream patch is needed.

## 3. What is ported, per file

Revision-qualified as `multiace@c4365cb:<path>`.

| openACE file | Ported from | Notes |
|---|---|---|
| `openace/protocol/v1.py` | `multiace@c4365cb:multiace/klipper/extras/ace_protocol_v1.py` | phase 1; receive-side CRC and end-marker validation added; `encode` raises `CrcCollision` instead of mutating the request id. |
| `openace/protocol/v2.py` | `multiace@c4365cb:multiace/klipper/extras/ace_protocol_v2.py` | phase 1; unknown methods raise `ProtocolError`; raw diagnostic passthroughs omitted. |
| `openace/transport/discovery.py` | `multiace@c4365cb:multiace/klipper/extras/ace_protocol.py` `_read_usb_ids` | the sysfs walk only; the sort-by-path identity model is explicitly **not** ported. |
| `openace/transport/serial_port.py` | the `SERIAL_KWARGS` of both `ace_protocol_v1.py` and `ace_protocol_v2.py` | V1's `timeout=0` changed to a short blocking timeout, because openACE reads V1 on its own thread. |
| `openace/transport/session.py` | **reference architecture, not a port** | multiACE's reader/writer threads and `send_request_to` correlation informed the shape; its unbounded queues, shared callback/protocol state and worker-side failure-flag mutation are not reproduced. The file's own header says so rather than claiming a lineage the code does not have. |

Tasks 4, 5 and 8 write the header docstrings for the files above as they land; this table is what
those headers are reviewed against.

## 4. What is excluded and why

Excluded from porting, with rationale cited from `docs/research/phase3-source-selection.md`
section 1 for each:

- multiACE's application layer, web UI and backend.
- Preflight and slicer-output rewriting.
- The four-head assumption.
- The `ACE_*` command surface.
- The vendor-module patches: `filament_feed_ace.py`, `filament_switch_sensor_ace.py`,
  `kinematics/extruder_ace.py`.
- The U1 installer.
- `ace_bg_swap.py`.
- The `dwell()`-based completion detection.
- The heartbeat's auto-load-on-insertion policy.
- The `set_feed_check` write `_open_ace` performs at connect time (read-only bring-up excludes
  upstream initialization writes; see task 5, and
  `docs/research/phase3-source-selection.md` section 8 item 3).

## 5. The V2 gap, stated plainly

No upstream ACE 2 emulator exists. openACE's V2 device simulation (`tests/emulator/`) shares
openACE's own codec, so it cannot serve as independent protocol validation. An independently
written V2 emulator, or hardware captures, remains owed. This is a recorded limitation of the
evidence, not something this phase closes (global constraint 7: a simulator that shares our codec
never qualifies the protocol).

## 6. Fixtures with upstream provenance

- `tests/fixtures/v1/aceresearch_get_status.json` — the pinned emulator's fixed `get_status`
  reply, copied verbatim from `emulator/main.py:process_frame` at the pin above. It is upstream's
  idea of a V1 status frame, not a hardware capture, and notably contains no per-slot
  `slot_status` — the evidence behind resolving V1 motion at the unit level rather than per slot.

## 7. Corrections reconciled by this task

- **V1's CRC.** `openace/protocol/v1.py:calc_crc` was described in the source memo as an unnamed
  custom CRC. It is **CRC-16/MCRF4XX** (check value `0x6F91` for `"123456789"`) — the same
  algorithm `openace/protocol/v2.py:crc16_kermit` implements as a bit loop under a misleading
  upstream name (and the same algorithm the pinned ACEResearch emulator's own `calc_crc` computes,
  per its comment `# Calculates CRC-16/MCRF4XX on a bytearray`). Both generations use one CRC;
  only the framing around it differs. Pinned by
  `tests/protocol/test_v1.py::test_the_v1_crc_is_crc16_mcrf4xx_and_matches_the_v2_implementation`.
