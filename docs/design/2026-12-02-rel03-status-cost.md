# REL-03: printer.openace status cost and lane_data republish (pre-R1 offline part)

Date: 2026-12-02. Branch `wip/rel03` from `wip/int-2` 86214cc. Accepted scope: the three offline fixes
below. Hardware measurements are still to do (last section).

## What changed

1. **Settings sections are no longer quadratic and are cached.**
   - `StateStore.all_setting_origins(kind, keys)` validates the configured registrations once for all
     keys. Before, `_unit_settings_status` called `setting_origins` per setting per unit, and every call
     re-validated every unit: O(units² × settings). `setting_origins` now delegates to it.
   - `_source_settings_status` merges and validates the slot settings once (`effective_source_settings()`)
     and takes a shallow copy per slot. Before, every slot deep-copied and validated all slots: O(slots²).
   - `_settings_status_sections()` caches both sections. The key is the store object, its
     `config_revision`, `self._unit_cfgs`, and `StateStore.settings_inputs()`: registrations, source
     settings, both override sets, the legacy config units, the topology and its unit map.
2. **`_json_safe` builds the path text only when something is dropped.** The path travels as
   `(parent, separator, part)` links. `_json_path_text` turns it into the same text as before
   (`parent[i]`, `parent.key`). Values whose type is exactly `str`, `bool`, `int`, `float` or `None`
   skip the recursive call; the call would have returned them unchanged.
3. **lane_data is republished only when a row can have changed, and never to repeat rows Moonraker
   already holds.**
   - `_PUBLISH_EVENT_KINDS` is now slot inserted, slot removed, slot presence changed, connection lost
     and connection restored. Every other unit event only invalidates the screen status, as it did
     before when it went through `_publish`.
   - For automatic, frequent triggers only (`_publish(verify=False)`), `Publication.publish` skips the
     request when the rows equal the rows Moonraker confirmed for the latest request from the current
     publisher, and publication is "current". The automatic triggers are unit slot events,
     loaded-record changes and unit discovery.
   - All other publishes still send, because the publisher's GET is what finds and repairs rows changed
     in Moonraker outside openACE (a stale row after a boot, another client). These are startup, a unit
     coming up, `CONNECTION_RESTORED`, every command and reset. The first gate run caught this case
     (`test_a_unit_coming_up_republishes_lane_data_from_its_snapshot`).
   - Once the publisher's quick retries (2, 4 and 6 s) are spent, a stale publication retries by itself
     with fresh rows after 30, 60, 120 and 240 s, then every 300 s, until a publish succeeds.
     Previously nothing re-sent until the next trigger. Idle, there are no unit events (with no unit
     connected there are none at all), so a change made while Moonraker was down for more than about
     12 s could stay stale in lane_data, which Orca reads. The retry timer exists only while publication
     is stale, and stopping publication cancels it.
   - The requested and confirmed rows and the stale-retry timer live on the `Publication` instance, so
     the private-reach baseline did not grow.

## Why it is correct

- **Status output is unchanged.** `tests/klipper/test_rel03_status_cost.py` builds printer.openace with
  the cache and again with no cache, using the pre-REL-03 builders copied verbatim. The two JSON strings
  must be equal. This is checked after each of: zero units, unit add, unit setting edit, slot setting
  edit and reset, a second unit with a different slot count, a slot count change, unit removal,
  `OPENACE_RESET_STATE` (which replaces the store), and units declared in printer.cfg (`config` origins).
- **The cache key covers every input.** The sections read only `_unit_cfgs` and the store. Every store
  input is replaced when it changes and never edited in place: edits build candidates from deep copies,
  and `apply_config`, `apply_adoption`, `apply` and `load_document` assign new objects. No production or
  test code mutates them in place (checked with grep). The audit's suggested key,
  `(config_revision, id(_unit_cfgs))`, would not have been enough:
  - `load_document` replaces registrations, source settings and topology without changing
    `config_revision`.
  - `OPENACE_RESET_STATE` replaces the whole store.
  - An `id()` can be reused after its object is freed.

  The key holds the objects themselves and compares them with `is`, so an id is never reused while the
  key exists.
- **A status build with no slots merges and validates no settings**, as before REL-03. With no unit
  configs or no slots, the builders return `{}` before touching the store, so an override the store
  cannot validate cannot raise there.
- **`_json_safe`'s guarantee is unchanged.** The same `isinstance` checks decide what is kept. The fast
  path accepts only exact built-in leaf types, so subclasses (a `str` enum, an `int` subclass) still go
  through the full check. Tests pin the dropped-path text for list indexes, nested keys, a non-JSON key
  and a dropped top level. They also check that each path is still logged once.
- **The lane_data trigger list comes from the row fields.** `project_lane_data` reads the tool map, the
  topology, unit names, the loaded registry and `identity_view()`. Presence is not a row field. The only
  device input is a slot snapshot's `identity`, and a driver changes what a slot reports only with the
  slot (insert, remove, presence word) or with its connection. A load result reaches lane_data through
  `_persist_loaded`, which publishes on every record change. Tool, name and filament edits publish
  directly.
- **Republish after a failure or restart.** The skip needs all of these:
  - status "current"; a failed attempt sets "stale" and clears the record;
  - the same publisher generation; `start()` after a Klipper restart or reconnect makes a new one;
  - the confirmed result answers the latest request, so a newer request still in flight forces a send;
  - equal rows.

  Moonraker keeps lane_data in its database across its own restarts. A publish made while Moonraker is
  down fails and is retried, and after retries run out the next trigger sends again because status is
  "stale". If Moonraker's rows change outside openACE, the next reconnect, unit-ready, command or
  Klipper restart repairs them; automatic triggers alone do not. Tests cover each case.

## Measurements (offline, dev host, Python 3.8)

Measured with the audit script (`t.py`: 2 units, 8 tools, 8 sources, 2000 iterations), run three times
on 86214cc and on this branch. Times are per call.

| | 86214cc | wip/rel03 |
|---|---|---|
| full `_get_status_now` (uncached settings) | 0.55–0.58 ms | 0.27 ms |
| `_unit_settings_status` | 0.12–0.14 ms | 0.012–0.017 ms |
| `_source_settings_status` | 0.023–0.026 ms | 0.012–0.014 ms |
| `_json_safe(status)` | 0.20–0.21 ms | 0.13–0.15 ms |

The `_get_status_now` row includes no settings cache hit, because the script calls the builders. A
cache hit removes the two settings rows entirely. The quadratic terms grow with more units and slots.

## Deferred to after R1

- **R2 RFID identities.** `SLOT_INSERTED` publishes from an async callback scheduled when the event
  arrives. The coordinator copies an RFID identity into `store.identities` in its own handler for the
  same event (`openace/coordinator/recovery.py:298`). If that write lands after the publish, nothing
  republishes the identity: identities are not a trigger. Today's drivers never report an identity, so
  R1 is unaffected. R2 needs the identity write itself to publish, or the publish to run after the
  coordinator's handler.

- A status change counter shared by `openace`, `openace_ui` and `openace_editor`, so readers can skip
  rebuilding and diffing when nothing changed.
- `reactor.completion()` waits in place of 20 ms polling loops.

## Hardware measurements still to take (ZR-Ultra, not touched here)

- py-spy of Klipper while idle and during a swap, before and after this build.
- The same `t.py` timings on the printer's controller.
- The number of Moonraker `lane_data` requests per swap (Moonraker log or an HTTP counter), before and
  after. The offline expectation is a few per swap, down from 5–10: a GET only when a row changed.
