# multiACE research for openACE

Research date: 2026-09-07. Author: Codex. Source snapshot: local `~/source/multiACE`, branch `upstream-fixes`, commit `c4365cb4d5a20a8f058df016f8eb1b6925604eb3`. This is source analysis, not hardware validation. Findings describe this checkout, not a promise about another release. Cross-review pending.

## What can be reused

multiACE contains both ACE Pro and ACE 2 Pro protocol implementations, multi-device transport/recovery, feed assist, RFID/filament metadata, drying, and substantial Snapmaker U1 load/unload/swap handling. Its topology and printer integration are less general than the requested openACE model. Reusing it does not require adopting its web preflight, but reusing the whole executor also imports its U1 assumptions.

The [project README](https://github.com/decay71/multiACE/blob/main/README.md) credits SnapACE as its foundation, DuckACE and ACEResearch for ACE Pro research, and hakimio for ACE 2 support. The local README's License and Credits sections contain the same attribution. This establishes declared provenance; it does not establish a line-by-line ancestry for every function.

Relevant upstream sources:

- [SnapACE](https://github.com/BlackFrogKok/SnapACE): U1 integration ancestor.
- [DuckACE](https://github.com/utkabobr/DuckACE): Klipper ACE Pro driver; its README also documents the original unit's USB connection.
- [ACEResearch](https://github.com/printers-for-people/ACEResearch): original ACE protocol research and emulator sources.
- [hakimio ACE 2 firmware updater](https://gist.github.com/hakimio/39c71fa7174e699c6470b7c79323b189): linked by multiACE for firmware updates; this is an updater reference, not a verified standalone origin for all of multiACE's V2 driver code.

The local top-level and `multiace/` license files contain GPL v3 text; the README identifies the project as GPL-3.0. Preserve source attribution and license notices when selecting reusable files. A final openACE license choice has not been made.

## Serial and protocol boundary

All paths below are relative to `~/source/multiACE/multiace/`.

| Layer | Source and behavior |
|---|---|
| Interface | `klipper/extras/ace_protocol.py`, `AceProtocol`: discover devices, open serial transport, encode requests, decode frames, provide handshake/default status. USB discovery walks sysfs ancestors, including USB serial adapter layouts. |
| ACE Pro V1 | `ace_protocol_v1.py`, `AceProtocolV1`: USB VID:PID `28e9:018a`, default 115200 baud, JSON requests framed by `FF AA`, little-endian payload length, payload CRC, and `FE`. Request length limited to 1024 bytes; receive payload limit 2048. |
| ACE 2 V2 | `ace_protocol_v2.py`, `AceProtocolV2`: default USB VID:PID `1a86:55d3`, optional extra USB IDs, 230400 baud. Binary command/sequence/flags header, protobuf-style payload, CRC, `FE` trailer. Receive payload limit 100 bytes. |
| Common commands | V2 `_method_to_v2()` adapts V1-style methods such as `get_status`, `feed_filament`, `unwind_filament`, `start_feed_assist`, `drying`, and `get_filament_info` into V2 commands. `_v2_response_to_v1()` produces the common response shape. |
| Transport management | `ace.py`, `_open_ace`, `send_request_to`, `_process_data_for`, `_make_heartbeat_tick_for`: per-device serials, protocol objects, request IDs, queues, status caches, callbacks, heartbeats, reconnect/recovery. V2 opens asynchronously and uses reader/writer threads bridged back to Klipper's reactor. |
| Additional tool | `tools/multiace_v2d.py` is a serial/Unix-socket bridge. The inspected `ace.py` transport uses direct serial; the existence of this script does not make it a mandatory runtime dependency. |

V2 exposes additional humidity, temperature, feed telemetry, filament identification, and raw diagnostic commands. Its status distinguishes slot motion/error state from filament presence/identification, then adapts it to common status. Each unit has four slots.

Review concerns for reuse, directly visible in the source:

- V1 transmit computes the payload CRC at `ace_protocol_v1.py:60` (recomputed at line 67 after an ID change), appends it at line 72, and appends the end marker at line 73. Receive `decode_frames()` (lines 76–105) finds the preamble and checks length, then extracts the payload and discards the whole frame at lines 97–98 before parsing JSON at line 100. It **does not read or validate the received CRC or end marker**. V2 validates both. Do not assume equal receive-integrity behavior.
- V2 maps an unknown high-level method to `GET_STATUS`, with a log message. A future adapter should not mistake that response for successful execution of an unsupported requested operation.
- Connection ordering and device indexes are derived from discovered serial paths and caches. openACE needs stable configured unit identity across disconnect/reconnect and USB topology changes.
- The README specifies ACE 2 firmware 1.1.31. Treat this as the inspected project's requirement; support for the user's actual firmware and cable/adapter remains to be established.
- Capacity statements differ: `ace_device_count` allows 1–8, while portions of the README and preprocessor describe four units/16 colors. Separate transport count, supported topology, and sliced-tool limit.

## Units, slots, heads, and loaded state

`ace.py` uses numeric device indexes and **hardcodes four physical heads; this is not a configurable head-count option**. Examples are the per-head configuration loops at lines 227, 234, 252, and 256, plus `cmd_ACE_SWAP_HEAD`'s `HEAD=0..3` validation at lines 7600–7601. The separate `ace_device_count` option controls units, not heads. `_head_source[head]` records the loaded ACE index and slot, with metadata and load-failure state. Device presence, slot metadata, loaded identity, and currently active device are distinct pieces of state.

Two active wiring modes matter:

| Mode | Mapping rule | Gap for openACE |
|---|---|---|
| `multi` | The usual virtual-tool convention is `T = ACE * 4 + head`; slot equals head. Multiple ACE units supply alternative filaments for each corresponding head. | Does not express arbitrary slot-to-head assignments. |
| `head` | Each ACE-driven head is assigned one ACE, and may use that ACE's slots. Other heads may retain stock feeders or manual feed. | `ACE_SET_HEAD_FEEDER` and `ACE_SET_HEAD_ACE` enforce exclusive ownership: one ACE feeds one head. A 2/2 or 3/1 slot partition across heads is outside this model. |

Evidence: `ace.py:5833` onward (`head_is_feeder`, `head_uses_ace`, `head_ace_for`, `_head_for_ace`, head mapping commands); `cmd_ACE_SWAP_HEAD` at line 7587 checks head-mode ACE ownership. Low-level commands accepting `HEAD`, `ACE`, and `SLOT` do not establish that every combination is supported end to end.

`cmd_ACE_SWAP_HEAD` skips physical swapping when `_head_source` already matches the ACE/slot and has no `load_failed` flag. The no-swap branch may still heat, check flow, or clean after recovery; it is not necessarily a side-effect-free return. A filament sensor with no trusted source identity is treated as a ghost head and a swap is refused. This is useful precedent for separating “filament present” from “known correct filament loaded.”

State is persisted through `[save_variables]`, including active device, per-head source, manual/feeder flags, and per-head ACE ownership. Mapping setters reject changes to loaded heads. Reusing these invariants is more important than retaining the exact storage format.

## Klipper integration and public controls

`install_multiace.sh` copies the following:

- `ace.py` and the three `ace_protocol*.py` files.
- `filament_feed_ace.py` and `filament_switch_sensor_ace.py`.
- `ace_bg_swap.py` and `ace_tipform.py`.
- `kinematics/extruder_ace.py`, extended config, mode-switch script, and variable defaults.

The installer backs up stock filament-feed, switch-sensor, and extruder files; the mode-switch machinery activates the ACE variants. It assumes `/home/lava`, Snapmaker config paths, and the U1's four-head ecosystem. It also includes platform-specific changes such as raising a lower `TRSYNC_TIMEOUT` to its selected floor. This is not a generic “drop one extra into any Klipper” installation.

The executor references U1 objects and commands such as `filament_motion_sensor e<n>_filament`, `print_task_config`, `machine_state_manager`, stock feeder channels, and `SM_PRINT_PREEXTRUDE_FILAMENT`. Porting to the ZR-Ultra requires a printer adapter for selection/parking, sensors, temperature, load/unload, tip forming/cutting, purge/wipe, and pause/resume behavior.

Useful command families registered in `ace.py:593` onward:

| Purpose | Commands |
|---|---|
| Operation | `ACE_LOAD_HEAD`, `ACE_UNLOAD_HEAD`, `ACE_SWAP_HEAD`, `ACE_UNLOAD_ALL_HEADS`, `ACE_PRELOAD` |
| Feed/dry | `ACE_FEED`, `ACE_RETRACT`, `ACE_ENABLE_FEED_ASSIST`, `ACE_DISABLE_FEED_ASSIST`, `ACE_START_DRYING`, `ACE_STOP_DRYING`, `ACE_DRY` |
| Mapping/state | `ACE_SET_HEAD_MANUAL`, `ACE_SET_HEAD_FEEDER`, `ACE_SET_HEAD_ACE`, `ACE_SWITCH`, `ACE_HEAD_STATUS`, `ACE_LIST` |
| Diagnostics | `ACE_USB_STATS`, `ACE_DEBUG`, `A_STATUS`, `A_FILAMENT`, `A_FEED`, `A_ROLLBACK`, `A_RAW`, and other `A_*` V2 diagnostics |

Optional background swaps are experimental and specifically associated with per-head wiring. Do not infer that a shared ACE can swap one head's filament while safely assisting another; resource concurrency for the requested arbitrary partitions needs explicit validation.

## Moonraker surface: a client service, not a bundled component

No Moonraker component implementing AFC/Happy Hare inventory was found in the inspected tracked `multiace/` tree. The web backend is a separate FastAPI process (`web/backend/main.py`), using Moonraker at `http://127.0.0.1:7125` by default. It queries Klipper objects, submits G-code, uploads files, and listens over Moonraker WebSocket. The frontend is Vue, proxied under `/multiace/`.

`ace.py:get_status()` at line 9558 exposes a Klipper `ace` object with `api_version` (currently 1), `active_device`, `device_count`, `mode`, `head_source`, `head_manual`, `head_feeder`, `head_ace`, `swap_phase`, `last_swap_result`, `event_seq`, `swap_in_progress`, and `aces[]`. Each unit reports connection/protocol, dryer/temperature/humidity, gate/feed-assist state, and slots with material/color/RFID metadata. Standard Moonraker object query/subscription can transport this status; it is not itself the `lane_data` or `mmu` shape Orca expects.

The separate web API includes `/api/state`, `/api/aces`, macro execution/queue endpoints, configuration editing, slot overrides, saved loadouts, head mapping setters, and `/api/preflight/*`. The mapping endpoints forward commands to Klipper. This is useful precedent for non-file-editing configuration, but not an AFC/HH topology-editing standard.

## Exactly what preflight replaces

The Python engine is `tools/post_process_virtual_toolheads.py`; `web/backend/preflight_core.py` shares its orchestration between the backend and browser Pyodide worker. CLI postprocessing can overwrite the slicer output in place. Browser/backend preflight creates processed output and uploads/starts it through Moonraker. A web visit is therefore not the only existing workflow, but rewriting remains central to these automatic workflows.

`rewrite_pipeline()` at `preflight_core.py:507` selects live-loadout matching, user assignment, or swap/layer optimization; applies remapping; rewrites commands; and injects initial loading. More specifically:

1. Parse filament colors/materials, tool-change events, and optionally layer/time information; match live RFID/manual slot metadata or propose a rearranged loadout.
2. In multi mode, map virtual `T4..T15` to physical `T(n % 4)` followed by `ACE_SWAP_HEAD HEAD=n%4 ACE=n//4 SLOT=n%4`. Track loaded state to remove repeated swaps and inject swaps back to the primary ACE when needed.
3. In head mode, resolve every assigned sliced tool to a pinned head or `(head, ACE, slot)` destination. Emit physical selections plus the appropriate swap, deduplicated per head.
4. Rewrite explicit `M104/M109 T<n>` heater targets to the physical head. Remove or remap Snapmaker pre-extrusion calls and manage first-use priming.
5. Inject initial auto-load around the print-start sequence, coordinate retraction/anti-ooze behavior, optionally add pickup cleaning, and emit parked-head background-swap preparation using future tool usage.

Sources: `rewrite()` at line 6, `apply_remap()` at 1775, `rewrite_head_mode_to_file()` at 947, streaming `rewrite_to_file()` at 2399, and `inject_auto_load_to_file()` at 2596. The source relies on Snapmaker-flavored G-code and `; Change Tool ...` comments in several paths; it is not a generic G-code interpreter.

For openACE, removing file rewriting therefore means moving routing, trusted loaded-state checks, initial loading, and appropriate thermal/purge coordination to runtime and/or ACE-aware slicer output. Registering `T<n>` alone does not replace all of that behavior. Swap optimization and speculative background preparation can be deferred without preventing ordinary runtime selection.

## Independent recommendations and unresolved questions

Recommendations, not consensus decisions:

- Reuse/adapt the protocol files and proven transport/recovery behavior. Isolate printer-specific execution behind adapters; do not copy the U1 installer as the general installation model.
- Model configured destinations explicitly as stable `(physical head, ACE unit, slot)` identities, with separate job-level sliced-tool aliases and per-head loaded identity.
- Publish a narrowly documented inventory compatibility surface, while exposing openACE topology/capabilities separately. Do not label the system fully AFC- or HH-compatible merely because Orca can read its filament colors.

Questions to converge with the user: actual ACE generations/firmware/connections; the splitters and sensors for 2/2 and 3/1 routing; whether multiple units may feed one head; whether direct/manual spools are included; required printer firmware/forks; unload/cut/tip/purge hooks; max unit and alias counts; and whether background swaps/runout substitution are first-release requirements.

Adjacent checkout triage: `~/source/klipper_ams` currently contains a Bambu peripheral bridge design document. `~/source/nozzlebuddy` is a broader filament/profile conversion application; the quick scan did not establish an ACE driver or Happy Hare fork there. The untracked `multiACE/gateway/` scan found only Python bytecode cache files, so it is not used as source evidence.
