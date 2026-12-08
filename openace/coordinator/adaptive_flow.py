"""Bounded adaptive source clearance inside the ordinary selection operation."""
import hashlib
import logging
import math

from ..model.topology import Destination
from .typed_failure import OutcomeClass as C, TypedFailure, classes_of, no_arrival_text
from .unit_caps import measures_travel
from .wording import job_retry_words, retry_words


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
        """The adaptive flow's own guard: filament it did not identify is at the head, so nothing is fed
        into it. Selection identifies such filament first (RB-28 P1); this is the backstop."""
        caps = self.printer.capabilities().heads[head]
        present = self._presence(head, caps)
        if present is None:
            return TypedFailure({C.INSPECT, C.SENSOR_UNREADABLE}, self._unreadable_text(head))
        return TypedFailure({C.INSPECT}, self._unloaded_filament_text(head))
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
        # Per-head layout. Keep it stable: persisted clearances hash the tuple.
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
        try:
            why = self._adaptive_arrive_flow(target, old, recipe, sources, op)
            pb = self.__dict__.get("_pair")
            if why and pb is not None and not pb.get("stop"):
                # §3.4.2: a slot of the pair that reads empty ends the pair as that stop, whatever reported it
                # first (an abort raised by the unit's slot event, a refused command)
                for slot in (pb["_b"], pb["_occ"]):
                    if self._slot_reads_empty(slot):
                        return self._pair_stop_or(self._pair_slot_empty(slot), pb)
                # code review S4 (§12): every other way out of the pair (a budget, the deadline, the inlet check)
                # takes B back to its pair start first, unless the operation is gone or stopping
                if not self._closed(op) and not self._aborting(op):
                    home = self._pair_home(pb)
                    if home:
                        logging.info("openace: taking %s back to its pair start after '%s' failed: %s",
                                     self._label(pb["_b"]), why, home)
                # rev 11b N2: a B left behind its pair start (its floor) is recorded where it is on every exit
                self._pair_record_b(pb)
            return why
        finally:
            self.__dict__["_pair"] = None          # code review N3

    def _adaptive_arrive_flow(self, target, old, recipe, sources, op):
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
        # RB-34: the same two tracks by the far-out reading (forward by the larger count, reverse by the smaller):
        # `source_forward` / `drift` are the near side (forward lo, reverse hi), these the hub side.
        source_forward_hi = {d: 0.0 for d in sources}
        drift_hi = {d: 0.0 for d in sources}
        clear_commanded = 0
        serial = 0
        corrections = 0
        # Set once the occupant was pulled back beyond a SAVED clearance to let the target through
        # (operator, 2026-09-26): success then records the longer total, because the saved one was short.
        extended_clearance = False
        contacted = set()
        candidates = [target] + [d for d in sources if d != target]
        cursor = 0
        # RB-25C rev 10 (§3.4.1-§3.4.3): the pair's bounds, once an occupant is known and B is the target.
        pb = None
        self.__dict__["_pair"] = None
        self.__dict__["_pair_refusal"] = None

        def begin_pair():
            nonlocal pb
            if (pb is None and occupied is not None and not discovery and recipe is not None
                    and self._rb25(target) and self._rb25(occupied)):
                pb = self._pair_begin(target, occupied, recipe, status,
                                      getattr(self, "_pair_context", None) or "load", op=op,
                                      frozen=frozen[(target.unit, target.slot)])

        def pair_step(mm):
            """An occupant step past its plan (§3.4.3): sized, clipped at E, judged past it, within U."""
            nonlocal serial, clear_commanded
            status["state"] = "clearance"
            why = self._adaptive_check(sources, frozen, op, deadline)
            if why:
                return why

            def budget(rem):
                if clear_commanded + rem > self.config.adaptive_clearance_mm:
                    return "adaptive clearance budget exhausted; inspect the hub"
                if serial >= self.config.adaptive_attempts:
                    return "adaptive attempt budget exhausted"
                return ""
            before = len(status["attempts"])
            why = self._pair_step(pb, op, mm, deadline - self.clock.now(), frozen[(occupied.unit, occupied.slot)],
                                  status["attempts"], budget)
            for row in status["attempts"][before:]:
                serial += 1
                clear_commanded += int((row.get("clearance") or {}).get("commanded_mm") or 0)
            status["rollback_mm"] = recipe.get("clearance_observed_mm", 0.0)
            if why:
                return why
            if self._presence(target.head, caps) is not False:
                return "normal rollback did not clear the inlet; inspect the head"
            status["state"] = "probing"
            return ""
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
            if pb is not None and not initial:
                return pair_step(mm)
            status["state"] = "initial_rollback" if initial else "clearance"
            # First submit the full normal rollback (900 mm). Catch-ups request only
            # its observed shortfall, before any target probe or smaller clearance correction.
            why = self._adaptive_check(sources, frozen, op, deadline)
            if why:
                return why
            if serial >= self.config.adaptive_attempts:
                return "adaptive attempt budget exhausted"
            _cap, step_cap = self._rb25c_cap(recipe) if (recipe and not initial) else (None, None)
            if step_cap is not None:
                # RB-25C §3.4: a step past the plan never takes the occupant behind where its load started
                # (on a bound from rest, only to 0.92 of it). RB-34 rev 3d (§6.3, B1): judged on the LARGER count's
                # sum, each step sized so the larger count cannot pass the bound (the slot's highest reverse ratio).
                from .pair_bounds import reverse_command_mm
                room = float(step_cap) - float(recipe.get("rb25c_w_max") or 0.0)
                sized = reverse_command_mm(room, self._r_max(occupied), main=False) if hasattr(self, "_r_max") \
                    else (int(math.floor(room)) if room >= 5 else 0)
                if not sized:
                    done = float(recipe.get("clearance_observed_mm", 0.0) or 0.0)
                    if not recipe.get("rb25c_bound_hit"):
                        # S2: the first stop at the bound continues into probing (the incoming load is protected
                        # by the swap pair's 80 mm rule); the occupant is not proven clear
                        recipe["rb25c_bound_hit"] = True
                        status["state"] = "probing"
                        return ""
                    return self._bound_reached_text(target, occupied, done)
                mm = min(mm, int(sized))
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
                # RB-34: hub clearance by the smaller count (lo, `actual_mm`); the larger (hi) separately
                recipe["clearance_observed_mm"] = recipe.get("clearance_observed_mm", 0.0) + actual
                status["rollback_mm"] = recipe["clearance_observed_mm"]
                high = back.get("high_mm")
                high = max(float(actual), float(high)) if high is not None else float(actual)
                recipe["clearance_high_mm"] = float(recipe.get("clearance_high_mm") or 0.0) + high
                # code review N1: the larger count of this withdrawal too (U is judged by it)
                recipe["rb25c_w_max"] = float(recipe.get("rb25c_w_max") or 0.0) + high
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
                    "%s did not retract during the %d mm pre-clear; check the hub before anything "
                    "else moves, then %s (%s)" % (self._label(source), preclear, job_retry_words(self), back["reason"]))
            if back["reason"]:
                return back["reason"]
            elif actual is None or not math.isfinite(actual):
                return ("%s pre-clear %d mm has no measured reverse travel; inspect the path "
                        "before advancing another source" % (self._label(source), preclear))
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
        begin_pair()
        while serial < self.config.adaptive_attempts:
            why = self._adaptive_check(sources, frozen, op, deadline)
            if why:
                return why
            source = candidates[cursor % len(candidates)] if discovery else target
            if pb is not None:
                # §3.4.2: the slot-empty flag of either slot of the pair is read before every command
                for slot in (target, occupied):
                    if self._slot_reads_empty(slot):
                        return self._pair_stop_or(self._pair_slot_empty(slot), pb)
            fast_contact = False
            if not discovery and source == target and source_forward[source] == 0:
                # Known route, retracted start (operator, 2026-09-20): a fast first leg as one bounded
                # plain feed over most of the remembered distance, then the auto-advance to the sensor.
                serial += 1
                travel, arrived, contact, why = self._fast_leg(source, op, serial, frozen[(source.unit, source.slot)])
                if why:
                    return why
                row = (self.adaptive_status.get("attempts") or [{}])[-1].get("fast_leg") \
                    if isinstance(getattr(self, "adaptive_status", None), dict) else None
                high = _high(row.get("high_mm") if isinstance(row, dict) else None, travel)
                total_forward += travel
                source_forward[source] += travel
                source_forward_hi[source] += high
                self._pair_forward(pb, travel, high)
                self._rb25c_fed_now(source)
                if arrived:
                    self._adaptive_remember_forward(source, frozen[(source.unit, source.slot)], source_forward[source])
                    status["state"] = "arrived"
                    self._adaptive_arrived(source, occupied, recipe, rb,
                                           (source_forward[source] - drift[source],
                                            source_forward_hi[source] - drift_hi[source]),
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
            probe_travel = observation.get("travel_mm")
            probe_high = _high(observation.get("high_mm"), probe_travel)   # RB-34: the larger count (far side)
            if source == target and isinstance(probe_travel, (int, float)) and math.isfinite(probe_travel):
                self._pair_forward(pb, probe_travel, probe_high)   # booked before anything can end the flow (review S4)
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
            source_forward_hi[source] += _high(probe_high, travel)
            self._rb25c_fed_now(source)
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
                if pb is not None and source == target:
                    # Code review S3: inside the pair the withdrawal is the pair's own retreat (both counts, sized,
                    # back to the pair start) and its clearance check holds before the occupant steps again.
                    before = len(status["attempts"])
                    _counts, why = self._pair_retreat(pb, op, deadline - self.clock.now(),
                                                      frozen[(source.unit, source.slot)], status["attempts"],
                                                      contact=False)
                    serial += max(0, len(status["attempts"]) - before - 1)
                    if why:
                        return why
                    withdrawal = {"reason": "", "remaining_mm": 0.0,
                                  "withdrawn_mm": float(source_forward[source])}
                else:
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
                    source_forward_hi[source] = 0.0
                    continue
                arrival = no_arrival_text(target.head, source_forward[source],
                                          "%s measured by the ACE (the smaller count); expected arrival within %.0f mm"
                                          % (self._label(source), expected))
                if withdrawn:
                    return ("%s fed %.0f mm without the %s inlet tripping (expected arrival within %.0f mm); "
                            "fed length retracted; %s" %
                            (self._label(source), source_forward[source], target.head, expected, arrival))
                return ("%s fed %.0f mm without the %s inlet tripping (expected arrival within %.0f mm); "
                        "only %.0f mm came back (%s), so it may still be in the hub; inspect the hub. %s" %
                        (self._label(source), source_forward[source], target.head, expected,
                         withdrawal.get("withdrawn_mm", 0.0), withdrawal.get("reason") or "short", arrival))
            if observation["arrived"]:
                self._adaptive_remember_forward(source, frozen[(source.unit, source.slot)], source_forward[source])
                if source == target:
                    status["state"] = "arrived"
                    self._adaptive_arrived(source, occupied, recipe, rb,
                                           (source_forward[source] - drift[source],
                                            source_forward_hi[source] - drift_hi[source]),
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
                begin_pair()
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
            if rb_target and retreat >= 200 and pb is None:
                # RB-25: a long retreat asks for the share of it (`_rest_command_mm`) that brings the filament
                # back to at or short of where it started, never past it, whichever way the ACE's counts err
                # (RB-34 §2.5; review 2026-11-30: a full retreat plus its top-up pulled the slot out of its unit).
                retreat = self._rest_command_mm(retreat)
            hub_point = None
            if (rb is not None and saved_clearance and source == target and not discovery
                    and rb.get("plan") == "hub"):
                hub_point = self._hub_point(target)
                # RB-34 M1: how far the short retreat must go is a far-side question: its forward by the larger
                # count, less its reverse by the smaller (the far track), so the retreat clears the hub. Whether
                # it stalled AT the hub stays a judgement on the near track (the far track carries each reverse
                # under-read forward, which would move a stall that stays put away from the hub cycle by cycle).
                approach_hi = source_forward_hi[source]
                approach_hi_from_start = approach_hi - drift_hi[source]
                if hub_point is not None and self._blocked_at_hub(target, approach_from_start):
                    # RB-25: blocked AT the hub, the incoming filament only has to go back clear of it
                    # (to its hub distance, plus the spring), not all the way to where it started:
                    # each 25 mm correction of the occupant is then a short push, not a whole route.
                    contact = self._start_out(target) + approach_hi_from_start
                    short = contact - (hub_point - float(self.config.hub_margin_mm))
                    retreat = int(math.ceil(min(max(float(self.config.preclear_mm), short),
                                                max(float(self.config.preclear_mm), approach_hi))
                                            + float(self.config.hub_spring_mm)))
                else:
                    hub_point = None
            if pb is not None and source == target:
                # RB-25C rev 10 (§3.4.1): back to the pair start by the larger reverse count (the hub short
                # retreat is a request clipped by the same rule), at least `hub_margin_mm + hub_spring_mm` behind
                # this contact by the smaller, before the occupant moves; disagreement is evidence only.
                before = len(status["attempts"])
                counts, why = self._pair_retreat(pb, op, deadline - self.clock.now(),
                                                 frozen[(source.unit, source.slot)], status["attempts"],
                                                 request=retreat if hub_point is not None else None)
                serial += max(0, len(status["attempts"]) - before - 1)
                if why:
                    return why
                # RB-34 H2: the pair's retreat by both counts; the near track loses the larger (eject side)
                lo, hi = counts
                actual, actual_hi = float(lo), max(float(lo), float(hi))
            else:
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
                    return ("%s's retreat of %d mm has no measured reverse travel; inspect the path"
                            % (self._label(source), retreat))
                actual_hi = _high(back.get("high_mm"), actual)
                # RB-34: the incoming filament must be back past its approach by the far-out reading: its forward
                # by the larger count, the retreat credited by the smaller (`actual`)
                required = source_forward_hi[source] + float(self.config.hub_spring_mm)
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
                        return ("%s could not be pulled all the way back out of the hub (%.0f of %.0f mm); "
                                "inspect the hub before anything else moves"
                                % (self._label(source), actual + (extra or 0.0), required))
                    actual += extra
                    actual_hi += _high(more.get("high_mm"), extra)
            if source == target:
                self._note_target_retreat(target, actual_hi)      # RB-34 H2: judged on the larger count
            # RB-34: near side (forward lo less reverse hi), far side (forward hi less reverse lo)
            drift[source] += max(0.0, actual_hi - source_forward[source])
            source_forward[source] = max(0.0, source_forward[source] - actual_hi)
            drift_hi[source] += max(0.0, actual - source_forward_hi[source])
            source_forward_hi[source] = max(0.0, source_forward_hi[source] - actual)
            if discovery:
                contacted.add(source)
                if len(contacted) == len(candidates):
                    return ("all candidate sources stalled before the inlet; no occupant or shared-path "
                            "contact established; inspect " + ", ".join(
                                self._label(d) for d in candidates))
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
                    return ("%s stalled %.0f mm out, before reaching the %s inlet and away from the hub; "
                            "target pulled back; inspect its spool and tube, then %s"
                            % (self._label(target), approach, target.head, job_retry_words(self)))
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
                return ("%s stalled after %s was pulled back all the way to its unit (%.0f mm); target "
                        "pulled back; inspect the hub and paths, then %s"
                        % (self._label(target), self._label(occupied), withdrawn, job_retry_words(self)))
            if saved_clearance:
                # Operator (2026-09-26): the target has already retreated to where it started. The saved
                # clearance may be short for THIS branch into the hub, so pull the occupant back further
                # before each retry, up to load_retries; success records the longer total.
                load_retries = status.get("load_retries", 0)
                # (in the pair, §3.4.3's E, window and U bound the steps; `load_retries` no longer does)
                if (pb is not None or load_retries < self.config.load_retries) \
                        and corrections < self.config.adaptive_corrections:
                    status["load_retries"] = load_retries + 1
                    corrections += 1
                    why = self._extend_occupant_clearance(rollback_source, status, occupied)
                    if why:
                        return why
                    extended_clearance = True
                    continue
                return ("%s stalled after %s used its saved hub clearance and %d longer retracts; target "
                        "pulled back; inspect the spool and paths, then %s"
                        % (self._label(target), self._label(occupied), load_retries, job_retry_words(self)))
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
        """The target reached the head's sensor: what the commit will learn. `forward`: (lo, hi), the net
        forward by the near-side reading (forward lo less reverse hi) and by the far-out one (RB-34 row 51)."""
        self._note_head_arrival(target, forward)
        if occupied is None or recipe is None:
            return
        self._rb25c_note_passage(occupied, recipe, extended)   # RB-25C §3.1: the hub cleared at this retract
        if rb is not None:
            # RB-25: no per-head clearance is written any more. An occupant pulled back further than its
            # hub distance said corrects that distance (the smaller one is kept).
            head = rb.get("head_mm")
            if extended and head and self._tip_net(recipe) is not None:
                # RB-33 (B3): the occupant's tip when the incoming slot passed, as a LOWER bound: the near origin less
                # the withdrawal by max(larger, smaller / f), so the hub is learned short (the safe side). With the
                # tip shaping's net unknown (B2) nothing is learned.
                w_lo = float(recipe.get("clearance_observed_mm", 0.0) or 0.0)
                w_hi = max(w_lo, float(recipe.get("clearance_high_mm") or w_lo))
                near = self._withdrawal_origin(occupied, head, recipe)
                far = self._withdrawal_origin_far(occupied, recipe)
                far = max(near, far if far is not None else near)
                out = max(0.0, near - self._near_back(w_lo, w_hi))
                self._rb25_pending_hub = (occupied, out + float(self.config.hub_margin_mm), near, far, w_lo, w_hi)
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


def _high(high, low):
    """RB-34: a move's larger count, never below its smaller; the smaller when no larger was reported."""
    try:
        low = float(low)
    except (TypeError, ValueError):
        return 0.0
    if isinstance(high, bool) or not isinstance(high, (int, float)) or not math.isfinite(high):
        return low
    return max(low, float(high))
