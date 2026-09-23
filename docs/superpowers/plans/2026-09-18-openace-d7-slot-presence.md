# D7: a non-RFID spool reads "unknown", and openACE called that "no spool"

Status: D7 merged at `8bfc39a`; omitted-default follow-up implemented for review (Codex's four points from the D7 discussion are the rulings
below). Branch `d7-presence`, base main `bf1c3e6` + `1abcb88` (the slot diagnostics).

## Evidence (ZR-Ultra, ACE 2 fw V1.1.31, 2026-09-18)

`OPENACE_QUALIFY ... STAGE=begin` was refused at its first guard, "no spool present in ace0:0", with a
Wondermaker PLA+ spool (no AnyCubic RFID tag) loaded in slot 0. The slot report published by `1abcb88`
reads, from the device's own status: slot 0 `filament: "unknown"`, `slot_state: "ready"`, `motion:
idle`; slots 1-3 `filament: "empty"`. multiACE `c4365cb` (`ace.py:4971-4978`, `:4349`, `:7697`,
`:7890`) treats every non-`empty*` status, `"unknown"` included, as available filament and loads from
it. So ACE 2 filament state 1 = **filament present, not identified by RFID** on this unit/firmware -- and openACE had no positive mapping for it.

## Rulings

R1 **Codec keeps the wire value.** `openace/protocol/v2.py::_decode_status` adds to each slot entry
`filament_state` (the raw integer, or `None` when the field is absent) and `filament_word`
(`FILAMENT_STATES.get(value)`, `None` when unrecognised), and stops fabricating: a MISSING filament
field is `None`, an UNRECOGNISED value keeps its integer with word `None`, and a PADDED slot (the
device described fewer than four) is marked `padded: True` with both `None`. The V1-vocabulary
`status` word stays for compatibility, computed from the word as today (`identified` -> `ready`), but
nothing downstream decides presence from it any more.

R2 **Presence is a three-valued observation, ACE 2 only.** `openace/drivers/status.py::normalize_v2`
derives `present` from `filament_state`: `0 -> False`, `1/2/3 -> True`, unrecognised/missing/padded
-> `None`; `firmware_identified` (new field on `SlotStatus`, replacing the misnamed `identified`) is
`filament_state == 2`. `_PRESENT` and `normalize_v1` are untouched: no V1 evidence, no V1 change.
`SlotStatus.raw_state` is renamed `motion_word` (it describes motion) and `filament_word` is added.

R3 **`None` is not `False`.** `SlotSnapshot.present` becomes `Optional[bool]` and
`Ace2Driver.snapshot()` passes it through. Every guard that asks about presence requires `present is
True` and refuses otherwise with TWO different messages: `present is False` -> "slot ace0:0 is empty
(the unit reports no filament)"; `present is None` -> "presence of slot ace0:0 is not available (the
unit reported filament state <n>/<word>, which openACE does not map; nothing moves on that)". Sites:
`QualifyMixin` begin/`_move_guard`, `RecoveryMixin.recover` confirm path, and any coordinator select
path that reads `.present` (grep). Both refuse motion; only the first establishes absence.

R4 **Two kinds of identity, named apart.** `SlotSnapshot.identified` (a CONFIGURED identity exists,
`OPENACE_SET_FILAMENT`) is renamed `has_identity`; `SlotSnapshot.firmware_identified` (RFID, from R2)
is added. The slot report shows both. The operator-declared PLA+/220 identity for ace0:0 remains
exactly that; state 1 never invents an RFID identity.

R5 **Tests, codec -> normaliser -> snapshot -> guard**, one case each for wire states 0, 1, 2, 3, an
unrecognised value (e.g. 7), a missing field, and a padded slot; for state 1 assert `present is True`,
`firmware_identified is False`, `has_identity` follows the configured identity, and that the qualify
`begin` guard passes the presence check (fails later only on whatever the sim lacks); for the
unrecognised and missing cases assert `present is None` and the "not available" refusal wording; for
state 0 the "is empty" wording. The emulator (`tests/emulator/ace2_device.py`) gains a way to set a
slot's filament state explicitly so the pty tests cover state 1 end to end.

## Out of scope
`_PRESENT`/V1 semantics; any change to motion; the ACE's insert-time auto-feed (a separate design fact).

## Implementation review refinements

- Malformed wire types and duplicate filament fields provide no presence evidence; the normalizer
  also rejects bool/float/string values. Tests cover these in addition to R5's matrix.
- Ordinary selection checks the destination before any unload and again before its feed. An already
  verified loaded destination does not require a new source-spool observation merely to select it.
- Unknown status samples emit no removal event and do not erase material identity. Explicit empty
  samples still emit removal. Persisted user configuration is separate from transient driver caches.
- Runtime supplies a live configured-identity lookup to the driver. The old driver-local identity
  cache had no production setter; renaming its flag alone would have falsely reported no configured
  identity. The lookup follows transactional store replacement, including after reconnect.
- The R1 missing-value rule is intentionally conservative: omitted enumeration fields remain unknown,
  including if a firmware uses protobuf's omitted-default convention. No new zero inference is made.
- No change to V1 presence semantics, motion qualification, printer configuration, or acceptance rows.

## Follow-up: observed omitted-zero default (supersedes R1's missing-field rule)

After deploying `8bfc39a` and restarting the Klipper process (PID 1443857), the live ACE 2 V1.1.31
reported state 1 for the loaded non-RFID spool; physically empty slots 1–3 omitted the filament
field. User/Claude authorized interpreting this omission as protobuf's zero default for ACE2 only.

A valid **reported slot message** with no filament field now decodes to state 0 / word `empty`.
`filament_defaulted` records that this is a default, not an explicit wire integer. Padded slots,
malformed slot messages, malformed status envelopes, duplicate filament fields, wrong wire types,
and unrecognized numeric states never gain empty evidence. Strict parsing is enabled only for V2
status envelopes and their slot messages; other protocol parsing and V1 semantics are unchanged.

The existing wire-to-guard matrix now expects the omitted field to refuse as **empty**; padding
still refuses as **unavailable**. Truncated-field/envelope regressions distinguish malformed input
from actual omission. PTY and full-extra tests cover omitted zero and retained configured identity.
Acceptance rows record D7's original refusal, the successful `8bfc39a` live read, and the follow-up's
pending hardware re-check separately. No trial/capture/motion success is inferred from these reads.
