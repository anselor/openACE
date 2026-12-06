"""Transactional command edits for registered units and physical-source settings.

The store owns saved values; the host supplies actual resource guards and applies
runtime changes only after a successful write. No discovery or device I/O lives here.
"""
import copy

from ..model.labels import unit_title
from ..model.maps import MapError
from ..model.persistence import PersistenceError
from ..model.topology import TopologyError
from .commands import EditResult, SlotRowsRefused, assign_slot_rows


class UnitSettingsEditor:
    def __init__(self, store, persist, job_active, unit_busy, activate, read_only_reason=None,
                 validate_candidate=None, route_violations=None):
        self.store = store
        self.persist = persist
        self.job_active = job_active
        self.unit_busy = unit_busy
        self.activate = activate
        self.read_only_reason = read_only_reason
        self.validate_candidate = validate_candidate or (lambda candidate: "")
        # The tool-table editor's route guard (busy heads, loaded heads), used by `adopt`.
        self.route_violations = route_violations or (lambda topology: [])

    def _problem(self, unit_id):
        if self.read_only_reason:
            return self.read_only_reason
        if self.persist is None:
            return 'save_variables is required; no configuration was changed'
        if self.job_active():
            return 'a job is active; change unit/source settings after the job is cleared'
        return self.unit_busy(unit_id) or ''

    def _title(self, unit_id):
        """ "ACE A" for a registered unit; the id as typed for one that is not."""
        letters = getattr(self.store, "unit_letters", None) or {}
        return unit_title(letters, unit_id) if unit_id in letters else "unit %s" % unit_id

    def _view(self):
        return {'units': self.store.effective_registrations(),
                'sources': self.store.effective_source_settings()}

    def _commit(self, unit_id, registrations, sources, message):
        """`message` may be a callable: it is asked for the text only after the edit is applied, so a
        newly registered unit can be named by the letter it was just given."""
        reason = self._problem(unit_id)
        if reason:
            return EditResult(False, reason)
        previous = self._view()
        try:
            candidate = self.store.candidate_config(registrations, sources)
            literal = self.store.candidate_config_literal(candidate)
            reason = self.validate_candidate(candidate)
            if reason:
                return EditResult(False, reason)
        except (PersistenceError, ValueError, TypeError) as exc:
            return EditResult(False, str(exc))
        revision = self.store.config_revision + 1
        try:
            self.persist(literal, revision)
        except Exception as exc:
            return EditResult(False, 'persist failed; configuration and runtime are unchanged: %s' % exc)
        self.store.apply_config(candidate, revision)
        if callable(message):
            message = message()
        return self._activated(previous, message)

    def _activated(self, previous, message):
        """Bring the runtime in line with what was just saved and applied, and say so."""
        try:
            activation_note = self.activate(previous, self._view())
        except Exception as exc:
            # The saved registration is authoritative even if a port cannot open.
            # Returning success distinguishes a saved unavailable unit from a failed edit.
            return EditResult(True, '%s saved; runtime unavailable: %s' % (message, exc))
        if activation_note:
            message += "; " + str(activation_note)
        masked = []
        for key, values in self.store.registrations.items():
            effective = self.store.effective_registrations().get(key, {})
            masked += ["%s.%s" % (key, name) for name, value in values.items()
                       if effective.get(name) != value]
        for key, values in self.store.source_settings.items():
            effective = self.store.effective_source_settings(key)
            masked += ["%s.%s" % (key, name) for name, value in values.items()
                       if effective.get(name) != value]
        if masked:
            message += "; explicit config override remains effective for " + ", ".join(sorted(masked))
        return EditResult(True, message)

    def add(self, unit_id, options):
        if unit_id in self.store.effective_registrations():
            return EditResult(False, '%s (%s) is already registered; use OPENACE_UNIT_SET'
                              % (self._title(unit_id), unit_id))
        registrations = copy.deepcopy(self.store.registrations)
        registrations[unit_id] = dict(options)
        return self._commit(unit_id, registrations, self.store.source_settings,
                            lambda: '%s registered (%s)' % (self._title(unit_id), unit_id))

    def free_unit_id(self):
        """The id a unit adopted now gets: the lowest `ace<N>` nothing registered uses."""
        taken = set(self.store.effective_registrations()) | set(self.store.topology.units)
        index = 0
        while "ace%d" % index in taken:
            index += 1
        return "ace%d" % index

    def adopt(self, expected_revision, request, generation=None, identity=None):
        """Register a unit, name it and say which head each of its slots feeds, as ONE edit: one
        candidate, one save, or nothing (owner, 2026-11-28: adopting from the screen is one page and
        nothing is registered before ADOPT is pressed).

        `request`: {"usb_serial" | "usb_path", "name", "slots": [{"slot", "head"}, ...]}. A slot not
        listed, or listed with head None, is unassigned. `generation` is what the caller detected on
        the attached device (None keeps the default). `identity` is what the caller identified on it
        ({"location", "adapter", "device"}), saved in the same write (unit-is-its-UID 1.7); a USB key
        another unit's registration still names does not block an identified ACE, whose UID decides.
        Returns (EditResult, unit id or None)."""
        if type(expected_revision) is not int or expected_revision != self.store.config_revision:
            return EditResult(False, "the configuration changed since this edit was reviewed "
                                     "(revision %s, now %d); read it again" % (expected_revision,
                                                                             self.store.config_revision),
                              "stale_revision"), None
        refused = lambda text: (EditResult(False, text), None)
        if not isinstance(request, dict):
            return refused("an adoption request must be a mapping")
        unknown = sorted(str(key) for key in set(request) - {"usb_serial", "usb_path", "name", "slots"})
        if unknown:
            return refused("unknown adoption field(s): %s" % ", ".join(unknown))
        keys = [(kind, request.get(kind)) for kind in ("usb_serial", "usb_path") if request.get(kind)]
        if len(keys) != 1 or not isinstance(keys[0][1], str) or not keys[0][1].strip():
            return refused("name the device by usb_serial or usb_path, one of them")
        kind, value = keys[0][0], keys[0][1].strip()
        name = request.get("name")
        if name is not None and not isinstance(name, str):
            return refused("a unit name must be text")
        name = name if (name or "").strip() else ""
        rows = request.get("slots")
        rows = [] if rows is None else rows
        if not isinstance(rows, (list, tuple)):
            return refused("slots must be a list of {slot, head} rows")
        wanted = {}
        for row in rows:
            if not isinstance(row, dict) or set(row) - {"slot", "head"}:
                return refused("each slot row must be a mapping of slot and head")
            slot, head = row.get("slot"), row.get("head")
            if type(slot) is not int or slot < 0:
                return refused("each slot row needs a whole-number slot >= 0")
            if head is not None and not isinstance(head, str):
                return refused("a slot's head must be a head id or None")
            if slot in wanted:
                return refused("slot %d is named twice in this adoption" % (slot + 1))
            wanted[slot] = head or None
        for uid, record in sorted(self.store.effective_registrations().items()):
            if record.get(kind) == value and not (identity or {}).get("device"):
                return refused("%s (%s) already uses %s %s; nothing was adopted"
                               % (self._title(uid), uid, kind, value))
        unit_id = self.free_unit_id()
        reason = self._problem(unit_id)
        if reason:
            return refused(reason)
        registrations = copy.deepcopy(self.store.registrations)
        # The same record OPENACE_UNIT_ADD saves for a screen's adoption.
        options = {"usb_serial": None, "usb_path": None}
        options[kind] = value
        if generation:
            options["generation"] = generation
        registrations[unit_id] = options
        said = []

        def assign(default_map, topology):
            count = topology.units[unit_id].slots
            outside = sorted(slot for slot in wanted if slot >= count)
            if outside:
                raise SlotRowsRefused("slot %d does not exist: this unit has %d slots"
                                      % (outside[0] + 1, count))
            for head in sorted(set(h for h in wanted.values() if h)):
                if head not in topology.heads:
                    raise SlotRowsRefused("%r is not a configured head" % (head,))
            said.extend(assign_slot_rows(default_map, topology,
                                         [(unit_id, slot, wanted.get(slot)) for slot in range(count)],
                                         letters))

        previous = self._view()
        try:
            # The registration alone first: the binding check reads a registration-only candidate.
            plain = self.store.candidate_config(registrations, self.store.source_settings)
            letters = plain.unit_letters
            reason = self.validate_candidate(plain)
            if reason:
                return refused(reason)
            candidate = self.store.candidate_adoption(unit_id, registrations, name, assign, identity)
            topology = candidate._adoption[0]
            literal = self.store.candidate_adoption_literal(candidate)
        except (PersistenceError, SlotRowsRefused, MapError, TopologyError, ValueError, TypeError) as exc:
            return refused(str(exc) or type(exc).__name__)
        violations = self.route_violations(topology)
        if violations:
            return refused("; ".join(violations))
        revision = self.store.config_revision + 1
        try:
            self.persist(literal, revision)
        except Exception as exc:
            return refused('persist failed; configuration and runtime are unchanged: %s' % exc)
        self.store.apply_adoption(candidate, revision)
        message = "%s adopted (%s)" % (self._title(unit_id), unit_id)
        if said:
            message += ": " + ", ".join(said)
        return self._activated(previous, message), unit_id

    def set_unit(self, unit_id, options):
        if not options:
            return EditResult(False, "name at least one unit setting")
        if unit_id not in self.store.effective_registrations():
            return EditResult(False, 'unit %s is not registered; use OPENACE_UNIT_ADD' % unit_id)
        registrations = copy.deepcopy(self.store.registrations)
        # A development config may supply membership; save only explicit command fields.
        entry = registrations.setdefault(unit_id, {})
        if not entry:
            entry.update(self.store.effective_registrations()[unit_id])
        entry.update(options)
        return self._commit(unit_id, registrations, self.store.source_settings,
                            '%s settings saved (%s)' % (self._title(unit_id), unit_id))

    def remove(self, unit_id):
        if unit_id not in self.store.effective_registrations():
            return EditResult(False, 'unit %s is not registered' % unit_id)
        mapped = sorted(tool for tool, d in self.store.default_map.assigned().items()
                        if d.unit == unit_id)
        if mapped:
            return EditResult(False, '%s is still mapped by %s; unmap those tools first' % (
                self._title(unit_id), ', '.join('T%d' % tool for tool in mapped)))
        if unit_id in (self.store.registration_overrides or {}):
            return EditResult(False, '%s has an explicit config override; remove that development override first'
                              % self._title(unit_id))
        registrations = copy.deepcopy(self.store.registrations)
        registrations.pop(unit_id, None)
        sources = {key: value for key, value in self.store.source_settings.items()
                   if not key.startswith(unit_id + ':')}
        return self._commit(unit_id, registrations, sources,
                            '%s removed (%s)' % (self._title(unit_id), unit_id))

    def _source_key(self, unit_id, slot):
        unit = self.store.topology.units.get(unit_id)
        if unit is None:
            raise ValueError('unit %s is not registered' % unit_id)
        if type(slot) is not int or not 0 <= slot < unit.slots:
            raise ValueError('slot must be in 0..%d for unit %s' % (unit.slots - 1, unit_id))
        return '%s:%d' % (unit_id, slot)

    def set_source(self, unit_id, slot, options):
        if not options:
            return EditResult(False, "name at least one source setting")
        try:
            key = self._source_key(unit_id, slot)
        except ValueError as exc:
            return EditResult(False, str(exc))
        sources = copy.deepcopy(self.store.source_settings)
        sources.setdefault(key, {}).update(options)
        return self._commit(unit_id, self.store.registrations, sources,
                            'source %s settings saved' % key)

    def reset_source(self, unit_id, slot, fields):
        if not fields:
            return EditResult(False, "FIELDS must name saved settings to reset")
        try:
            key = self._source_key(unit_id, slot)
        except ValueError as exc:
            return EditResult(False, str(exc))
        sources = copy.deepcopy(self.store.source_settings)
        entry = sources.get(key, {})
        for field in fields:
            if field not in entry:
                return EditResult(False, 'source %s has no saved %s setting' % (key, field))
            entry.pop(field)
        if not entry:
            sources.pop(key, None)
        return self._commit(unit_id, self.store.registrations, sources,
                            'source %s selected settings reset' % key)
