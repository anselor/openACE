"""Transactional command edits for registered units and physical-source settings.

The store owns saved values; the host supplies actual resource guards and applies
runtime changes only after a successful write. No discovery or device I/O lives here.
"""
import copy

from ..model.persistence import PersistenceError
from .commands import EditResult


class UnitSettingsEditor:
    def __init__(self, store, persist, job_active, unit_busy, activate, read_only_reason=None,
                 validate_candidate=None):
        self.store = store
        self.persist = persist
        self.job_active = job_active
        self.unit_busy = unit_busy
        self.activate = activate
        self.read_only_reason = read_only_reason
        self.validate_candidate = validate_candidate or (lambda candidate: "")

    def _problem(self, unit_id):
        if self.read_only_reason:
            return self.read_only_reason
        if self.persist is None:
            return 'save_variables is required; no configuration was changed'
        if self.job_active():
            return 'a job is active; change unit/source settings after the job is cleared'
        return self.unit_busy(unit_id) or ''

    def _view(self):
        return {'units': self.store.effective_registrations(),
                'sources': self.store.effective_source_settings()}

    def _commit(self, unit_id, registrations, sources, message):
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
            return EditResult(False, 'unit %s is already registered; use OPENACE_UNIT_SET' % unit_id)
        registrations = copy.deepcopy(self.store.registrations)
        registrations[unit_id] = dict(options)
        return self._commit(unit_id, registrations, self.store.source_settings,
                            'unit %s registered' % unit_id)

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
                            'unit %s settings saved' % unit_id)

    def remove(self, unit_id):
        if unit_id not in self.store.effective_registrations():
            return EditResult(False, 'unit %s is not registered' % unit_id)
        mapped = sorted(tool for tool, d in self.store.default_map.assigned().items()
                        if d.unit == unit_id)
        if mapped:
            return EditResult(False, 'unit %s is still mapped by %s; unmap those tools first' % (
                unit_id, ', '.join('T%d' % tool for tool in mapped)))
        if unit_id in (self.store.registration_overrides or {}):
            return EditResult(False, 'unit %s has an explicit config override; remove that development override first' % unit_id)
        registrations = copy.deepcopy(self.store.registrations)
        registrations.pop(unit_id, None)
        sources = {key: value for key, value in self.store.source_settings.items()
                   if not key.startswith(unit_id + ':')}
        return self._commit(unit_id, registrations, sources, 'unit %s removed' % unit_id)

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
