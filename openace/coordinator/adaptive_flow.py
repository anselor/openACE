"""Bounded adaptive source clearance inside the ordinary selection operation."""
import hashlib
import math

from ..model.topology import Destination
from .typed_failure import OutcomeClass as C, TypedFailure, classes_of, no_arrival_text
from .unit_caps import measures_travel


class AdaptiveFlowMixin:
    def _adaptive_sources(self, d):
        if d.is_direct or not self.printer.capabilities().heads[d.head].toolhead_sensor:
            return []
        candidates = []
        seen = set()
        for (unit, slot), head in sorted(self.topology.wiring.items()):
            if head != d.head:
                continue
            if (unit, slot) in seen:
                continue
            seen.add((unit, slot))
            driver = self.units.get(unit)
            if (driver is None or not self._buffer_required(Destination(head, unit, slot))
                    or not measures_travel(driver)):
                continue
            snap = driver.snapshot()
            if slot < len(snap.slots) and snap.slots[slot].present is True:
                candidates.append(Destination(head, unit, slot))
        return candidates if d in candidates else []

    def _unattributed_head_refusal(self, head, sources):
        """Operator decision D3 ("pause for now"): the head holds filament of unresolved provenance
        (its inlet does not read clear and no verified record names the source). Nothing retracts a
        candidate to find out; the operator names it, empties the head or forgets the record."""
        caps = self.printer.capabilities().heads[head]
        present = self._presence(head, caps)
        what = "is unreadable" if present is None else "reads present"
        return TypedFailure(
            {C.INSPECT} | ({C.SENSOR_UNREADABLE} if present is None else set()),
            "head %s: inlet sensor %s but the filament in it is not attributed to a source (candidates: "
            "%s); openACE does not retract candidates to identify it. Check the head, then OPENACE_RECOVER "
            "HEAD=%s with CONFIRM=1 UNIT=<u> SLOT=<s> (that filament is in the head) or FORGET=1, or "
            "remove the filament by hand and run OPENACE_RECOVER HEAD=%s; then RESUME"
            % (head, what, ", ".join(str(s) for s in sources) or "none", head, head))

    def _adaptive_fingerprint_parts(self, d):
        caps = self.printer.capabilities().heads[d.head]
        routes = sorted((unit, slot, head) for (unit, slot), head in self.topology.wiring.items()
                        if head == d.head)
        route_keys = {"%s:%d" % (unit, slot) for unit, slot, _head in routes}
        # Recovery pre-clear is before the inlet datum and never enters the learned distance.
        # Keep valid existing saved routes: this split does not change their reference or units.
        parts = (("version", "long-rollback-v2-head-scoped"), ("wiring", routes),
                ("heads", repr(self.topology.heads[d.head])),
                ("units", tuple((unit, repr(self.topology.units[unit]))
                                for unit in sorted({u for u, _s, _h in routes}))),
                ("capture_mm", caps.capture_mm), ("capture_step_mm", caps.capture_step_mm),
                ("paths", sorted((key, value) for key, value in self.config.path_clear_mm.items()
                                 if key in route_keys)),
                ("unload_modes", sorted((key, value) for key, value in self.config.unload_modes.items()
                                        if key in route_keys)),
                ("unit_identity", self._head_unit_identities(d.head) or self._unit_identity(self.units[d.unit])))
        geometry = sorted((key, sorted((name, value) for name, value in settings.items()
                                      if name in ("feeder_hold_mm", "feeder_to_inlet_mm")))
                          for key, settings in self.config.source_settings.items()
                          if key in route_keys and any(name in settings for name in
                                                      ("feeder_hold_mm", "feeder_to_inlet_mm")))
        # No new declared geometry means exactly the deployed tuple layout/hash.
        return parts + (("source_geometry", geometry),) if geometry else parts

    def _head_unit_identities(self, head):
        """The identities of every unit routed to the head. One unit uses the compact scalar form;
        multiple units use a stable sorted tuple."""
        ids = sorted({self._unit_identity(self.units[u]) for (u, _s), h in self.topology.wiring.items()
                      if h == head and u in self.units})
        return ids[0] if len(ids) == 1 else tuple(ids)

    def _adaptive_fingerprint(self, d):
        # 2026-09-24 deliberately changed this to a per-head layout, invalidating the older global
        # fingerprints once. Keep this layout stable from here on: persisted clearances hash the tuple.
        value = tuple(v for _k, v in self._adaptive_fingerprint_parts(d))
        return hashlib.sha256(repr(value).encode("utf-8")).hexdigest()

    def adaptive_fingerprint_report(self, d):
        """Diagnostics: the fingerprint and a short hash of each input, so a saved clearance that stops
        matching can be traced to the input that moved (live 2026-09-20: the fingerprint changed across
        a restart with no config change)."""
        parts = {k: hashlib.sha256(repr(v).encode("utf-8")).hexdigest()[:12]
                 for k, v in self._adaptive_fingerprint_parts(d)}
        return {"fingerprint": self._adaptive_fingerprint(d), "parts": parts}

    def _adaptive_check(self, sources, frozen, op, deadline):
        why = self._closed(op)    # I4: checked before every primitive of the flow
        if why:
            return why
        if self.clock.now() >= deadline:
            return "adaptive swap time budget exhausted; inspect the filament paths"
        if self._aborting(op):
            return "adaptive swap aborted: " + self._aborting(op)
        why = self._unit_stop_refusal(*(d.unit for d in sources))
        if why:
            return why
        for d in sources:
            unit = self.units[d.unit]
            snap = unit.snapshot()
            saved = frozen[(d.unit, d.slot)]
            if (not snap.connected or snap.session != saved["session"] or
                    self._unit_identity(unit) != saved["unit_identity"] or
                    self.topology.head_for_slot(d.unit, d.slot) != d.head):
                return "adaptive source session, identity or wiring changed; recovery required"
        return ""

    def _adaptive_reference_key(self, d, frozen):
        return (frozen["session"], frozen["unit_identity"], self._adaptive_fingerprint(d))

    def _adaptive_remember_forward(self, d, frozen, mm):
        references = getattr(self, "_adaptive_forward_references", {})
        references = {route: record for route, record in references.items()
                      if self.topology.head_for_slot(route.unit, route.slot) == route.head}
        key = self._adaptive_reference_key(d, frozen)
        previous = references.get(d)
        previous_mm = previous[1] if previous and previous[0] == key else 0.0
        references[d] = (key, max(0.0, mm, previous_mm))
        self._adaptive_forward_references = references

    def _adaptive_rollback_reference(self, d, frozen):
        key = "%s:%d" % (d.unit, d.slot)
        values = [0.0]
        if key in self.config.path_clear_mm:
            values.append(self.config.path_clear_mm.get(key, 0))
        record = getattr(self, "_adaptive_forward_references", {}).get(d)
        if record and record[0] == self._adaptive_reference_key(d, frozen):
            values.append(record[1])
        return max(float(v) for v in values if isinstance(v, (int, float))
                   and not isinstance(v, bool) and math.isfinite(v) and v >= 0)

    def _adaptive_arrive(self, target, old, recipe, sources, op):
        """Return reason; arrival is established by the qualified inlet, never travel alone."""
        if old is not None and old not in sources:
            return "previous source is unavailable for adaptive clearance; inspect its presence and connection"
        deadline = (getattr(self, "_selection_adaptive_deadline", None)
                    or self.clock.now() + self.config.adaptive_timeout_s)
        frozen = {(d.unit, d.slot): self._adaptive_freeze(d) for d in sources}
        status = {"state": "probing", "attempts": [], "source": str(target),
                  "learned": None, "reason": ""}
        self.adaptive_status = status
        caps = self.printer.capabilities().heads[target.head]
        saved_clearance = old is not None and recipe.get(
            "clearance_known", bool(recipe.get("path_clear_mm", 0)
                                    or recipe.get("clearance_observed_mm", 0)))
        status["path"] = ("unknown_positions" if old is None else
                          "saved_clearance" if saved_clearance else "learn_clearance")
        occupied = old
        # RB-25: the departing slot's withdrawal was planned from its own distances (spec S0, S4).
        rb = recipe.get("rb25") if (recipe is not None and old is not None) else None
        discovery = old is None and len(sources) > 1
        total_forward = 0.0
        source_forward = {d: 0.0 for d in sources}
        # How far each retreat took a source back beyond its own approach (the hub spring): the next
        # approach starts that much further back (RB-25: where a contact is, measured from rest).
        drift = {d: 0.0 for d in sources}
        clear_commanded = 0
        serial = 0
        corrections = 0
        # Set once the occupant was pulled back beyond a SAVED clearance to let the target through
        # (operator, 2026-09-26): success then records the longer total, because the saved one was short.
        extended_clearance = False
        contacted = set()
        candidates = [target] + [d for d in sources if d != target]
        cursor = 0
        # Adaptive entry needs a clear qualified inlet. A known occupant (old is not None) cleared it
        # through its unload. Operator decision D3 ("pause for now"): filament of unresolved
        # provenance in the head is never identified by retracting candidate sources to guess.
        # Selection refuses that before anything moves (`_unattributed_head_refusal`); this re-check
        # keeps the flow itself from pulling against unknown gears.
        if old is not None and self._presence(target.head, caps) is not False:
            return "adaptive entry requires a clear qualified inlet after the unload; recover unknown head attribution"
        if old is None and self._presence(target.head, caps) is not False:
            return self._unattributed_head_refusal(target.head, sources)
        def rollback_source(mm, initial=False):
            nonlocal serial, clear_commanded
            status["state"] = "initial_rollback" if initial else "clearance"
            # First submit the full normal rollback (900 mm). Catch-ups request only
            # its observed shortfall, before any target probe or smaller clearance correction.
            why = self._adaptive_check(sources, frozen, op, deadline)
            if why:
                return why
            if serial >= self.config.adaptive_attempts:
                return "adaptive attempt budget exhausted"
            if clear_commanded + mm > self.config.adaptive_clearance_mm:
                return "adaptive clearance budget exhausted; inspect the hub"
            serial += 1
            back = self._adaptive_backoff(
                occupied, op, serial, mm, frozen=frozen[(occupied.unit, occupied.slot)],
                require_clear=not initial, rollback=True, timeout_s=deadline-self.clock.now(),
                command_budget=self.config.adaptive_clearance_mm-clear_commanded,
                command_limit=self.config.adaptive_attempts-serial+1)
            status["attempts"].append({"source": str(occupied),
                                       "initial_rollback" if initial else "clearance": back})
            clear_commanded += back.get("commanded_mm", mm)
            serial += back.get("command_count", 1) - 1
            actual = back.get("actual_mm")
            if actual is not None:
                recipe["clearance_observed_mm"] = recipe.get("clearance_observed_mm", 0.0) + actual
                status["rollback_mm"] = recipe["clearance_observed_mm"]
            if back["reason"]:
                return back["reason"]
            if self._presence(target.head, caps) is not False:
                return "normal rollback did not clear the inlet; inspect the head"
            status["state"] = "probing"
            return ""

        # The merger can translate through `hub_spring_mm` of spring travel. First withdraw EVERY
        # candidate `preclear_mm`, sequentially, and require measured reverse beyond that travel.
        # This is ONLY unknown-position recovery, entered with a clear inlet. A known loaded source
        # follows its unload recipe and saved clearance without moving any other candidate before
        # feeding B. Unknown inlet attribution is refused above; this never pulls against unknown gears.
        for source in sources if old is None else []:
            why = self._adaptive_check(sources, frozen, op, deadline)
            if why:
                return why
            if serial >= self.config.adaptive_attempts:
                return "adaptive attempt budget exhausted before source pre-clear"
            preclear = int(self.config.preclear_mm)
            if clear_commanded + preclear > self.config.adaptive_clearance_mm:
                return "adaptive clearance budget exhausted before source pre-clear"
            serial += 1
            status["state"] = "preclear"
            back = self._adaptive_backoff(source, op, serial, preclear,
                frozen=frozen[(source.unit, source.slot)],
                require_clear=True,
                timeout_s=deadline-self.clock.now(),
                command_budget=self.config.adaptive_clearance_mm-clear_commanded,
                command_limit=self.config.adaptive_attempts-serial+1)
            status["attempts"].append({"source": str(source), "preclear": back})
            clear_commanded += back.get("commanded_mm", preclear)
            serial += back.get("command_count", 1) - 1
            actual = back.get("actual_mm")
            # Track 1 (I3): decide on the typed classes, never the reason text. NO_PROGRESS is the
            # unit's measured verdict that this source did not move.
            stuck = C.NO_PROGRESS in classes_of(back["reason"])
            if stuck:
                # Operator decision D3 (2026-10-02, catalogue L6): a source that did not move is no
                # longer assumed to be "at its retract limit" (live: green at park failed a 50 mm
                # pre-clear) while the next source is moved through the same hub -- it may be held
                # IN the hub. End the pre-clear and pause, naming the slot; nothing else moves.
                status["state"] = "preclear_stuck"
                status["attempts"][-1]["note"] = "no reverse travel during pre-clear"
                return TypedFailure(
                    classes_of(back["reason"]) | {C.INSPECT},
                    "slot %s:%d did not retract during the %d mm pre-clear; check the hub before anything "
                    "else moves, then RESUME (%s)" % (source.unit, source.slot, preclear, back["reason"]))
            if back["reason"]:
                return back["reason"]
            elif actual is None or not math.isfinite(actual):
                return ("%s:%d pre-clear %d mm has no measured reverse travel; inspect the path "
                        "before advancing another source" % (source.unit, source.slot, preclear))
            # Discovery has no inlet datum yet: do not put pre-clear into learned distance.

        # Known loaded A has already cleared the gears through the qualified unload recipe.
        # Reuse a measured path if that recipe executed it; otherwise do its normal long rollback
        # BEFORE the first probe of B.
        def initial_rollback_mm(source):
            """The normal rollback, or what the head's other slots measured (RB-27 review X2)."""
            return self._fallback_floor(source) if self._rb25(source) else int(self.config.retract_mm)

        if occupied is not None and not recipe.get("clearance_observed_mm", 0):
            why = rollback_source(initial_rollback_mm(occupied), initial=True)
            if why:
                return why
        while serial < self.config.adaptive_attempts:
            why = self._adaptive_check(sources, frozen, op, deadline)
            if why:
                return why
            source = candidates[cursor % len(candidates)] if discovery else target
            fast_contact = False
            if not discovery and source == target and source_forward[source] == 0:
                # Known route, retracted start (operator, 2026-09-20): a fast first leg as one bounded
                # plain feed over most of the remembered distance, then the auto-advance to the sensor.
                serial += 1
                travel, arrived, contact, why = self._fast_leg(source, op, serial, frozen[(source.unit, source.slot)])
                if why:
                    return why
                total_forward += travel
                source_forward[source] += travel
                if arrived:
                    self._adaptive_remember_forward(source, frozen[(source.unit, source.slot)], source_forward[source])
                    status["state"] = "arrived"
                    self._adaptive_arrived(source, occupied, recipe, rb, source_forward[source] - drift[source],
                                           saved_clearance, extended_clearance)
                    return ""
                fast_contact = contact
            serial += 1
            status["state"] = "probing"
            if fast_contact:
                # the fast leg met something: handled exactly like a stalled probe (retreat first)
                observation = {"reason": "", "travel_mm": 0.0, "arrived": False, "contact": True}
            else:
                observation = self._adaptive_probe(source, op, serial,
                    time_s=min(self.config.adaptive_probe_s, deadline - self.clock.now()),
                    frozen=frozen[(source.unit, source.slot)],
                    command_limit=self.config.adaptive_attempts-serial+1)
            serial += max(1, observation.get("command_count", 1))-1
            status["attempts"].append({"source": str(source), "probe": dict(observation)})
            why = self._adaptive_check(sources, frozen, op, deadline)
            if why:
                return why
            if observation["reason"]:
                return observation["reason"]
            travel = observation["travel_mm"]
            if travel is None or not math.isfinite(travel) or travel < 0:
                return "adaptive probe has no reliable measured forward travel"
            total_forward += travel
            source_forward[source] += travel
            if total_forward > self.config.adaptive_travel_mm:
                return "adaptive forward-travel budget exhausted; inspect the filament paths"
            # Live 2026-09-20: a probe ran 4.2 m without the inlet tripping (sensor or path fault).
            # Once the route length is known -- the occupant's measured clearance or a saved one --
            # the incoming filament must arrive within that plus a margin, or something is wrong.
            known = 0.0
            if self._rb25(source) and (rb is not None or recipe is None or recipe.get("rb25")):
                # RB-25: the slot's OWN route bounds its arrival (from where it starts), never the
                # occupant's withdrawal, which is only the stretch behind the hub.
                known = float(self._arrival_length(source) or 0.0)
                if not known and self._longest_other_route(source):
                    # Its own route unknown: the head's longest known route bounds nothing tighter than
                    # the general cap (review: a longer slot must not fail as an overfeed).
                    known = max(float(self._longest_other_route(source)),
                                float(self.config.adaptive_arrival_cap_mm) - self.config.adaptive_arrival_margin_mm)
            elif recipe is not None:
                known = max(float(recipe.get("clearance_observed_mm", 0.0) or 0.0),
                            float(recipe.get("path_clear_mm", 0.0) or 0.0))
            expected = (known + self.config.adaptive_arrival_margin_mm) if known else self.config.adaptive_arrival_cap_mm
            if not observation["arrived"] and source_forward[source] > expected:
                serial += 1
                withdrawal = self._overfeed_retract(source, op, serial, source_forward[source],
                                                    frozen[(source.unit, source.slot)],
                                                    command_limit=self.config.adaptive_attempts-serial+1)
                # Every command it issued counts against the attempt budget (Codex, 2026-09-26).
                serial += max(0, int(withdrawal.get("command_count", 1)) - 1)
                # The occupant moves only once the incoming filament is PROVEN out of the hub: a failed
                # or partial withdrawal leaves it in the shared path (hub-jam rule; Codex, 2026-09-26).
                withdrawn = not withdrawal.get("reason") and withdrawal.get("remaining_mm", 1.0) <= 0
                if withdrawn and occupied is not None and source == target and not discovery \
                        and corrections < self.config.adaptive_corrections \
                        and serial < self.config.adaptive_attempts:
                    # Operator, 2026-09-26: the incoming filament did not arrive after the occupant was
                    # pulled back -- live, pink stopped 24 mm short in the hub and green fed past it
                    # without reaching the head. The incoming filament is back where it started (above);
                    # now pull the occupant back further and try again. Success records the longer total.
                    corrections += 1
                    why = self._extend_occupant_clearance(rollback_source, status, occupied)
                    if why:
                        return why
                    extended_clearance = True
                    source_forward[source] = 0.0
                    continue
                arrival = no_arrival_text(target.head, source_forward[source],
                                          "%s:%d measured by the ACE encoder; expected arrival within %.0f mm"
                                          % (source.unit, source.slot, expected))
                if withdrawn:
                    return ("%s:%d fed %.0f mm without the %s inlet tripping (expected arrival within %.0f mm); "
                            "fed length retracted; %s" %
                            (source.unit, source.slot, source_forward[source], target.head, expected, arrival))
                return ("%s:%d fed %.0f mm without the %s inlet tripping (expected arrival within %.0f mm); "
                        "only %.0f mm came back (%s), so it may still be in the hub; inspect the hub. %s" %
                        (source.unit, source.slot, source_forward[source], target.head, expected,
                         withdrawal.get("withdrawn_mm", 0.0), withdrawal.get("reason") or "short", arrival))
            if observation["arrived"]:
                self._adaptive_remember_forward(source, frozen[(source.unit, source.slot)], source_forward[source])
                if source == target:
                    status["state"] = "arrived"
                    self._adaptive_arrived(source, occupied, recipe, rb, source_forward[source] - drift[source],
                                           saved_clearance, extended_clearance)
                    return ""
                # Discovery has identified A at the inlet, ahead of the gears. Immediately
                # run its normal long rollback; no small-step walk from the toolhead.
                occupied = source
                discovery = False
                recipe = dict(frozen[(source.unit, source.slot)])
                recipe.update(source=source, clearance_observed_mm=0.0)
                why = rollback_source(initial_rollback_mm(source), initial=True)
                if why:
                    return why
                continue
            if not observation.get("contact"):
                # A telemetry-validated finite chunk advanced without slipping. Keep this source.
                # ACE feed assist only restores remembered position, so it is never a probe here.
                continue
            why = self._adaptive_check(sources, frozen, op, deadline)
            if why or serial >= self.config.adaptive_attempts:
                return why or "adaptive attempt budget exhausted"
            serial += 1
            # OPERATOR RULE: the filament that just made contact is retracted clear of the hub
            # BEFORE anything else moves -- by everything it advanced in this approach plus the
            # hub's spring travel (never less than the pre-clear distance), not a token back-off.
            approach = source_forward[source]
            approach_from_start = approach - drift[source]
            retreat = int(math.ceil(max(float(self.config.preclear_mm), source_forward[source])
                                    + float(self.config.hub_spring_mm)))
            rb_target = rb is not None and source == target and not discovery and self._rb25(target)
            if rb_target and retreat >= 200:
                # RB-25: the ACE under-reads reverse travel, so a long retreat asks for the share of it
                # that brings the filament back to where it started, not ~5 % past it (review
                # 2026-11-30: a full retreat plus its top-up pulled the slot out of its unit).
                retreat = self._rest_command_mm(retreat)
            hub_point = None
            if (rb is not None and saved_clearance and source == target and not discovery
                    and rb.get("plan") == "hub"):
                hub_point = self._hub_point(target)
                if hub_point is not None and self._blocked_at_hub(target, approach_from_start):
                    # RB-25: blocked AT the hub, the incoming filament only has to go back clear of it
                    # (to its hub distance, plus the spring), not all the way to where it started:
                    # each 25 mm correction of the occupant is then a short push, not a whole route.
                    contact = self._start_out(target) + approach_from_start
                    short = contact - (hub_point - float(self.config.hub_margin_mm))
                    retreat = int(math.ceil(min(max(float(self.config.preclear_mm), short),
                                                max(float(self.config.preclear_mm), approach))
                                            + float(self.config.hub_spring_mm)))
                else:
                    hub_point = None
            # A retreat undoes this source's own approach; it is not clearance of the occupant and
            # does not count against adaptive_clearance_mm (the cap on the departing filament).
            back = self._adaptive_backoff(source, op, serial, retreat,
                                         frozen=frozen[(source.unit, source.slot)], rollback=True,
                                         timeout_s=deadline-self.clock.now(),
                command_limit=self.config.adaptive_attempts-serial+1)
            serial += back.get("command_count", 1) - 1
            status["attempts"].append({"source": str(source), "backoff": back, "retreat_mm": retreat})
            if back["reason"]:
                return back["reason"]
            actual = back.get("actual_mm")
            if actual is None or not math.isfinite(actual):
                return ("%s:%d retreat of %d mm has no measured reverse travel; inspect the path"
                        % (source.unit, source.slot, retreat))
            required = source_forward[source] + float(self.config.hub_spring_mm)
            if hub_point is not None or rb_target:
                required = min(required, retreat - 10.0)     # its own measured retreat (RB-25)
            if occupied is not None and not discovery and actual < required:
                # The retreat may credit up to its motion tolerance short. Before the occupant is pulled
                # further, the incoming filament must be measured back past its approach AND the hub's
                # spring travel, or the two can still meet in the moving hub (Codex, 2026-09-26).
                rest = int(math.ceil(required - actual + float(self.config.hub_spring_mm)))
                serial += 1
                more = self._adaptive_backoff(source, op, serial, rest,
                                              frozen=frozen[(source.unit, source.slot)], rollback=True,
                                              timeout_s=deadline-self.clock.now(),
                                              command_limit=self.config.adaptive_attempts-serial+1)
                serial += more.get("command_count", 1) - 1
                status["attempts"].append({"source": str(source), "backoff": more, "retreat_mm": rest})
                extra = more.get("actual_mm")
                if more["reason"] or extra is None or not math.isfinite(extra) or actual + extra < required:
                    return ("%s:%d could not be pulled all the way back out of the hub (%.0f of %.0f mm); "
                            "inspect the hub before anything else moves"
                            % (source.unit, source.slot, actual + (extra or 0.0), required))
                actual += extra
            if source == target:
                self._note_target_retreat(target, actual)
            drift[source] += max(0.0, actual - source_forward[source])
            source_forward[source] = max(0.0, source_forward[source] - actual)
            if discovery:
                contacted.add(source)
                if len(contacted) == len(candidates):
                    return ("all candidate sources stalled before the inlet; no occupant or shared-path "
                            "contact established; inspect " + ", ".join(
                                "%s:%d" % (d.unit, d.slot) for d in candidates))
                cursor += 1
                continue
            if occupied is None:
                return "source is not advancing to the inlet; inspect spool and filament path"
            if saved_clearance and rb is not None and rb.get("plan") == "hub" and rb.get("head_mm"):
                # RB-25 S4: the target has retreated (hub-jam rule). Blocked AT the hub means the
                # occupant is not clear of it: its hub distance is short. Pull it back a little further
                # (`hub_backoff_step_mm`) and retry, never past its own head distance (all the way
                # home); success saves the corrected, smaller hub distance.
                if not self._blocked_at_hub(target, approach_from_start):
                    return ("%s:%d stalled %.0f mm out, before reaching the %s inlet and away from the hub; "
                            "target pulled back; inspect its spool and tube, then RESUME"
                            % (target.unit, target.slot, approach, target.head))
                step = int(self.config.hub_backoff_step_mm)
                withdrawn = float(recipe.get("clearance_observed_mm", 0.0) or 0.0)
                if withdrawn + step <= float(rb["head_mm"]) and serial < self.config.adaptive_attempts:
                    corrections += 1
                    status.setdefault("extensions", []).append({"source": str(occupied), "mm": step})
                    why = rollback_source(step)
                    if why:
                        return why
                    extended_clearance = True
                    continue
                return ("%s:%d stalled after %s:%d was pulled back all the way to its unit (%.0f mm); target "
                        "pulled back; inspect the hub and paths, then RESUME"
                        % (target.unit, target.slot, occupied.unit, occupied.slot, withdrawn))
            if saved_clearance:
                # Operator (2026-09-26): the target has already retreated to where it started. The saved
                # clearance may be short for THIS branch into the hub, so pull the occupant back further
                # before each retry, up to load_retries; success records the longer total.
                load_retries = status.get("load_retries", 0)
                if load_retries < self.config.load_retries and corrections < self.config.adaptive_corrections:
                    status["load_retries"] = load_retries + 1
                    corrections += 1
                    why = self._extend_occupant_clearance(rollback_source, status, occupied)
                    if why:
                        return why
                    extended_clearance = True
                    continue
                return ("%s:%d stalled after %s:%d used its saved hub clearance and %d longer retracts; target "
                        "pulled back; inspect the spool and paths, then RESUME"
                        % (target.unit, target.slot, occupied.unit, occupied.slot, load_retries))
            corrections += 1
            if corrections > self.config.adaptive_corrections:
                return "adaptive retry limit reached; obstruction location not established; inspect both sources"
            # A substantial correction between probes. Every move remains individually measured.
            why = rollback_source(100)
            if why:
                return why
        return "adaptive attempt budget exhausted; inspect the filament paths"

    def _extend_occupant_clearance(self, rollback_source, status, occupied):
        """Pull the occupant back `clearance_extension_mm` beyond where its unload left it, so an incoming
        filament that could not get past it in the hub can try again. The actual travel adds to the
        recipe's observed clearance, which is what a success then saves."""
        mm = int(getattr(self.config, "clearance_extension_mm", 100))
        if (getattr(self, "_selection_unload_recipe", None) or {}).get("rb25"):
            mm = int(self.config.hub_backoff_step_mm)     # RB-25: retired for measuring units
        status.setdefault("extensions", []).append({"source": str(occupied), "mm": mm})
        return rollback_source(mm)

    def _adaptive_arrived(self, target, occupied, recipe, rb, forward, saved_clearance, extended):
        """The target reached the head's sensor: what the commit will learn."""
        self._note_head_arrival(target, forward)
        if occupied is None or recipe is None:
            return
        if rb is not None:
            # RB-25: no per-head clearance is written any more. An occupant pulled back further than its
            # hub distance said corrects that distance (the smaller one is kept).
            head = rb.get("head_mm")
            if extended and head:
                withdrawn = float(recipe.get("clearance_observed_mm", 0.0) or 0.0)
                out = max(0.0, float(head) - withdrawn)
                self._rb25_pending_hub = (occupied, out + float(self.config.hub_margin_mm),
                                          self._withdrawal_origin(occupied, head, recipe), withdrawn)
            return

    def _start_out(self, target) -> float:
        start = getattr(self, "_rb25_start", None)
        if start is not None and start[0] == target and start[1] in ("exact", "staged"):
            return float(start[2] or 0.0)
        return 0.0

    def _hub_point(self, target):
        """Where `target` meets the shared hub, measured from rest, when known: its hub distance plus the
        margin, or where this swap's staging left it plus the margin."""
        margin = float(self.config.hub_margin_mm)
        hub, _head = self._distances(target)
        if hub is not None:
            return hub + margin
        start = getattr(self, "_rb25_start", None)
        if start is not None and start[0] == target and start[1] == "staged":
            return float(start[2] or 0.0) + margin
        return None

    def _blocked_at_hub(self, target, approach) -> bool:
        """Whether a contact `approach` mm into this feed (from where it started) is at the shared hub
        (spec S4: within the margin, the hub spring and 25 mm of the hub point)."""
        margin, spring = float(self.config.hub_margin_mm), float(self.config.hub_spring_mm)
        point = self._hub_point(target)
        if point is None:
            return approach <= margin + spring + 25.0
        return self._start_out(target) + approach <= point + spring + 25.0
