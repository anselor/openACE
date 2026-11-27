"""Sparse declared unit/source configuration, separate from observed motion evidence."""
import math
import re


class PersistenceError(Exception):
    pass


REGISTRATION_KEYS = frozenset(('generation', 'usb_serial', 'usb_path', 'slots', 'assist_mode',
                              'stop_survives_disconnect', 'feed_speed', 'retract_speed', 'max_feed_mm'))
# Declared policy default; it is not measured geometry or motion authority.
DEFAULT_FEEDER_HOLD_MM = 100

SOURCE_KEYS = frozenset(('path_clear_mm', 'unload_mode', 'feeder_hold_mm', 'feeder_to_inlet_mm'))


def _mapping(value, keys, label):
    if not isinstance(value, dict) or set(value) - keys:
        raise PersistenceError('%s must be a mapping of supported settings' % label)
    return dict(value)


def _integer(value, label):
    if isinstance(value, bool):
        raise PersistenceError('%s must be a positive integer' % label)
    try:
        number = int(value)
        if str(number) != str(value).strip() and number != value:
            raise ValueError(value)
        if number <= 0:
            raise ValueError(value)
    except (TypeError, ValueError, OverflowError):
        raise PersistenceError('%s must be a positive integer' % label)
    return number


def _positive(value, label):
    try:
        if isinstance(value, bool):
            raise ValueError(value)
        number = float(value)
        if not math.isfinite(number) or number <= 0:
            raise ValueError(value)
    except (TypeError, ValueError, OverflowError):
        raise PersistenceError('%s must be finite and positive' % label)
    return number


def validated_registration(uid, sparse_dict):
    if not isinstance(uid, str) or not re.fullmatch(r'[A-Za-z0-9_-]+', uid):
        raise PersistenceError('registration id must be a nonempty stable identifier')
    result = _mapping(sparse_dict, REGISTRATION_KEYS, 'registration %s' % uid)
    for key, value in list(result.items()):
        if key in ('usb_serial', 'usb_path'):
            if value is not None and (not isinstance(value, str) or not value.strip()):
                raise PersistenceError('%s must be a nonempty string or None' % key)
            result[key] = value.strip() if value is not None else None
        elif key in ('slots', 'feed_speed', 'retract_speed', 'max_feed_mm'):
            result[key] = _integer(value, key)
            if key in ('feed_speed', 'retract_speed') and result[key] > 100:
                raise PersistenceError('%s must be in 1..100' % key)
        elif key == 'stop_survives_disconnect':
            if type(value) is bool:
                continue
            text = str(value).lower().strip()
            if text not in ('true', 'false', '1', '0', 'yes', 'no'):
                raise PersistenceError('%s must be a boolean' % key)
            result[key] = text in ('true', '1', 'yes')
        elif key == 'generation' and value not in ('ace', 'ace2'):
            raise PersistenceError('generation must be ace or ace2')
        elif key == 'assist_mode' and value not in ('disabled', 'device_bounded', 'buffer'):
            raise PersistenceError('invalid assist_mode')
    if result.get('usb_serial') and result.get('usb_path'):
        raise PersistenceError('registration must choose one USB binding')
    generation = result.get('generation')
    assist = result.get('assist_mode')
    if generation == 'ace' and assist == 'buffer':
        raise PersistenceError('ace does not support buffer assist')
    if assist == 'buffer' and result.get('stop_survives_disconnect'):
        raise PersistenceError('buffer regulation does not establish stop_survives_disconnect')
    return result


def validated_source_settings(key, sparse_dict):
    if not isinstance(key, str) or not re.fullmatch(r'[A-Za-z0-9_-]+:(0|[1-9][0-9]*)', key):
        raise PersistenceError('source key must be unit:slot')
    result = _mapping(sparse_dict, SOURCE_KEYS, 'source %s' % key)
    for name, value in list(result.items()):
        if name == 'unload_mode':
            if value not in ('pairs', 'rollback_assist'):
                raise PersistenceError('invalid unload_mode')
        elif name == 'path_clear_mm':
            result[name] = _integer(value, name)
            if result[name] > 1000:
                raise PersistenceError('path_clear_mm must be in 1..1000')
        else:
            result[name] = _positive(value, name)
    if ('feeder_hold_mm' in result and 'feeder_to_inlet_mm' in result
            and result['feeder_to_inlet_mm'] <= result['feeder_hold_mm']):
        raise PersistenceError('feeder_to_inlet_mm must exceed feeder_hold_mm')
    return result


def validated_registrations(records):
    if not isinstance(records, dict):
        raise PersistenceError('registrations must be a mapping')
    result, bindings = {}, set()
    for uid, entry in records.items():
        valid = validated_registration(uid, entry)
        for kind in ('usb_serial', 'usb_path'):
            if valid.get(kind):
                binding = (kind, valid[kind])
                if binding in bindings:
                    raise PersistenceError('duplicate unit binding %s:%s' % binding)
                bindings.add(binding)
        result[uid] = valid
    return result


def validated_sources(records):
    if not isinstance(records, dict):
        raise PersistenceError('source_settings must be a mapping')
    return {key: validated_source_settings(key, entry) for key, entry in records.items()}
