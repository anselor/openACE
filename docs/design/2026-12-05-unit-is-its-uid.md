# A unit is its firmware UID (AUD-05 A1 rework)

Status: proposed, 2026-12-05, revised after independent review. Replaces the "adopt a different unit
into the same id" half of AUD-05 A1 (a58db05, f475803, 9d9ad25, 328ca8c, 47f7b97).

## Owner decision (binding)

> "It's not so much that it should be cleared as it is that it's a different unit. So if someone adds a
> 3rd ACE and also happens to unplug a previous ace and plugs it back in it should be preserved."

- An ACE unit **is** its firmware UID (`discover_device`, e.g. `8f3b395a47b091083536364b`). It is not its
  USB port, its cable serial or its position. The `usb_serial` is the serial of the CH343 USB-UART
  (1a86:55d3) inside the modified cable, not the ACE's (docs/reference/ace-hardware-observed.md:156,
  docs/testing/phase3-acceptance.md:167/171). Swapping the ACE at the far end of a cable does **not**
  re-enumerate USB.
- A UID never seen before is a **new** unit. It never inherits another unit's slots, label, name, slot
  records, tool routes, source settings or distances.
- A known UID that disappears and comes back (any port, any order, even after other units were added)
  gets its own records back.

What changes: today a unit that comes back on its binding with a different UID is adopted into the same
unit id (`check_identity` sets `adopted`, `_unit_ready` keeps the id and its routes). That stops. A
change of cable serial with the same UID was always the same unit and still is.

## 1. Matching at connect/identify

1. **One port→UID table.** openACE keeps one table, keyed by USB port (by-path, with the cable serial),
   of the UID each attached port identified as. A port's entry is cleared when the USB inventory shows
   that port gone or changed (the fingerprint at openace/transport/discovery.py:166).

   When a session on that port loses its link, the entry is kept but marked **unconfirmed** (the ACE
   behind the cable may have been swapped without USB noticing). The unit last seen there goes first,
   and its own reopen identifies whatever is behind the cable now. Other registered units stay off that
   port. A port whose unconfirmed entry belongs to no registered unit may be identified again. Crossed
   cables and a swap behind the cable still converge, through the owner's reopen or the 30 s re-check
   below. (Changed at review of e1f9773: forgetting the entry let an absent unit take a connected unit's
   port after a hub reset.)

   While any unit with a recorded UID is absent, each port held by **no connected unit** is
   re-identified slowly, about every 30 s (open, `discover_device`, close; no motion). That catches an
   ACE swapped behind an unchanged cable. Apart from that, a port is identified once per plug-in or link
   loss, and the one connection is handed to the unit that owns the UID.

   - **One opener per port.** The re-check and every other opener skip a port that has any of: a live
     session; an open in progress (status `opening`/`reopening`, `_auto_reopen_pending`); an
     `OPENACE_UNIT_ADOPT` identification running; or a handover waiting on `await_termination`.
   - **Inventory settling.** The re-check is skipped while the USB inventory is still settling
     (`CandidateCache.needs_walk`, a confirm walk still due). That way a port is never opened before
     udev's by-path link exists, which would key it wrong.
   - **The re-check's own close is not a link loss.** An unadopted new ACE's console line appears once
     per plug-in, not every 30 s.
2. **Where a unit looks.** `bind()` tries the identity record's last-seen `adapter`/`location` first,
   then the registration's binding. Both are hints. A unit never opens a port the table says is another
   unit's or a new ACE's. An absent unit whose hint names such a port stays disconnected and quiet: it
   does not reopen, identify and close every 10 s.
3. **Identifying** decides whose connection it is. After `discover_device` returns UID `u`:
   - `u` is the asking unit's recorded `device`: it is that unit's. If it was found away from the
     record's `adapter`/`location`, only the **identity record** moves there (`_remember_identity`,
     saved without a config revision). The registration's binding is never rewritten from
     `_unit_ready`: that is a reactor callback, skips `_fence`, and a config-revision bump would trip a
     running load on another unit (openace/coordinator/adaptive.py:71).
   - `u` is another registered unit's: the connection goes to that unit, as in item 4.
   - `u` is nobody's: the port is closed, the table marks it as a new ACE, and it is listed as a
     candidate (section 2). The asking unit stays disconnected.
4. **Handing a port to its owner** (generalises 9d9ad25's crossed-cable path). The handover waits only
   for the owner's old session to be **dead**: its link is lost and `await_termination` has returned.
   It does **not** wait on `has_active_operation()` (openace/drivers/runtime.py:646). That check counts
   the moves, stop obligations, captures and burst windows that a unit whose link died mid-move still
   holds, and those can only be confirmed on a new session. Waiting on them would never reconnect a
   unit after a hub reset during a retract. Today's own-port reopen (`may_reopen`) does not wait on them
   either. The obligations carry over and are confirmed on the new session exactly as a reopen does
   today. If the old session still answers (it should not, for one UID on two ports), the new port
   stays closed until the old session times out. One unit never has two sessions.
5. **A cable swap between two known units** just works. Each port identifies once and goes to its UID's
   unit, and each record's last-seen hint moves. There is no refusal and no prompt.
6. **Binding collisions.** Two registrations naming one port are not refused for units with a recorded
   UID: the table settles whose it is. R9 "refuse both" stays only for units with no recorded UID.
7. **Who may record a first UID** (only for generations that report a firmware UID; item 8 is
   unaffected). A UID is recorded without a prior one only by a freshly added unit.
   `OPENACE_UNIT_ADOPT` records the UID it identified, in the same save as the registration. A unit
   that already has records (slots, routes, a letter in use) but no UID records nothing by itself: it
   would be guessing which ACE it is. The console shows one line in labels ("ACE B has no recorded
   identity; remove it and add the attached ACE again"), and the screen offers Remove.
8. **Units that never report a firmware UID** (identified only by location or cable serial): the binding
   stays their identity, as today. This design changes nothing for them.
9. **Candidate claims.** `_refresh_candidates` (openace.py:1618) counts a port as claimed only when a
   **connected** unit is on it. It matches by by-path or serial, never by tty name: a disconnected
   unit's stale tty name claims nothing.

## 2. A new UID where a known unit used to be

Example: ACE A is unplugged, and a never-seen ACE is plugged into A's cable.

- ACE A stays registered and **disconnected**. Its letter, name, slot records, tool routes, distances
  and source settings are untouched. A head holding A's filament keeps that record. Nothing is marked
  uncertain or cleared beyond what a plain disconnect does today.
- The new ACE is an **unclaimed candidate** (`unit_discovery`, `openace_ui.unclaimed_candidates`) with
  its UID from the table. It is offered `next_free_letter` over **all registered** units, absent ones
  included, so it is ACE C, never A. It does not register itself (owner default, Q1): it is added from
  the screen or with `OPENACE_UNIT_ADOPT`, and its slots start empty and unrouted.
- The console says once per plug-in or link loss, in labels: "A new ACE is attached (it would be ACE C). ACE A is not
  connected and keeps its slots and tools." There is no dialog.
- **`OPENACE_UNIT_ADOPT` identifies before it saves.** It always identifies the attached port itself
  (about a second, no motion) and never takes a UID from the table: an ACE can be swapped behind a
  cable with no session open to notice. Waiting for another opener and the identification share one
  deadline (10 s, plus 1.5 s for the connection to end), so a screen's 15 s request always gets an
  answer. An ACE that does not answer is refused ("the ACE on that USB connection did not answer;
  nothing added"): this reverses the build's earlier deviation, where a silent ACE was added without a
  UID. An ACE that answers with no firmware UID is still added, its binding as its identity (1.8). An
  ACE whose identification connection is only slow to end is not "did not answer": it is added and
  connects once that connection has ended. If the UID is a registered unit's, it is refused by label ("that is
  ACE A; nothing added") and nothing is saved. Today's `_adopt_unit` saves and only then identifies in
  `open()`; the new code never saves and then undoes. A serial or path that an absent unit's hint still
  names does not block the adoption: the UID decides.
- **Mid-print:** A's tools behave exactly as for any ACE disconnect. A change to a T routed to A pauses
  with "ACE A is not connected", and RESUME continues once A is back. openACE never routes anything to
  the new ACE, and no mid-print re-route is added. The new ACE's appearance never pauses or interrupts
  anything.

## 3. A known unit returns

Its UID identifies it on whatever port it arrives through, via the table (section 1). It gets its id,
letter and every record back with no prompt, through the normal reconnect path: presence is re-read, a
disconnect pause auto-recovers, and head sensors corroborate the heads at the next press. Its pending
stops are confirmed on the new session.

## 4. Unconfirmed stops on an absent unit

A different device can never answer as a unit any more, so the held-stop case (a new UID confirming the
old ACE's stop) cannot occur. A unit's stop is confirmed only by its own UID, and nothing releases an
absent unit's stop obligation without that UID coming back.

**Owner 2026-12-05: reconnect required.** An absent unit with an unconfirmed stop keeps today's
behaviour: RESUME and recovery ask for the ACE to be reconnected, and its own UID returning confirms the
stop. A future recovery option (continue from another connected slot on that head, or re-map heads or
tools mid-print) is tracked separately, not in this change. The alert-then-release rule proposed in the
review was not built. The replaced-unit hold (`hold_stops_of_replaced_unit`, `_replaced_unit_stops`, the
`"device %s" % previous` release in `_unit_ready`) is removed with adoption: the case it handled is gone.

**Removed:** `replacement_suspected` (runtime `describe`), the editor unit row's `replacement` field,
runtime status `"replaced"`, `replaced_reason`/`observed_record`/`accept_replacement`, `adopted`,
`crossed`, `_unit_heads_uncertain(..., replaced=True)`, and `OPENACE_UNIT_ACCEPT` (it adopted a
replacement into an existing id, the thing the owner rejects). No new status field is added.

## 5. Migration and deploy

There is no schema change. Saved state already holds, per unit, the registration binding and
`identity = {location, adapter, device}`. The owner's two units (ace0/ACE A and ace1/ACE B, with
`usb_serial` bindings and UIDs recorded) load unchanged and identify on their current cables as now.

If saved state has two units recording the same UID (possible only through a past A1 adoption), it
still loads and is not refused. The lower unit id keeps the UID. The other becomes a UID-less unit with
records (section 1.7): one console line names both by label, and the screen offers Remove.

Deploy checks:

1. Before deploying, read the printer's saved state (int-10 runs the old adopt code). Look for a
   duplicated UID across units, and for a unit whose recorded UID differs from the ACE physically on
   it. Report either one to the owner before deploying.
2. The WM+ change ships in the same deploy: stop reading `replacement`, remove the Accept control and
   `OPENACE_UNIT_ACCEPT`, and offer Remove for a UID-less unit. Coordinate with the WM+ agent by
   SendMessage.
3. Never deploy while a print runs. Walk the deploy (replug A, replug B, swap cables, plug a spare ACE
   on A's cable) before stacking anything on it.

## 6. Tests (behavioural)

Replace `test_a_changed_firmware_uid_on_the_same_binding_is_adopted`,
`test_a_reopen_that_finds_a_different_unit_adopts_it_and_keeps_the_head_record` and the ACCEPT tests.
Rewrite test_aud05_replaced_unit_stop.py and test_aud05_cable_swap.py against the new rule.

1. `test_a_new_uid_on_a_known_units_cable_is_a_new_candidate_not_that_unit`
2. `test_the_absent_unit_keeps_letter_routes_slot_records_and_distances`
3. `test_a_new_ace_is_offered_the_next_free_letter_never_an_absent_units`
4. `test_the_known_unit_returning_on_any_port_gets_its_records_back_without_a_prompt`
5. `test_a_third_ace_added_while_ace_a_is_unplugged_then_ace_a_returns_keeps_both` (the owner's scenario)
6. `test_swapped_cables_between_two_known_units_rebind_each_to_its_own_ace`
7. `test_a_port_is_identified_once_per_plug_in_and_never_reopened_by_an_absent_unit`
8. `test_the_port_table_forgets_a_port_when_it_is_unplugged_or_its_link_is_lost`
9. `test_an_absent_unit_never_opens_a_port_identified_as_another_units`
10. `test_adopting_the_new_ace_on_an_absent_units_serial_never_gives_two_units_one_tty`
11. `test_a_handover_after_a_link_lost_mid_move_reconnects_and_carries_the_obligations_over`
12. `test_a_handover_closes_and_awaits_the_owners_old_session_first`
13. `test_a_handover_keeps_the_owners_pending_stop_and_confirms_it_on_the_new_session`
14. `test_a_known_unit_found_elsewhere_moves_only_its_identity_record_and_no_config_revision`
15. `test_bind_tries_the_last_seen_hint_before_the_registration`
16. `test_two_registrations_on_one_port_are_settled_by_uid_not_refused`
17. `test_adopt_records_the_identified_uid_in_the_same_save`
18. `test_adopt_of_a_registered_uid_is_refused_by_label_and_saves_nothing`
19. `test_a_uid_less_unit_with_records_records_nothing_and_offers_remove`
20. `test_a_unit_without_a_firmware_uid_keeps_binding_identity`
21. `test_refresh_candidates_counts_only_connected_units_by_path_or_serial`
22. `test_mid_print_a_t_routed_to_the_absent_unit_pauses_as_a_disconnect_and_never_uses_the_new_ace`
23. `test_a_new_ace_appearing_mid_print_pauses_nothing`
24. `test_an_absent_units_unconfirmed_stop_alerts_on_the_first_press_and_releases_on_the_next` (dropped: owner chose reconnect-required, section 4)
25. `test_an_automatic_resume_never_shows_or_releases_an_absent_units_stop` (dropped: owner chose reconnect-required, section 4)
26. `test_an_absent_units_own_uid_returning_confirms_its_stop`
27. `test_saved_state_with_two_uid_bound_units_loads_unchanged`
28. `test_saved_state_with_a_duplicated_uid_loads_and_says_so`
29. `test_unit_rows_have_no_replacement_field`
30. `test_new_console_lines_use_labels_not_ids_and_appear_once_per_plug_in_or_link_loss`
31. `test_an_ace_swapped_behind_a_cable_with_the_usb_inventory_unchanged_is_found` (C on A's cable,
    then A back on the same cable: A reconnects through the slow re-identification)
32. `test_a_handover_keeps_the_new_port_closed_while_the_old_session_still_answers`
33. `test_ports_are_re_identified_only_while_a_uid_unit_is_absent_and_never_with_motion`
34. `test_the_recheck_never_opens_a_port_whose_owners_reopen_is_in_flight`
35. `test_the_recheck_waits_while_the_usb_inventory_is_settling`
36. `test_the_recheck_close_does_not_repeat_the_new_ace_line`
