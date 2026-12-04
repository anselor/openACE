# REL-04: cut openACE's Klipper reactor cost further

Date: 2026-12-04. Branch `wip/rel04` from `wip/int-2` 982137e. Status: **proposed, revision 3a** (spec
only, no code). Revision 2 answers the independent review of a6337c3; the revision log is section 7.
Follows REL-03 (`2026-12-02-rel03-status-cost.md`), which made each status build cheaper, cached the
settings sections and stopped repeat lane_data requests. REL-03 left two items for later: a status change
counter shared by `openace`, `openace_ui` and `openace_editor`, and `reactor.completion()` waits in place
of 20 ms polling loops. Revision 2 does **not** build the shared counter: reusing a build while "nothing
changed" needs a complete list of every input, and the review found that list is not yet provable
(Appendix A). This revision takes only steps that cannot serve stale data, measures again, and leaves
quiet reuse to its own spec if the numbers still call for it. Completion waits stay conditional (F7).

## 1. Hardware evidence (int-2 982137e, ZR-Ultra, 2026-12-03/04)

| | idle | load / swap (60–90 s) |
|---|---|---|
| klippy CPU | 43 % over 20 s | — |
| Moonraker `print_stats` query | 0.21–0.38 s | — |
| active py-spy samples | 484 of 750 | 2885–4225 of 3000–4500 |
| openACE share of active samples | 31 % | 46–52 % |
| largest openACE frames | `get_status` via `_get_status_now` 6.8 %, via `_refresh_editor_revision` 5.0 %, via `_ui_content` 4.1 %; `unit_identity.snapshot` 3.9 %; `_start_session`/`_open_and_read` 2.5 %; `_scan_candidates`/`_refresh_candidates` 2.3 %; `discovery._read_first_line` 1.0 % | `get_status` 20–25 %; `handler` 17 % (one run); `_start_session` 3.6 %; `openace_screen_context` 3–4 %; `_writer_loop` 2–3 % |

Rough scale: idle, 31 % of 484 samples is about 3 s of each 15 s, so openACE alone keeps about 20 % of a
core busy while nothing happens. `_get_status_now` at 6.8 % is about 33 samples (0.66 s) for about 30
builds (2 per second, see C1), so about 22 ms per build on the controller.

### Offline measurements (dev host, Python 3.9, `tests/klipper/test_full_extra.Rig`, one ACE 2 unit)

| call | ms per call |
|---|---|
| `_get_status_now` | 0.48 (of which `_build_status` 0.13, `_device_status` 0.14, `_json_safe` 0.11) |
| `_ui_content` | 0.27 |
| `_editor_content` | 0.33 |
| `_refresh_editor_revision` | 0.07 |
| `IdentityOverlayUnit.snapshot()` | 0.07 (the driver's own `snapshot()` is 0.015) |
| `_refresh_candidates` (sysfs walk, 83 ttys, 8 with a device link) | 11.5–12.8 |
| a listdir plus `lexists(<tty>/device)` of the same tree | 0.56 |

cProfile of 200 rounds of (`_get_status_now`, `_ui_content`, `openace_editor` read): 1800 overlay
snapshots, **9 per unit per round**, and 41 % of all status-building time is spent in them, mostly in
`dataclasses.replace`. Two builds 0.3 s apart with nothing happening give byte-identical JSON
(printer.openace 8.4 kB, openace_ui 1.8 kB, openace_editor 1.0 kB).

## 2. Each cost, what triggers it, and why it exists

**C1. printer.openace is rebuilt twice a second whether anything changed or not.**
`OpenACE.get_status` (`klipper/extras/openace.py:1922`) keeps a build for `STATUS_CACHE_S = 0.5` s and then
rebuilds. The callers are:
- Klipper's webhooks subscription timer. It runs every 250 ms while any client subscribes and calls
  `get_status` once per subscribed object per tick. Moonraker subscribes to whatever its clients want. A
  Mainsail or Fluidd page subscribes to every object, and the WM+ screen subscribes to the openACE objects.
- WM+'s in-process `openace_public_status` (`wmp_openace_adapter.py`) calls `host.get_status`.
- G-code templates that read `printer.openace` (the vendor start macro reads `tool_extruder_index`), and
  `OPENACE_STATUS`.

With any subscriber, that is 2 builds a second. Idle, every build returns the same content. Because each
build makes new objects, Klipper's diff also compares the whole tree field by field on every tick.

**C2. openace_editor recomputes its revision on every read.** `_EditorLookup.get_status` (`:242`) calls
`_refresh_editor_revision()` with no interval or key. That call (`:2087`) builds `identity_view()` and
`_publication_presence()` (two overlay snapshots per unit), then `repr`s every identity, the unit names
and letters, and the candidate rows, and compares the result. It runs on:
- every subscription tick (4 Hz);
- every `_ui_content` build;
- every WM+ read of `openace_editor`.

The full editor content is rebuilt only when the revision moves. The revision check itself is the cost.
It is also **incomplete today**: the signature leaves out the store object and each unit's `connected`,
`replacement`, `observed_device`, `device` and registration. So openace_editor can keep showing a unit as
connected after its link drops, until something else moves the revision.

**C3. openace_ui rebuilds on an interval and on every invalidation.** `UiPublication`
(`openace/binding/ui_status.py:420`) rebuilds at most every 1 s when idle and every 0.25 s when busy.
`_invalidate_ui()` forces an immediate rebuild. It is called by `_publish` and by every unit event
through `_watch_unit_for_publication`. Each rebuild runs the whole of `build_ui`, plus the editor revision
check (C2), plus a deep compare against the last content. Idle, the content does not change.

**C4. The identity overlay snapshot is rebuilt about nine times per unit per status round.**
`IdentityOverlayUnit.snapshot()` (`openace/binding/unit_identity.py:32`) calls the driver's `snapshot()`.
It then runs `dataclasses.replace` once per slot and once more on the unit snapshot. Nothing is memoised.
Its callers in one status round are:
- `identity_view` (3 times);
- `_publication_presence` (4 times);
- the `connected` probes in `_ui_content` and `_editor_content`;
- `UnitRuntime.describe()` (`has_identity`).

The driver's snapshot changes only when the driver receives a status sample, every 2 s per unit when idle
and every 0.2 s during motion. Between samples every call rebuilds the same objects. This is the 3.9 %
`unit_identity.snapshot` row, and it is also inside most of the other rows.

**C5. The hot-plug scan walks all of sysfs every 10 s, with every unit connected.**
- **What runs it.** `_scan_candidates` (`:1464`) is a reactor timer that `_on_ready` arms. It reruns every
  `CANDIDATE_SCAN_S = 10` s, unconditionally. The owner asked on 2026-11-27 that a newly plugged-in ACE
  show up with nothing to press.
- **What each pass costs.** `_refresh_candidates` calls `discovery.discover()`, which visits **every**
  `/sys/class/tty` entry. For each one it runs `realpath` and then climbs up to 8 ancestor levels with two
  failed `open()`s per level (`_read_first_line`). On the dev host 75 of 83 entries are virtual ttys with
  no `device` link. Those can never match, but they cost most of the 12 ms.
- **Printer estimate.** On the controller the profile implies roughly 150 ms per pass (11 samples in a
  15 s window holding one or two passes). That is a reactor stall every 10 s, on the same thread that
  drains ACE replies.
- **No ports are opened.** The scan does not open ports. See C6 for the `_start_session` frames.

**C6. The serial worker threads wake 30 times a second per unit, and replies arrive late.**
- **`_start_session`/`_open_and_read` is the live session's reader thread, not a scan.**
  `SerialSession.connect` starts a thread whose target is `_start_session`. That thread opens the port and
  stays in `_open_and_read` → `_reader_loop` for the life of the session, so every reader sample carries
  those two frames.
- **The reader wakes 10 times a second.** It calls `port.read(256)` with `READ_TIMEOUT_S = 0.1`
  (`openace/transport/serial_port.py`) and runs `_expire` after every return.
- **The writer wakes 20 times a second.** `_writer_loop` (`session.py:685`) waits on `wake.wait(0.05)`
  (`DEFAULT_TICK_S`) even when its queue is empty and nothing is on the wire.
- **The writer busy-spins while a request waits behind another.** `wake` is cleared only when the
  queue is empty (`session.py:710-711`). With a request on the wire and another queued, `wake` stays
  set, so `wait()` returns at once and the loop spins for up to `WIRE_WAIT_S` (250 ms) per request
  (`:715`). This is the likely source of the `_writer_loop` 2–3 % during swaps.

  Each wakeup takes the GIL and the session lock from the reactor thread.
- **Each reply waits for the read timeout.** pyserial 3.4's `read(size)` returns only when `size` bytes
  have arrived or the timeout has run out. ACE replies are shorter than 256 bytes, so each reply is handed
  over at the end of the 100 ms window. Measured offline on a pty: a 40-byte reply written 10 ms into the
  read is returned at 101 ms, ten times out of ten. The writer keeps one ordinary request on the wire until
  its reply arrives (`WIRE_WAIT_S`), so every round trip carries an average of about 50 ms of added
  latency, up to 100 ms. Part of the "20–170 ms" reply time measured on 2026-11-27 may be this delay rather
  than the unit.
- **The module docstring is out of date.** `serial_port.py` says pyserial 3.4 has no `cancel_read`. The
  installed 3.4 does have it, along with `in_waiting`.

**C7. During a swap.** C1 continues at 2 builds a second, and each build costs more because coordinator
sections are populated. Unit events invalidate openace_ui several times a second, so it rebuilds on
nearly every read. C4 grows with the 0.2 s motion polling.

`handler` (17 %) is the inclusive frame of `_labelled_command.handler`, the wrapper around every
`OPENACE_` command. It contains the whole swap, including the `PUMP_TICK_S = 0.02` loops in
`motion_executor.settle` and its siblings. The summary numbers do not say how much of that 17 % is pump
polling rather than real work.

**C8. `openace_screen_context` (3–4 % during a swap) is WM+ code running in klippy.** It reads
`openace_ui.get_status` and, through `openace_public_status`, the full printer.openace, and deep-copies
what it keeps (`copy_status`). openACE's share of that cost is the builds it triggers (C1, C3). The copying
is WM+'s. When openACE returns the same object between changes (F2), WM+ can copy only when
`openace_ui.revision` moves. That is a note for WM+, not openACE work.

**C9. Alerts are announced from inside the status build.** `_alerts()` (`:2274`) records when each alert
first appeared, and once it has stood for its grace period (20 s warning, 6 s critical) prints it on the
console. That happens only when somebody reads printer.openace. With no subscriber, alerts are never
announced. A status read should have no side effects, and any future change that skips builds would
delay or drop announcements, so this moves to its own timer (F3).

**Volatile field found while reading: `devices.units.<id>.ids_remaining`.** `ids_remaining` counts free
wire IDs. Every request takes an ID and holds it in a 60 s quarantine after its reply, so the count moves
with nearly every poll. While a unit is connected, the `devices` section therefore changes every few
seconds even when idle. It also changes with no request at all, when a quarantine expires
(`session.py:201-204`). The field stays (contract). With F2's per-section reuse, only the `devices`
section becomes a new object when it moves.

## 3. Fixes

None of these touch the printer target layer (`openace_printer_zr_ultra.py`, `openace_adapter_*`). Core
changes are in `openace/drivers`, `openace/binding` and `openace/transport`, and are generic. The extra
(`klipper/extras/openace.py`) only wires them in. New host-side state goes in a small collaborator class,
as REL-03 did with `Publication`, so the private-reach baseline does not grow.

Contract rules for every fix:
- No field of `printer.openace`, `openace_ui`, `openace_editor` or `openace_progress` is renamed, dropped
  or given a different meaning. The one intended behaviour change is that `openace_editor.revision` moves
  on changes it used to miss (F2b).
- Everything served still comes out of `_json_safe`. A reused value is the cleaned output of a previous
  build, never a raw object.
- A served object is never changed in place. Every read that builds assembles a **new** top-level dict.
  Klipper's webhooks diff compares field by field and short-circuits only on identical values, so reused
  values are fine but a mutated top-level dict is not.

### F1. One snapshot per driver state (C4)

- **The driver caches its own snapshot.** `AceDriverRuntime.snapshot()` (`openace/drivers/runtime.py:347`)
  returns the same `UnitSnapshot` while all of these are unchanged:
  - `self._seq`. It rises on every status sample (`_apply_status`) **and on every event** (`_emit`,
    `runtime.py:988`). `snap.seq` is the event-ordering watermark the coordinator relies on: the assist
    (`assist.py:265`), edge feed (`edge_feed.py:346`) and adaptive load (`adaptive.py:199`) watermarks, and
    the `EventMatch` that `arm_stop` builds (`motion_executor.py:395`). Because `_status` is replaced only
    together with a `_seq` bump, `_seq` also covers `_status`;
  - `self.session.session` and `self.session.connected`;
  - `self._connected` and `self._fault` (both can change without a `_seq` bump, for example at
    `runtime.py:578`, `:647` and `:809`);
  - `self.identity`, compared by object.

  Values are compared with `==` and objects with `is`, never by `id()`, for the reason REL-03 gave.
- **Slots become a tuple.** `UnitSnapshot.slots` becomes a tuple, so a shared snapshot cannot be changed by
  a reader. The overlay's `replace(snap, slots=...)` builds a tuple as well. Code that joins lists onto
  `slots` must change too: the tests at `tests/drivers/test_status_normalisers.py:108` and `:222` do this,
  and production code is grepped for the same pattern before the change.
- **The overlay caches on top of it.** `IdentityOverlayUnit.snapshot()` keeps the last result keyed on the
  driver's snapshot object and the identities mapping object. `store.identities` is replaced, never changed
  in place, on every edit (verified for REL-03).
- **The host derives its views once per snapshot.** `identity_view()` and `_publication_presence()` are
  cached on the tuple of overlay snapshot objects and the `store.identities` object.
- **Shared views are read-only (revision 3).** Every caller of `identity_view()` and
  `_publication_presence()` now receives the same cached dict, so **no caller may change one**. A caller
  that needs to change the result copies it first. They stay plain dicts: `MappingProxyType` is not used,
  because `_json_safe` checks `isinstance(value, dict)` and would drop it from status. Production callers
  are grepped for item assignment, `update`, `setdefault` and `pop` on either result.
- **Tests.**
  - `tests/drivers`: a snapshot is reused between changes and equals a fresh uncached build after each of:
    a sample; **an event with no sample**, so `snap.seq` matches the fresh build; a connection change; a
    fault set without a sample; a new session; and a new identity.
  - `tests/binding`: the overlay is reused, and replacing `store.identities` produces a new one.
  - `tests/klipper`: REL-03's equivalence pattern. printer.openace, openace_ui and openace_editor are
    byte-identical with and without the caches after each step of the `test_full_extra` load and swap
    scenarios and the `test_status_contract` fixtures.
  - The coordinator's watermark tests (assist, edge feed, adaptive, `arm_stop`) pass unchanged.
  - Read-only views: after a full status, screen and editor round and a selection, the cached
    `identity_view()` and `_publication_presence()` dicts equal snapshots of them taken before the round.
    This is checked by comparison with a deep copy, so a mutating caller fails it.
- **Hardware.** `unit_identity.snapshot` is at most 0.5 % of active samples idle and at most 1 % during a
  swap (it was 3.9 %).

### F2. Build as today, but hand back unchanged sections as the same objects (C1, C3, C7)

**F2a. Reuse sections that compare equal.** Revision 2 keeps every existing rebuild rule: the 0.5 s TTL
for printer.openace, and the 0.25 s / 1 s interval plus invalidation for openace_ui. After each build, for
every top-level section, the new cleaned value is compared with the previous one. If they are equal, the
previous object goes into the new top-level dict.

- **Why it is safe.** There is no key, so there is nothing to keep complete. Equal content is equal
  content, so this cannot serve stale data.
- **What it buys.** It does not save the build. It saves what follows it:
  - Klipper's webhooks diff short-circuits unchanged fields by identity instead of comparing the whole
    tree;
  - WM+ and any other in-process reader can tell "unchanged" by `is`;
  - only the fields that changed (`devices` when IDs move) are encoded and sent to Moonraker.
- **What it costs.** One comparison per section, done in C. It is cheaper than Klipper's own tree compare,
  which it replaces.
- **openace_ui.** `UiPublication` already returns the same dict when its content is unchanged. F2a extends
  that to the sections inside it, so `units`, `heads` and `tools` keep their identity when only `job`
  changes.
- **Where it runs (revision 3).** Reuse runs only on **fully assembled output**, never inside a builder.
  `_ui_content` changes sections after `build_ui` returns: it sets `content["job"]["hold"] =
  self._hold_status()` (`openace.py:2227`) and appends `"start_hold"` to `features` (`:2229-2230`). If
  reuse ran inside `build_ui`, the reused `job` dict, which is the object already served, would be
  changed in place, and Klipper's diff would never send the hold change.
  - openace_ui: reuse runs in `UiPublication.get_status`, on the dict `_ui_content` returned, after
    every host addition.
  - printer.openace: reuse runs on the output of `_json_safe`, after every section has been added in
    `_get_status_now`.
- **Tests.**
  - After each build, every section that compares equal to the previous build is the same object, and
    every changed section is new.
  - Each of these must show up in the **next** build (scenarios from the review):
    - an M23 select with no M24 (staged, and blocked);
    - a deferred temperature (`_pending_temp`);
    - identity persistence unsaved and failed;
    - a sensor note;
    - a config notice;
    - a retired warning;
    - `TIP_SELECT`;
    - a unit removed while idle;
    - a quarantine expiry with no new ID allocated (`ids_remaining`);
    - connection lost and restored.
  - The served top-level dict is a new object on every build and is never changed after it is served.
  - Build A, then build B where only `job.hold` differs: B's `job` is a new object, and the `job` that A
    served is unchanged (equal to a deep copy taken when A was served).
  - `tests/architecture/test_status_contract.py` passes unchanged.

**F2b. An exact, cached editor revision (C2).** `_refresh_editor_revision` keeps its signature approach.
The signature gains what the editor content actually shows:
- the store object;
- for each unit: `connected`, `replacement` (`replaced_reason`), `observed_device`
  (`describe()["identity"]`), the observed `device`, and the effective registration.

Its inputs are then (revision 3):
- `store.config_revision` and the store, `identities`, `unit_names` and `unit_letters` objects;
- **values derived from the snapshots, compared with `==`, never the snapshot objects.** With F1's key
  on `_seq`, a new snapshot appears on every sample or event: every 2 s per unit idle, every 0.2 s in
  motion. Keying on snapshot objects would rebuild `_editor_content` (about 15 ms on the controller) up to
  five times a second per moving unit, about 75 ms/s, against about 3 ms/s today. So the key holds:
  - the tag identity per slot;
  - the set of empty slots;
  - each unit's `connected`.

  F1's cached views make these cheap to read;
- the per-unit runtime values just listed, read **as values**: the observed device and the effective
  registration are copied into the key, never held as objects. `remember_unit_identity` changes
  `store.unit_identities` in place (`state_store.py:445-447`), so an object-identity key would not see it;
- a `candidates_revision` counter. `_refresh_candidates` stops assigning a new `unit_candidates` list on
  every scan; it assigns, and bumps the counter, only when the rows change.

The key decides only when to **rebuild** the editor content. It does not decide the revision.

**The revision moves only on a real content change (revision 2a).** Two WM+ screen paths refuse when
`openace_editor.revision` moves: the unit adoption / accept-replacement review ("Editor data changed;
reopen the review") and the filament source editor's first readback. So, whenever the key moves:
- the content is rebuilt;
- the rebuilt content, excluding the `revision` field itself, is compared with the previous content;
- the revision is bumped **only if they differ**. Otherwise the previous object and revision are kept.

A key change that produces identical content leaves the revision alone. A no-op edit, a re-scan with the
same rows, and a reconnect whose restored data is identical are all examples. The key may therefore be
generous, because an extra input costs a rebuild, never a spurious refusal on the screen.

**What happens across a disconnect.** `connected` is part of the editor content. When a unit's link
drops, the content differs (`connected: false`), so the revision moves once. When the link comes back
and the data is identical, the content differs again from the disconnected content, so the revision
moves once more. It does not return to the old number: revisions only increase. A screen review that is
open across a real disconnect is refused once. WM+ agreed that this is correct. Nothing else about a
reconnect moves the revision.

- **Behaviour change.** openace_editor's content and revision now follow a connection change, a detected
  replacement, a newly observed device and a registration change. Today the content can miss these.
  The lead is telling WM+.
- **Tests.**
  - Editor equivalence: after every step, `openace_editor` equals what a fresh, uncached
    `_editor_content()` would serve. The steps include connection lost and restored, a replacement
    detected and accepted, a registration edit, and candidates appearing and disappearing.
  - The revision moves **exactly once per real content change** and never on a rebuild whose content is
    unchanged. That covers:
    - a key change with identical content (for example `candidates_revision` bumped with the same rows,
      or a new snapshot with the same tag identities and presence);
    - a no-op edit;
    - a re-scan.
  - Disconnect, then reconnect with identical data: exactly two bumps, one at the drop and one at the
    return. After the return, further key changes with identical content do not bump.
  - A counting test: 200 idle reads **with the unit sampling** (new snapshots arriving, same values)
    compute the signature on every read but build the content at most once.
  - An observed device changed in place through `remember_unit_identity` causes a rebuild.
- **Hardware.** `_refresh_editor_revision` is at most 0.5 % of idle active samples (it was 5.0 %).

### F3. Announce alerts from a timer, not from the status build (C9)

`_alerts()` becomes pure: it returns the relabelled list and has no side effects. The bookkeeping and the
console line move to a reactor timer, `_announce_alerts`, that runs every 1 s.
- **Same rules as today.**
  - The grace periods stay 20 s for a warning and 6 s for a critical alert.
  - The known-and-still-present rule stays: an alert that clears and comes back is announced again.
  - Console ordering is unchanged: the same log level and the same `respond_info` line, in the order the
    alerts are listed.
- **Lifetime.**
  - The timer is armed at `klippy:ready` whether or not a coordinator exists. With none, it reads no
    alerts and does nothing.
  - It is cancelled at `klippy:disconnect`.
  - It **keeps running after a shutdown**. Unconfirmed assist stops matter most then. This is unlike the
    drying tick, which stops (`openace.py:3190`).
  - It never raises out of the reactor: every failure is logged and the timer re-arms.
- **Cost.** One `coordinator.assist_alerts()` call a second, which takes 0.003 ms offline.
- **Tests.**
  - The existing alert tests are ported to drive the timer.
  - New tests:
    - an alert is announced after its grace period with no status read at all, and status reads never
      announce it again;
    - an alert that clears and returns is announced a second time;
    - after a shutdown the timer still announces;
    - after disconnect it is cancelled;
    - with no coordinator it is harmless;
    - a raising `assist_alerts` is logged and the timer keeps running.
  - Hardware: during the section-reuse walk, an idle "stop unconfirmed" alert reaches the console with
    no client connected.

### F4. Walk sysfs for new units only when the USB inventory changed (C5)

- **`discover()` skips ttys that have no `device` link.** One `lexists` per entry replaces a `realpath`
  and up to 16 failed opens. Such a tty has no USB ancestor, so `read_usb_ids` already returns
  `(None, None, None)` for it. The result is identical by construction.
- **A fingerprint gates the walk.** `discovery.inventory_fingerprint(root)` covers everything `discover()`
  reads:
  - for each tty that has a `device` link: `(name, lstat(/sys/class/tty/<name>).st_ino)`. A
    re-enumerated device, including a quick re-plug into the same port, gets a new sysfs node and so a new
    inode;
  - sorted `(name, lstat inode)` for every entry in `/dev/serial/by-id` and `/dev/serial/by-path`.
    `discover()` reads both (`discovery.py:112-131`), and a `usb_path:` binding matches only on
    `by_path` (`:193-196`). Without them, a pass that runs after the kernel node appears but before udev
    makes the links would record a candidate with no `by_path`, and the fingerprint would then never
    change again. The unit would stay unbound for good.
- **One confirming walk after any change.** On the tick after any fingerprint change, one more full
  walk runs even if the fingerprint is now steady. That covers udev finishing between two ticks.
- **The candidate cache is shared, and rows are rebuilt every tick.** `_scan_candidates` and
  `_retry_unbound_units` keep their 10 s timers and share one candidate list. **Only the unbound-retry
  tick uses the cached list (revision 3).**
  - `UnitRuntime.bind(candidates=None)` walks sysfs, as today, when no list is passed.
  - Only `_retry_unbound_units_once` (`openace.py:1072`) passes the cached list.
  - All other callers walk:
    - open (`openace_runtime.py:282`);
    - reopen and auto-reconnect (`:461`);
    - startup (`openace.py:954`);
    - unit add (`:1363`).

    After a hub reset the device node can be back up to 10 s before the scan timer walks. A reopen from
    a cached list could then delay a mid-print reconnect.
  - **Every walk covers all framings (revision 3a).** Today `bind()` walks only its own generation:
    `discover([framing])` with `framing = FRAMINGS[self.unit.generation]` (`openace_runtime.py:229-230`).
    The shared cache and the screen rows are built from all framings (`openace.py:1455`). If a
    one-generation walk refreshed the shared cache, then on a mixed ACE 1 / ACE 2 setup the other
    generation's candidates would disappear until the next plug event.
    - So `bind()` with no list walks `discover(list(FRAMINGS.values()))`. It then filters the result by
      its own generation before `resolve_binding`, which already filters by generation as well. The cost
      is the same: one sysfs walk.
    - Only a walk over all framings may refresh the shared cache and the fingerprint. A walk over fewer
      framings, if any caller still makes one, never touches them.
  - **The fingerprint is taken immediately before the walk it is stored with.** A change that happens
    during the walk then differs from the stored fingerprint, so the next tick walks again.
  - With those two rules, every walk from any caller refreshes the shared cache and the fingerprint, so
    the next tick sees the walk's result and does not repeat it.

  The screen rows (`unit_candidates`, including `claimed_by`) are rebuilt from the cached list **on every
  tick** and published when they change. `claimed_by` comes from each runtime's `candidate`
  (`openace.py:1455-1458`), and binding or removing a unit does not touch sysfs, so rows built only after a
  walk would go stale. `unclaimed_candidates` (`:2232-2234`) would then offer to adopt a unit that is
  already bound. Only the sysfs walk is gated.
- **Commands always walk.** `OPENACE_UNIT_SCAN` and adoption always do a full walk, because they are
  operator actions, and they update the shared cache and fingerprint.
- **Tests.**
  - `tests/transport/test_discovery.py`:
    - a virtual tty fixture (no `device` link) returns the same candidates as before;
    - the fingerprint changes on a re-plug with a new inode, on a `by-id` or `by-path` link appearing or
      disappearing, and not otherwise.
  - `tests/klipper/test_command_unit_settings.py`, which already drives `_scan_candidates`:
    - an unchanged fingerprint does no walk and publishes nothing;
    - a plugged-in device is listed on the next tick;
    - a device whose `by-path` link appears one tick after its tty is listed with its `by_path`, through
      the confirming walk, and a `usb_path:` unit binds to it;
    - binding or removing a unit changes `claimed_by` and `unclaimed_candidates` on the next tick with no
      walk;
    - `OPENACE_UNIT_SCAN` refreshes the cache;
    - a reopen after the node comes back binds from its own walk, without waiting for the tick, and that
      walk updates the shared cache and the fingerprint;
    - `bind()` with no list walks; only the unbound-retry tick passes the cached list;
    - on a mixed-generation fixture (one ACE 1 tty and one ACE 2 tty), a reopen walk by the ACE 2 unit
      leaves the ACE 1 candidate in `unit_candidates`, and the reverse;
    - a device that appears between the fingerprint and the walk is picked up on the next tick.
- **Hardware.**
  - Idle 15 s profiles show no `_refresh_candidates` or `_read_first_line` frames.
  - Each of these binds or reappears within 10 s with nothing to press:
    - an idle hub reset;
    - a quick re-plug into the same port;
    - a hot-plugged unit bound by `usb_path:`;
    - a new ACE.
  - F6 shows full walks only after plug events and their one confirming walk.

### F5. Serial threads sleep until there is work; replies are handed over when they arrive (C6)

Ships inside REL-04 as **its own deploy and walk, after F6's baseline** (lead decision).

- **The writer stops spinning and stops ticking.** Under the session lock, `_writer_loop` clears `wake`
  whenever it writes nothing on a pass, not only when the queue is empty. It then waits:
  - for the rest of `WIRE_WAIT_S` when the head of the queue is held by `_awaiting_reply`;
  - with no timeout when the queue is empty.

  `_complete` sets `wake` when the request on the wire finishes and the queue is not empty. `send()`
  appends under the lock and sets `wake` after it, and `close()` and `_lose()` set it too, so no wakeup is
  lost. Stops keep their priority and wake the writer at once.
- **The reader hands bytes over as they arrive.** `SerialPort.read` becomes `read(1)` with the same
  timeout, followed by reading `in_waiting` bytes. The read timeout stays 0.1 s, so `close()` behaves as
  it does now.
- **Pacing after a reply.** After F5 the next ordinary request goes out right after the previous reply,
  about 50 ms sooner than today. Nobody has measured whether the ACE accepts that. It drops requests that
  overlap its handling of another (`session.py:749-754`).
  - A named constant `POST_REPLY_GAP_S` is added, default 0. The writer waits that long after a reply
    before the next ordinary request. If the walk shows more timeouts, it is raised instead of reverting
    F5.
  - Before F5 ships, `openace/coordinator/load_verification.py` and the adaptive-load modules are read for
    rules that count samples or replies instead of measuring time. With samples arriving sooner, such a
    rule would act sooner than it was qualified for. Any found is listed in the F5 commit and converted to
    time.
  - Stop confirmation is bounded by time and stays safe (`stop_engine.py:505-507`).
- **The `serial_port.py` docstring is corrected.** pyserial 3.4 has `cancel_read` and `in_waiting`.
- **Tests.** In `tests/transport/test_session_pty.py`, with real pyserial on a pty:
  - a round trip to the emulator takes under 20 ms (it is 100 ms now);
  - an idle session's writer makes no loop iterations in 1 s;
  - with one request on the wire and one queued, the writer loops at most a handful of times before the
    reply (it spins today). Both iteration counts come from a test hook on the wait;
  - a reply decoded byte by byte, with the start marker split across reads, completes its request, for
    V1 and V2. Both decoders keep partial frames (`v1.py:73-81`, `v2.py:178-190`), and `read(1)` makes
    split frames the normal case;
  - every existing ordering, stop-priority, cancel and close test passes unchanged;
  - with `POST_REPLY_GAP_S` set, the next write waits at least the gap.
- **Review.** This changes transport timing, so it gets the non-implementer review before deploy.
- **Hardware.** Over a load, an unload and a swap, before and after F5:
  - F6's per-unit timeout counts, late replies and status-read failures do not rise;
  - F6's mean reply time drops toward the pty number;
  - `_writer_loop` is at most 0.5 % of active samples.

### F6. Cost counters, a per-operation line, and the lane_data count (measurement)

Moonraker's log does not record database requests, so openACE counts its own. A core
`openace/binding/cost_counters.py` holds a lock-protected set of counters:
- `status_reads` and `status_builds` per object (`openace`, `openace_ui`, `openace_editor`),
  `sections_reused` and `editor_signatures`;
- `candidate_walks` and `candidate_ticks`;
- lane_data: `publish_calls`, `publish_skipped` (REL-03's already-published rule), `publisher_requests`,
  `http_get`, `http_post`, `http_delete` and `http_failed`. A `CountingTransport` wraps the publisher
  transport in `Publication.make_transport` and does the counting. It runs on the publisher's worker
  thread, which is why the set needs a lock;
- per unit: `reply_rtt_ms_sum`, `reply_count`, `timeouts` (`ERR_TIMEOUT` from `_expire` and from
  `_accept`'s late path), `late_replies` (the ID pool's count) and `status_read_failures`. These must be
  in place **before F5**, because they are F5's before-and-after evidence.

The counters are reported in two places:
- **One klippy.log line per operation**, written when its progress row closes (`_progress_result`). It
  gives the deltas since the operation started. The line says that it includes everything that happened
  during the operation, not only the operation's own work, for example
  `openace: cost (all activity during) swap <id> 74.2 s: builds openace=148 ui=290 editor=3 reused=…; lane_data publish=6 skipped=4 GET=2 POST=3 DELETE=0 failed=0; walks=0 ticks=7; ace0 replies 412 mean 61 ms timeouts 0 late 0 read_failures 0`.
  It goes to the log only, never to the console (no success dialogs).
- **`OPENACE_COUNTERS [RESET=1]`** prints the totals since boot, or since the last reset, for idle
  measurement.

This answers "lane_data requests per swap": `GET + POST + DELETE` on the swap's line. REL-03's
expectation was a few per swap, down from 5–10.

Tests: unit tests for the counter set and `CountingTransport`, using `tests/binding/test_publisher.py`'s
`MemTransport`. A klipper test checks that a selection in `test_full_extra` logs exactly one cost line,
with lane_data counts equal to `MemTransport`'s request log. Transport tests check that a timeout and a
late reply are counted.

### F7 (conditional). Completion waits in place of 20 ms pump loops

F7 is done only if, after F1–F5, the F6 swap line and a swap profile still show pump polling inside
`handler` at 5 % or more of active samples. The design is the one REL-03 deferred:
- `Waiter` gets a reactor completion;
- `settle` and the motion loops wait on it with their deadline;
- abort and guard requests complete the waiter.

F7 touches the stop and abort paths, so it gets its own spec and the independent review.

## 4. Order of work

One deploy per step. Each deploy is walked on hardware, only on an idle printer (check `print_stats.state`
first), and deploys are never stacked.

1. **F6.** Take the baseline: reads and builds per object per second while idle, and one load, one unload
   and one swap line, including per-unit timeouts and late replies. A read rate of 4 Hz on an object
   means some client subscribes to it.
2. **F1.**
3. **F4**, with the hot-plug walk from F4's hardware list.
4. **F5**, with the transport review. Walk a load, an unload and a swap, and compare against step 1.
5. **F3, then F2 (F2a and F2b)**, with the independent review. Walk:
   - an M23 select with no M24 shows staged;
   - unplug a unit while idle;
   - an idle alert (stop unconfirmed) reaches the console;
   - a config notice appears.
6. **Measure again** with F6 and py-spy. A quiet-reuse design (Appendix A) comes back only if these
   numbers still justify it, and then as its own spec.
7. **F7**, only if step 6's swap profile still shows pump polling.

## 5. Hardware measurement recipe

Only when the printer is idle and not printing (check `print_stats.state` first). Run this for each
build, before and after the change:

```sh
PID=$(pgrep -f klippy/klippy.py)
/tmp/py-spy record -p $PID -d 15 -r 50 -f raw -o /tmp/idle-$TAG.txt        # 3 runs idle
/tmp/py-spy record -p $PID -d 90 -r 50 -f raw -o /tmp/swap-$TAG.txt        # started just before a swap
share() { f=$1; tot=$(awk '{s+=$NF} END{print s}' "$f"); shift
  for k in "$@"; do n=$(grep -F -- "$k" "$f" | awk '{s+=$NF} END{print s+0}'); echo "$k $n/$tot"; done; }
share /tmp/idle-$TAG.txt openace get_status _get_status_now _refresh_editor_revision _ui_content \
      unit_identity.py _refresh_candidates _read_first_line _writer_loop _reader_loop handler
top -b -d 20 -n 2 -p $PID | tail -1                                         # klippy CPU over 20 s
for i in $(seq 20); do curl -s -o /dev/null -w '%{time_total}\n' \
  'http://127.0.0.1:7125/printer/objects/query?print_stats'; done | sort -n | sed -n '10p'   # median
```

Then run `OPENACE_COUNTERS RESET=1`, wait 60 s idle, and run `OPENACE_COUNTERS` for reads and builds per
object. After an operation, read its `openace: cost` line in klippy.log.

Expected after step 5. These are targets, not promises, because builds still run at today's rates:
- idle: no scan frames, `unit_identity.snapshot` at most 0.5 %, `_refresh_editor_revision` at most 0.5 %;
- swap: `_writer_loop` at most 0.5 %;
- F5: timeouts and late replies at most the step-1 baseline.

Step 6 then decides whether build-skipping is still worth its risk.

## 6. Open questions for the owner

None. The reviewer's choices were settled by the lead in revision 2: F2's quiet reuse is cut, the editor
key is made exact, and F5 ships in REL-04 as its own deploy.

## 7. Revision log

| # | Review finding (a6337c3) | Resolution in revision 2 |
|---|---|---|
| 1 | BLOCKER: F1's snapshot key misses `_seq`, which rises on every event, not only on samples | F1 keys on `_seq` (which covers `_status`), session, connected, fault and identity. New test: an event with no sample gives a fresh-equal snapshot. |
| 2 | BLOCKER: F2's key misses inputs (M23 `_staged`, identity_persistence, config notices, sensor notes/modes, target status, `_pending_temp`, assist alerts) | F2 quiet reuse cut (lead). Recorded in Appendix A; the inputs are now section-reuse test scenarios (F2a). |
| 3 | BLOCKER: the epoch misses `_warnings_retired`, which invalidates `ui_status` directly | Cut with F2. Appendix A: any epoch lives inside `UiPublication.invalidate`. |
| 4 | BLOCKER: the devices key misses inputs, `ids_remaining` depends on time, and an eventtime memo collides with `get_status(None)` | Cut with F2. Recorded in Appendix A. |
| 5 | BLOCKER: F4's fingerprint ignores the udev links | The fingerprint adds the `by-id` and `by-path` entries with their inodes; one confirming walk runs after any change; new test for a late `by-path` link. |
| 6 | SHOULD: the F5 writer busy-spins while a request is queued behind one on the wire | Clear `wake` whenever nothing is written, then wait with a deadline or none; no lost wakeup; pty iteration-count test (C6 and F5). |
| 7 | SHOULD: F5 pacing toward the ACE is unmeasured | F6 adds per-unit timeouts, late replies and read failures before F5; `POST_REPLY_GAP_S` (default 0); load verification and adaptive load checked for count-based rules. |
| 8 | SHOULD: split step 2; add V1/V2 split-frame tests | Section 4: F1, then F4, then F5, each walked, with F5 after F6's baseline. Byte-by-byte split-frame tests for both framings. |
| 9 | SHOULD: F4's `claimed_by` goes stale | Rows are rebuilt from the cached candidates every tick and published on change; only the walk is gated; commands refresh the cache. |
| 10 | SHOULD: F3 timer lifetime and rules | Runs through shutdown, never raises, keeps the known-and-present rule, armed at ready without a coordinator, cancelled on disconnect, same console order; tests for each. |
| 11 | SHOULD: the editor signature is incomplete | F2b adds the store and per-unit connected, replacement, observed_device, device and registration. The revision moves on these (noted; lead tells WM+). Equivalence covers connection lost/restored and replacement. |
| 12 | SHOULD: drift check and scenario coverage | Drift check is moot with F2 cut. The scenarios are F2a's next-build tests. |
| 13 | Design: quiet reuse is not provably safe yet | Lead decision: replaced by equal-section reuse (F2a). Remeasure (step 6), then decide; constraints in Appendix A. |
| 14 | NIT: a tuple of slots breaks list concatenation | F1: the overlay builds a tuple; the two test sites are fixed; production code is grepped. |
| 15 | NIT: never mutate a served object | Contract rule in section 3, plus an F2a test. |
| 16 | NIT (F2 key detail) | Moot with F2 cut. |
| 17 | NIT: the F6 line includes concurrent activity | The line is labelled "all activity during". |
| 18 | NIT: the docstring fix is right | Kept in F5. |
| 2a | Lead/WM+ constraint (after revision 2): two WM+ screen paths refuse when `openace_editor.revision` moves | F2b: the key only triggers a rebuild; the revision is bumped only when the rebuilt content (excluding `revision`) differs. A no-op or an identical reconnect never moves it. During a disconnect `connected` is in the content, so the revision moves once at the drop and once at the return; WM+ agreed. Tests: exactly one bump per real change, none on an identical rebuild, two across a disconnect. |
| S1 | Re-review: F2a must not reuse sections inside `build_ui`, because `_ui_content` later sets `job.hold` and `features` on the built dict | F2a runs only on fully assembled output: in `UiPublication.get_status` after every `_ui_content` addition, and on `_json_safe` output for printer.openace. Test: A then B with only `job.hold` changed; B's `job` is new and A's served `job` is unchanged. |
| S2 | Re-review: F2b keyed on snapshot objects would rebuild the editor on every sample (about 75 ms/s per moving unit) | The F2b key holds derived values compared with `==`: tag identity per slot, empty slots, `connected`, and the observed device and registration copied as values (`remember_unit_identity` changes in place). The 2a content compare still guards the revision. The counting test now runs with the unit sampling. |
| S3 | Re-review: F4's cached list in every `bind()` would delay reopen after a hub reset | Only `_retry_unbound_units_once` passes the cached list. `bind(candidates=None)` walks for open, reopen and auto-reconnect, startup and unit add. Every walk refreshes the shared cache and the fingerprint. Tests added. |
| S4 | Re-review: F1's cached views are shared dicts | Rule: callers never change `identity_view()` or `_publication_presence()` results; they stay plain dicts (`MappingProxyType` would be dropped by `_json_safe`). Grep of callers, plus a deep-copy test. |
| S3a | Final review: the walk inside `bind()` covers only its own generation, so refreshing the shared cache from it would hide the other generation's candidates | `bind()` with no list walks all framings and then filters by generation (same cost). Only an all-framings walk refreshes the shared cache and the fingerprint. The fingerprint is taken immediately before its walk. Tests: a mixed-generation reopen keeps the other generation's candidates; a device that appears during the walk is seen on the next tick. |

## Appendix A. Constraints any future quiet-reuse design must meet

Revision 1 proposed returning the previous printer.openace / openace_ui object while the printer is
"quiet" and a key of cheap inputs is unchanged. The review found the following. A future spec must answer
each item before reusing any build it has not made.

1. **Every writer must be listed, from an audit, not from `_publish` callers.** Inputs that change while
   quiet with no `_publish` and no `_invalidate_ui`:
   - lifecycle M23 `_staged` and its `blocked_reason`;
   - `identity_persistence`;
   - `_config_notices`;
   - the printer target's sensor notes and modes, and `_printer_target_status`;
   - `_pending_temp` (`openace_heater.py:336`);
   - `coordinator.assist_alerts()`, which depends on time.
2. **Any epoch must live inside `UiPublication.invalidate`.** `_warnings_retired` and `_note_output`
   invalidate `ui_status` directly (`openace.py:7528`, `:7548`), so an epoch bumped only in `_invalidate_ui`
   misses them.
3. **`devices` reads more than the snapshot:** `replaced_reason`, `record`, `candidate`, the driver's
   `diagnostics()` (telemetry, stop diagnostics, `delivery_time`), `port_present()` and the ID pool.
   `ids_remaining` changes with time alone, when a quarantine expires (`session.py:201-204`), so no key
   built from events covers it.
4. **No memo keyed on `eventtime`.** Callers pass `None` or `0.0` (`cmd_STATUS` uses `get_status(0.0)`,
   and WM+ passes its own clock), so different reads would share one key.
5. **Alerts must already be off the build (F3).**
6. **Proof obligation.** An equivalence test across the scenarios in F2a, plus a hardware drift check
   whose findings are treated as bugs, never as a reason to widen an interval.
