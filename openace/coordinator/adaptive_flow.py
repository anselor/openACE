"""Bounded adaptive source clearance inside the ordinary selection operation."""
import hashlib
import math

from ..interfaces.types import EventKind
from ..model.lane_data import identity_key

from ..model.topology import Destination


class AdaptiveFlowMixin:
    def _adaptive_sources(self, d):
        if d.is_direct or not self.printer.capabilities().heads[d.head].toolhead_sensor:
            return []
        candidates = []
        for (unit, slot), head in sorted(self.topology.wiring.items()):
            if head != d.head:
                continue
            driver = self.units.get(unit)
            if (driver is None or not self._buffer_required(Destination(head, unit, slot))
                    or not getattr(driver, "supports_motion_telemetry", False)):
                continue
            snap = driver.snapshot()
            if slot < len(snap.slots) and snap.slots[slot].present is True:
                candidates.append(Destination(head, unit, slot))
        return candidates if d in candidates else []

    def _adaptive_fingerprint_parts(self, d):
        caps = self.printer.capabilities().heads[d.head]
        # Recovery pre-clear is before the inlet datum and never enters the learned distance.
        # Keep valid existing saved routes: this split does not change their reference or units.
        return (("version", "long-rollback-v1"), ("wiring", sorted(self.topology.wiring.items())),
                ("heads", repr(self.topology.heads)), ("units", repr(self.topology.units)),
                ("capture_mm", caps.capture_mm), ("capture_step_mm", caps.capture_step_mm),
                ("paths", sorted(self.config.path_clear_mm.items())),
                ("unload_modes", sorted(self.config.unload_modes.items())),
                ("unit_identity", self._head_unit_identities(d.head) or self._unit_identity(self.units[d.unit])),
                ("config", self.config.adaptive_config_fingerprint))

    def _head_unit_identities(self, head):
        """The identities of EVERY unit wired to the head (Codex review 2026-09-20: a head-keyed
        clearance must not carry a source-specific fingerprint). One unit keeps the historical plain
        string so existing saved entries stay valid."""
        ids = sorted({self._unit_identity(self.units[u]) for (u, _s), h in self.topology.wiring.items()
                      if h == head and u in self.units})
        return ids[0] if len(ids) == 1 else tuple(ids)

    def _adaptive_fingerprint(self, d):
        # The tuple must stay byte-identical to the original flat layout: saved fingerprints hash it.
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
        if self.config.read_learned_path:
            values.append(self.config.read_learned_path(d, self._adaptive_fingerprint(d)))
        record = getattr(self, "_adaptive_forward_references", {}).get(d)
        if record and record[0] == self._adaptive_reference_key(d, frozen):
            values.append(record[1])
        return max(float(v) for v in values if isinstance(v, (int, float))
                   and not isinstance(v, bool) and math.isfinite(v) and v >= 0)

    def _adaptive_arrive(self, target, old, recipe, sources, op):
        """Return reason; arrival is established by the qualified inlet, never travel alone."""
        self._adaptive_pending = None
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
        discovery = old is None and len(sources) > 1
        total_forward = 0.0
        source_forward = {d: 0.0 for d in sources}
        clear_commanded = 0
        serial = 0
        corrections = 0
        contacted = set()
        candidates = [target] + [d for d in sources if d != target]
        cursor = 0
        # Operator rule (2026-09-20): unknown positions with the inlet reading present are the
        # normal state after an interrupted load or a restart, not a reason to halt. The identifying
        # pre-clear below retracts each source 50 mm in turn; the one whose retract clears the inlet
        # IS the occupant (an inlet clear edge attributes it as surely as a trip does). Only a known
        # occupant (old is not None) must already have a clear inlet here: its unload cleared it.
        identify_occupant = old is None and self._presence(target.head, caps) is not False
        if old is not None and self._presence(target.head, caps) is not False:
            return "adaptive entry requires a clear qualified inlet after the unload; recover unknown head attribution"
        if identify_occupant:
            # Whatever sits in the head may be in a cold nozzle: bring the head to the hottest of the
            # candidates' temperatures before any source is pulled, so nothing cold-pulls.
            temps = [float(i.nozzle_temp) for i in (self.identities.get(identity_key(s)) for s in sources)
                     if i and i.nozzle_temp]
            temp = max(temps) if temps else 0.0
            if temp and not self._heater_ready(target.head, temp, op + ":identify_heat"):
                return "head %s did not reach %.0f before identifying the filament in it" % (target.head, temp)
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
        # This is ONLY unknown-position recovery. A known loaded source follows its unload
        # recipe and saved clearance without moving any other candidate before feeding B.
        # Unknown inlet attribution is refused above; this never pulls against unknown gears.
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
            edge = None
            if identify_occupant and occupied is None:
                # Attribution needs a fresh, correlated inlet CLEAR transition during THIS source's
                # retract: a level read afterwards could be anything.
                ps = self.printer.snapshot()
                edge = self._arm(lambda e, ps=ps: (e.source == "printer" and e.session == ps.session
                                                   and e.seq > ps.seq and e.kind == EventKind.SENSOR_CHANGED
                                                   and e.data.get("head") == target.head
                                                   and e.data.get("present") is False),
                                 self.config.retract_timeout_s, op)
            back = self._adaptive_backoff(source, op, serial, preclear,
                frozen=frozen[(source.unit, source.slot)],
                require_clear=not identify_occupant,
                timeout_s=deadline-self.clock.now(),
                command_budget=self.config.adaptive_clearance_mm-clear_commanded,
                command_limit=self.config.adaptive_attempts-serial+1)
            status["attempts"].append({"source": str(source), "preclear": back})
            clear_commanded += back.get("commanded_mm", preclear)
            serial += back.get("command_count", 1) - 1
            actual = back.get("actual_mm")
            cleared_by_event = False
            if edge is not None:
                cleared_by_event = edge.result == "event"
                edge.cancel()
            if (identify_occupant and occupied is None and cleared_by_event and not back["reason"]
                    and self._presence(target.head, caps) is False):
                # This retract cleared the inlet: this source was in the head. It sits ~50 mm behind
                # the inlet now; it rolls back like any discovered occupant (unless it is the target).
                status["attempts"][-1]["note"] = "inlet cleared: this source occupied the head"
                occupied = source
                status["state"] = "identified"
                if source != target:
                    recipe = dict(frozen[(source.unit, source.slot)])
                    recipe.update(source=source, clearance_observed_mm=0.0)
                    discovery = False
            if (identify_occupant and occupied is None and back["reason"] and "no-progress" in back["reason"]
                    and self._presence(target.head, caps) is not False):
                # The ACE cannot move this source while the inlet stays present. That is NOT an
                # attribution: spool drag, a feeder jam, a hub obstruction
                # and extruder grip all look the same from the ACE. Stop pulling and pause for the
                # operator to name the filament; only a correlated inlet transition attributes.
                status["state"] = "unattributed"
                status["attempts"][-1]["note"] = "no reverse travel while the inlet reads present"
                return ("%s:%d would not retract while %s's inlet reads present; the filament in the head "
                        "cannot be attributed (candidates: %s). Confirm it with OPENACE_RECOVER HEAD=%s UNIT=<u> "
                        "SLOT=<s> CONFIRM=1, then RESUME"
                        % (source.unit, source.slot, target.head, ", ".join(str(x) for x in sources), target.head))
            if back["reason"] and "no-progress" in back["reason"]:
                # A source already rolled back to its ACE park cannot retract further; that is
                # as clear as it gets (live: green at park failed a 50 mm pre-clear).
                status["attempts"][-1]["note"] = "no reverse travel: source already at its retract limit"
            elif back["reason"]:
                return back["reason"]
            elif actual is None or not math.isfinite(actual):
                return ("%s:%d pre-clear %d mm has no measured reverse travel; inspect the path "
                        "before advancing another source" % (source.unit, source.slot, preclear))
            # Discovery has no inlet datum yet: do not put pre-clear into learned distance.

        if identify_occupant and self._presence(target.head, caps) is not False:
            return ("inlet still reads present after every source retracted %d mm; the sensor is stuck "
                    "or the filament in the head is not one of the candidates; inspect the head"
                    % int(self.config.preclear_mm))
        if identify_occupant and occupied is not None and occupied == target:
            # The target itself was in the head: it is 50 mm behind the inlet; a probe brings it back.
            occupied = None
            discovery = False

        # Known loaded A has already cleared the gears through the qualified unload recipe.
        # Reuse a measured path if that recipe executed it; otherwise do its normal long rollback
        # BEFORE the first probe of B.
        def initial_rollback_mm(source):
            """The head's saved hub clearance when it has one (live 2026-09-20: a discovered occupant
            rolled back the 900 mm default while the head's clearance was 1195, and the incoming
            filament hit it), else the configured normal rollback."""
            learned = None
            if self.config.read_learned_path is not None:
                try:
                    learned = self.config.read_learned_path(source, self._adaptive_fingerprint(source))
                except Exception:
                    learned = None
            base = int(self.config.retract_mm)
            return max(base, int(math.ceil(learned))) if learned else base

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
                    if occupied is not None and recipe is not None and not saved_clearance:
                        self._adaptive_pending = (occupied, recipe.get("clearance_observed_mm", 0.0))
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
            if recipe is not None:
                known = max(float(recipe.get("clearance_observed_mm", 0.0) or 0.0),
                            float(recipe.get("path_clear_mm", 0.0) or 0.0))
            if not known and self.config.read_learned_path is not None:
                # Discovery too: the head's saved hub clearance bounds every source wired to it
                # (live 2026-09-20: 2.7 m fed into a head whose route is 1195 mm).
                try:
                    learned = self.config.read_learned_path(source, self._adaptive_fingerprint(source))
                    known = float(learned) if learned else 0.0
                except Exception:
                    known = 0.0
            expected = (known + self.config.adaptive_arrival_margin_mm) if known else self.config.adaptive_arrival_cap_mm
            if not observation["arrived"] and source_forward[source] > expected:
                serial += 1
                self._overfeed_retract(source, op, serial, source_forward[source], frozen[(source.unit, source.slot)])
                return ("%s:%d fed %.0f mm without the %s inlet tripping (expected arrival within %.0f mm); "
                        "fed length retracted; inspect the inlet sensor and the tube at the head" %
                        (source.unit, source.slot, source_forward[source], target.head, expected))
            if observation["arrived"]:
                self._adaptive_remember_forward(source, frozen[(source.unit, source.slot)], source_forward[source])
                if source == target:
                    status["state"] = "arrived"
                    if occupied is not None and recipe is not None and not saved_clearance:
                        self._adaptive_pending = (occupied, recipe.get("clearance_observed_mm", 0.0))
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
            retreat = int(math.ceil(max(float(self.config.preclear_mm), source_forward[source])
                                    + float(self.config.hub_spring_mm)))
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
            if saved_clearance:
                # Operator (2026-09-20): the target already retreated to where it started; try the
                # load again up to load_retries before pausing.
                load_retries = status.get("load_retries", 0)
                if load_retries < self.config.load_retries:
                    status["load_retries"] = load_retries + 1
                    continue
                return ("%s:%d stalled after %s:%d used its saved hub clearance, on %d attempts; target pulled "
                        "back; inspect the spool and paths, then RESUME"
                        % (target.unit, target.slot, occupied.unit, occupied.slot, load_retries + 1))
            corrections += 1
            if corrections > self.config.adaptive_corrections:
                return "adaptive retry limit reached; obstruction location not established; inspect both sources"
            # A substantial correction between probes. Every move remains individually measured.
            why = rollback_source(100)
            if why:
                return why
        return "adaptive attempt budget exhausted; inspect the filament paths"

    def _adaptive_save_success(self):
        pending = getattr(self, "_adaptive_pending", None)
        self._adaptive_pending = None
        if pending is None:
            return
        source, measured = pending
        callback = self.config.save_learned_path
        if callback is None:
            self.last_note += "; learned clearance not saved: persistence unavailable"
            return
        try:
            callback(source, measured, self._adaptive_fingerprint(source))
            self.adaptive_status["learned"] = {"source": str(source), "clearance_mm": measured}
        except Exception as exc:
            self.last_note += "; load succeeded but learned clearance could not be saved: %s" % exc
