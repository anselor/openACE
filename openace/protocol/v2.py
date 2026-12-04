"""AnyCubic ACE 2 serial framing and protobuf-style payloads.

Ported from multiACE `multiace/klipper/extras/ace_protocol_v2.py` (GPL-3.0);
ACE 2 protocol work credited to hakimio. openACE changes: unknown methods raise
ProtocolError instead of being downgraded to GET_STATUS; API renamed to the
Framing base class; raw diagnostic methods omitted.
"""
import math
import struct
from typing import Any, Dict, List, Tuple

from .common import Framing, ProtocolError, Request, Response

PREAMBLE = b"\xFF\xAA"
END_MARKER = 0xFE
FLAG_REQUEST = 0x00
FLAG_RESPONSE = 0x80
HEADER_LEN = 7
TRAILER_LEN = 3
MIN_FRAME_LEN = HEADER_LEN + TRAILER_LEN
MAX_PAYLOAD_LEN = 100


class Cmd:
    DISCOVER_DEVICE = 0
    ASSIGN_DEVICE_ID = 1
    IAP_VERSION = 5
    GET_STATUS = 6
    GET_INFO = 7
    FEED_OR_ROLLBACK = 8
    STOP_FEED_OR_ROLLBACK = 9
    UPDATE_SPEED = 10
    DRYING = 11
    SET_DRY_TEMP = 12
    GET_FILAMENT_INFO = 13
    SET_RFID_ENABLE = 14
    SET_FEED_CHECK = 19
    GET_TEMP = 64
    SET_DRY_POWER = 65
    SET_VALVE = 66
    FILAMENT_IDENTIFY = 68
    RFID_TEST = 69
    SET_FAN = 71
    GET_KEY_STATE = 73
    GET_FEED_INFO = 76

WORK_STATES = {0: 'init', 1: 'ready', 2: 'busy', 3: 'upgrade'}
SLOT_STATES = {
    0: 'ready', 1: 'feeding', 2: 'rollback', 3: 'assisting',
    4: 'rollback_assisting', 5: 'preloading', 6: 'upgrading',
    129: 'feed_error', 130: 'rollback_error', 131: 'assist_error',
    132: 'preload_error', 133: 'stuck_error', 134: 'tangled_error',
    135: 'motor_error',
}
FILAMENT_STATES = {0: 'empty', 1: 'unknown', 2: 'identified', 3: 'identifying'}
DRY_STATES = {0: 'stop', 1: 'starting', 2: 'keeping',
              3: 'stopping', 4: 'ptc_error', 5: 'ntc_error'}

def crc16_kermit(data):
    # Upstream name is misleading: init 0xFFFF makes this CRC-16/MCRF4XX
    # (check 0x6F91), not KERMIT (0x2189). Hardware-proven; do not "fix".
    crc = 0xFFFF
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = (crc >> 1) ^ 0x8408 if crc & 1 else crc >> 1
    return crc & 0xFFFF

def pb_varint(value):
    r = bytearray()
    while value > 0x7F:
        r.append((value & 0x7F) | 0x80)
        value >>= 7
    r.append(value & 0x7F)
    return bytes(r)

def pb_uint32(field, value):
    return pb_varint((field << 3) | 0) + pb_varint(int(value))

def pb_bool(field, value):
    return pb_varint((field << 3) | 0) + pb_varint(1 if value else 0)

def pb_decode_varint(data, pos, strict=False):
    result, shift = 0, 0
    while pos < len(data):
        b = data[pos]
        pos += 1
        result |= (b & 0x7F) << shift
        if not (b & 0x80):
            return result, pos
        shift += 7
        if strict and shift >= 70:
            raise ProtocolError("oversized protobuf varint")
    if strict:
        raise ProtocolError("truncated protobuf varint")
    return result, pos

def pb_decode(data, strict=False):
    fields, pos = {}, 0
    while pos < len(data):
        tag, pos = pb_decode_varint(data, pos, strict)
        fnum, wtype = tag >> 3, tag & 7
        if strict and fnum == 0:
            raise ProtocolError("invalid protobuf field number")
        if wtype == 0:
            val, pos = pb_decode_varint(data, pos, strict)
        elif wtype == 1:
            if pos + 8 > len(data):
                if strict:
                    raise ProtocolError("truncated protobuf fixed64")
                break
            val = struct.unpack_from('<d', data, pos)[0]
            pos += 8
        elif wtype == 2:
            ln, pos = pb_decode_varint(data, pos, strict)
            if strict and pos + ln > len(data):
                raise ProtocolError("truncated protobuf bytes")
            val = bytes(data[pos:pos + ln])
            pos += ln
        elif wtype == 5:
            if pos + 4 > len(data):
                if strict:
                    raise ProtocolError("truncated protobuf fixed32")
                break
            val = struct.unpack_from('<f', data, pos)[0]
            pos += 4
        else:
            if strict:
                raise ProtocolError("unsupported protobuf wire type")
            break
        fields.setdefault(fnum, []).append((wtype, val))
    return fields

def _json_number(value):
    """A float as strict JSON allows it: NaN and the infinities become strings."""
    if isinstance(value, float) and not math.isfinite(value):
        return "nan" if value != value else ("inf" if value > 0 else "-inf")
    return value


def wire_fields(payload, skip=()) -> Dict[str, List[list]]:
    """Every top-level field of a protobuf payload WITH its wire type (DRY-02 §1.1), JSON-safe.

    `{"<field>": [[wire_type, value, raw_hex], ...]}`: varints carry no raw; fixed32/fixed64 carry their
    own little-endian bytes as `raw_hex` (so an analysis can re-read them as an integer); a
    length-delimited value is its hex, given as both value and raw. Every repeat is kept, in order;
    fields in `skip` are left out. Decoding is not strict, like `pb_decode(payload, strict=False)`: a
    malformed payload gives what decoded before the fault (the caller keeps the whole payload hex)."""
    data = bytes(payload or b"")
    skip = set(int(f) for f in skip)
    out = {}  # type: Dict[str, List[list]]
    pos = 0
    while pos < len(data):
        tag, pos = pb_decode_varint(data, pos)
        if data[pos - 1] & 0x80:
            break                                         # a truncated tag
        fnum, wtype = tag >> 3, tag & 7
        if wtype == 0:
            start = pos
            val, pos = pb_decode_varint(data, pos)
            if pos == start or data[pos - 1] & 0x80:
                break                                     # a truncated varint carries no value
            entry = [0, val]
        elif wtype in (1, 5):
            width = 8 if wtype == 1 else 4
            if pos + width > len(data):
                break
            raw = data[pos:pos + width]
            val = struct.unpack('<d' if wtype == 1 else '<f', raw)[0]
            pos += width
            entry = [wtype, _json_number(val), raw.hex()]
        elif wtype == 2:
            start = pos
            ln, pos = pb_decode_varint(data, pos)
            if pos == start or data[pos - 1] & 0x80:
                break
            raw = data[pos:pos + ln]
            pos += ln
            entry = [2, raw.hex(), raw.hex()]
        else:
            break
        if fnum not in skip:
            out.setdefault(str(fnum), []).append(entry)
    return out


def _fval(fields, num, default=0):
    return fields.get(num, [(0, default)])[0][1]

def _fstr(fields, num, default=''):
    val = fields.get(num, [(2, b'')])[0][1]
    if isinstance(val, bytes):
        try:
            return val.decode('utf-8')
        except UnicodeDecodeError:
            return val.hex()
    return default

FEED_MODE_FEED = 0
FEED_MODE_ROLLBACK = 1
FEED_MODE_ASSIST = 2
FEED_MODE_ROLLBACK_ASSIST = 3


class V2Framing(Framing):
    NAME = "ace2"
    USB_IDS = (("1a86", "55d3"),)
    DEFAULT_BAUD = 230400

    def encode(self, req: Request) -> bytes:
        seq = int(req.id) & 0xFFFF
        cmd, payload = self.method_to_cmd(req.method, req.params or {})
        if len(payload) > MAX_PAYLOAD_LEN:
            raise ProtocolError("V2 payload exceeds %d bytes for %s" % (MAX_PAYLOAD_LEN, req.method))
        inner = bytearray([FLAG_REQUEST, seq & 0xFF, (seq >> 8) & 0xFF, cmd & 0xFF, len(payload) & 0xFF])
        inner.extend(payload)
        crc = crc16_kermit(bytes(inner))
        return PREAMBLE + bytes(inner) + bytes([crc & 0xFF, (crc >> 8) & 0xFF, END_MARKER])

    def decode(self, buffer: bytearray) -> List[Response]:
        results = []  # type: List[Response]
        while len(buffer) >= MIN_FRAME_LEN:
            start = buffer.find(PREAMBLE)
            if start < 0:
                if buffer.endswith(b'\xFF'):
                    del buffer[:-1]
                else:
                    del buffer[:]
                break
            if start > 0:
                del buffer[:start]
            if len(buffer) < HEADER_LEN:
                break
            payload_len = buffer[6]
            # Four lanes of three sign-extended negative int32 varints occupy
            # 4 * (3 * (1 + 10) + 2) = 140 bytes. The old 100-byte bound would
            # silently drop valid all-retract telemetry. Request limits unchanged.
            response_limit = 140 if buffer[5] == Cmd.GET_FEED_INFO else MAX_PAYLOAD_LEN
            if payload_len > response_limit:
                del buffer[:2]
                continue
            total_len = HEADER_LEN + payload_len + TRAILER_LEN
            if len(buffer) < total_len:
                break
            end_marker = buffer[total_len - 1]
            if end_marker != END_MARKER:
                del buffer[:2]
                continue
            inner = bytes(buffer[2:HEADER_LEN + payload_len])
            crc_in_frame = buffer[HEADER_LEN + payload_len] | (buffer[HEADER_LEN + payload_len + 1] << 8)
            crc_calc = crc16_kermit(inner)
            if crc_in_frame != crc_calc:
                del buffer[:total_len]
                continue
            flags = buffer[2]
            seq = buffer[3] | (buffer[4] << 8)
            cmd = buffer[5]
            payload = bytes(buffer[HEADER_LEN:HEADER_LEN + payload_len])
            del buffer[:total_len]
            if not (flags & FLAG_RESPONSE):
                continue
            response = self.response_to_common(cmd, seq, payload)
            response.payload = payload           # the bytes already sliced above: no copy, no decode
            results.append(response)
        return results

    def handshake(self) -> List[Request]:
        return [Request("discover_device"), Request("get_info")]

    def wire_fields(self, payload, skip=()):
        return wire_fields(payload or b"", skip)

    def method_to_cmd(self, method: str, params: Dict[str, Any]) -> Tuple[int, bytes]:
        if method == 'get_info':
            return Cmd.GET_INFO, b''
        if method == 'get_status':
            return Cmd.GET_STATUS, b''
        if method == 'discover_device':
            return Cmd.DISCOVER_DEVICE, b''
        if method in ('start_feed_assist', 'start_rollback_assist'):
            slot = int(params.get('index', 0))

            speed = int(params.get('speed', 10))
            payload = (pb_uint32(1, slot) + pb_uint32(2, speed)
                       + pb_uint32(3, 0) + pb_uint32(4, FEED_MODE_ASSIST if method == 'start_feed_assist' else FEED_MODE_ROLLBACK_ASSIST))
            return Cmd.FEED_OR_ROLLBACK, payload
        if method == 'stop_feed_assist':
            slot = int(params.get('index', 0))
            return Cmd.STOP_FEED_OR_ROLLBACK, pb_uint32(1, slot)
        if method == 'feed_filament':
            slot = int(params.get('index', 0))
            length = int(params.get('length', 0))
            speed = int(params.get('speed', 50))
            payload = (pb_uint32(1, slot) + pb_uint32(2, speed)
                       + pb_uint32(3, length) + pb_uint32(4, FEED_MODE_FEED))
            return Cmd.FEED_OR_ROLLBACK, payload
        if method == 'unwind_filament':
            slot = int(params.get('index', 0))
            length = int(params.get('length', 0))
            speed = int(params.get('speed', 50))
            payload = (pb_uint32(1, slot) + pb_uint32(2, speed)
                       + pb_uint32(3, length) + pb_uint32(4, FEED_MODE_ROLLBACK))
            return Cmd.FEED_OR_ROLLBACK, payload
        if method == 'stop_feed_filament':
            slot = int(params.get('index', 0))
            return Cmd.STOP_FEED_OR_ROLLBACK, pb_uint32(1, slot)
        if method == 'update_feeding_speed':
            slot = int(params.get('index', 0))
            speed = int(params.get('speed', 50))
            return Cmd.UPDATE_SPEED, pb_uint32(1, slot) + pb_uint32(2, speed)
        if method == 'get_filament_info':
            slot = int(params.get('index', 0))
            return Cmd.GET_FILAMENT_INFO, pb_uint32(1, slot)
        if method == 'drying':
            temp = int(params.get('temp', 50))
            duration = int(params.get('duration', 0))
            # Drying alone must not opt into periodic spool rotation on an occupied route.
            auto_roll = params.get('auto_roll', False)
            if type(auto_roll) is not bool:
                raise ProtocolError('drying auto_roll must be a bool')
            payload = pb_uint32(1, temp) + pb_uint32(2, duration) + pb_bool(3, auto_roll)
            return Cmd.DRYING, payload
        if method == 'drying_stop':
            return Cmd.DRYING, pb_uint32(1, 0) + pb_uint32(2, 0)
        if method == 'set_fan_speed':
            speed = int(params.get('speed', 0))
            payload = (pb_uint32(1, speed)
                       + pb_bool(2, speed > 0) + pb_bool(3, speed > 0))
            return Cmd.SET_FAN, payload
        if method == 'get_temp':
            return Cmd.GET_TEMP, b''
        if method == 'get_feed_info':
            return Cmd.GET_FEED_INFO, b''
        if method == 'get_key_state':
            return Cmd.GET_KEY_STATE, b''
        if method == 'set_rfid_enable':
            slot = int(params.get('index', 0))
            enable = bool(params.get('enable', True))
            return Cmd.SET_RFID_ENABLE, pb_uint32(1, slot) + pb_bool(2, enable)
        if method == 'filament_identify':

            slot = int(params.get('index', 0))
            return Cmd.FILAMENT_IDENTIFY, pb_uint32(1, slot)
        if method == 'rfid_test':

            enable = bool(params.get('enable', True))
            return Cmd.RFID_TEST, pb_bool(1, enable)
        if method == 'set_dry_temp':
            temp = int(params.get('temp', 50))
            return Cmd.SET_DRY_TEMP, pb_uint32(1, temp)
        if method == 'set_valve':
            v1 = bool(params.get('v1', False))
            v2 = bool(params.get('v2', False))
            return Cmd.SET_VALVE, pb_bool(1, v1) + pb_bool(2, v2)
        if method == 'set_feed_check':
            check_len = int(params.get('check_length', 254))
            error_len = int(params.get('error_length', 254))
            return Cmd.SET_FEED_CHECK, (pb_uint32(1, check_len)
                                        + pb_uint32(2, error_len))
        if method == 'assign_device_id':
            return Cmd.ASSIGN_DEVICE_ID, (
                pb_uint32(1, int(params.get('uid1', 0)))
                + pb_uint32(2, int(params.get('uid2', 0)))
                + pb_uint32(3, int(params.get('uid3', 0)))
                + pb_uint32(4, int(params.get('device_id', 1))))
        raise ProtocolError("unsupported method %r for ACE 2" % method)

    def response_to_common(self, cmd: int, seq: int, payload: bytes) -> Response:
        ret = {'id': seq, 'code': 0, 'msg': 'success', 'result': {}}
        if payload:
            try:
                fields = pb_decode(payload, strict=(cmd in (Cmd.GET_STATUS, Cmd.GET_FEED_INFO)))
            except ProtocolError:
                # A malformed status envelope cannot establish that any slot was reported.
                fields = {}
            if cmd == Cmd.DISCOVER_DEVICE:
                ret['result'] = {
                    'uid1': _fval(fields, 1),
                    'uid2': _fval(fields, 2),
                    'uid3': _fval(fields, 3),
                }
            elif cmd == Cmd.GET_INFO:
                version = _fstr(fields, 1, '')
                boot = _fstr(fields, 2, '')
                ret['result'] = {
                    'model': 'ACE 2 Pro',
                    'firmware': version,
                    'boot_version': boot,
                }
            elif cmd == Cmd.GET_STATUS:
                ret['result'] = self._decode_status(fields)
            elif cmd == Cmd.GET_TEMP:
                ret['result'] = {
                    'box1_temp': _fval(fields, 1, 0.0),
                    'box2_temp': _fval(fields, 2, 0.0),
                    'ptc1_temp': _fval(fields, 3, 0.0),
                    'ptc2_temp': _fval(fields, 4, 0.0),
                    'env_temp': _fval(fields, 5, 0.0),
                    'env_humidity': _fval(fields, 6, 0.0),
                }
            elif cmd in (Cmd.GET_FILAMENT_INFO, Cmd.FILAMENT_IDENTIFY):
                sku = _fstr(fields, 3, '')
                ftype = _fstr(fields, 4, '')
                color = [0, 0, 0]
                for wtype, color_payload in fields.get(5, []):
                    if wtype != 2:
                        continue
                    csub = pb_decode(color_payload)
                    rgba = _fval(csub, 1, 0)

                    color = [(rgba >> 24) & 0xFF,
                             (rgba >> 16) & 0xFF,
                             (rgba >> 8) & 0xFF]
                    break
                ret['result'] = {
                    'index': _fval(fields, 1, 0),
                    'sku': sku,
                    'type': ftype,
                    'brand': '',
                    'color': color,
                    'rfid': 2 if ftype else 0,
                }
            elif cmd == Cmd.GET_FEED_INFO:
                ret['result'] = self._decode_feed_info(fields)
            elif cmd == Cmd.GET_KEY_STATE:

                ret['result'] = {'fields': {
                    str(k): _fval(fields, k, 0) for k in fields
                }}
            else:
                code = _fval(fields, 1, 0)
                if isinstance(code, int) and code != 0:
                    ret['code'] = code
                    ret['msg'] = 'error_%d' % code
        if cmd == Cmd.GET_FEED_INFO and not payload:
            ret['result'] = self._decode_feed_info({})
        return Response(ret['id'], ret['code'], ret['msg'], ret['result'], command=cmd)

    def _decode_feed_info(self, fields):
        # Reference only, no code copied: hakimio ace2-pro.proto, immutable raw
        # revision 1ea53a1a96bdd86b5eb65bb31ba79b10d71e13b2 (gist history
        # 9c90ebf61ea3fd403b3b4aaa865cfd5a213421d8). Proto3 FeedInfo is
        # int32 steps=1, length=2, decoder=3; response repeats lanes in field 1.
        # Simon-CR 87c6c3b docs/08: length and decoder already express mm.
        entries = fields.get(1, [])
        slots = []
        for index in range(4):
            lane = {'index': index, 'steps': None, 'length': None,
                    'decoder': None, 'valid': False, 'reason': '',
                    'fields_valid': {}, 'defaulted': [],
                    'padded': index >= len(entries)}
            slots.append(lane)
            if len(entries) > 4:
                lane['reason'] = 'unexpected lane count'
                continue
            if lane['padded']:
                lane['reason'] = 'lane absent'
                continue
            wire, payload = entries[index]
            if wire != 2:
                lane['reason'] = 'lane has wrong wire type'
                continue
            try:
                sub = pb_decode(payload, strict=True)
            except ProtocolError:
                lane['reason'] = 'malformed lane'
                continue
            errors = []
            for number, name in enumerate(('steps', 'length', 'decoder'), 1):
                values = sub.get(number, [])
                valid = True
                value = None
                if not values:
                    value = 0
                    lane['defaulted'].append(name)
                elif len(values) != 1 or values[0][0] != 0:
                    valid = False
                else:
                    raw = values[0][1]
                    # Accept uint32 representation and canonical sign-extended
                    # int32 negatives, but not arbitrary truncation of uint64.
                    if (0 <= raw <= 0xffffffff or
                            0xffffffff80000000 <= raw <= 0xffffffffffffffff):
                        value = raw & 0xffffffff
                        if value >= 0x80000000:
                            value -= 0x100000000
                    else:
                        valid = False
                lane[name] = value
                lane['fields_valid'][name] = valid
                if not valid:
                    errors.append(name)
            lane['valid'] = not errors
            lane['reason'] = ('invalid fields: ' + ', '.join(errors)) if errors else ''
        return {'feed_info': slots}

    def _decode_status(self, fields):
        slots = []
        for wtype, slot_payload in fields.get(9, []):
            if wtype != 2:
                continue
            try:
                sub = pb_decode(slot_payload, strict=True)
                valid = True
            except ProtocolError:
                sub, valid = {}, False
            slot_state = SLOT_STATES.get(_fval(sub, 1, 0), 'unknown') if valid else 'unknown'
            # ZR-Ultra / ACE 2 V1.1.31, 2026-09-18: the three empty slots omit field 2.
            # Apply protobuf's zero default ONLY inside a valid, actually reported slot.
            # Malformed, duplicate, future values and synthesized padding stay unknown.
            values = sub.get(2, [])
            defaulted = valid and not values
            filament_value = (0 if defaulted else
                              values[0][1] if valid and len(values) == 1 and values[0][0] == 0
                              and type(values[0][1]) is int else None)
            filament_state = FILAMENT_STATES.get(filament_value)

            slots.append({
                'index': len(slots),
                'filament_state': filament_value, 'filament_word': filament_state,
                'filament_defaulted': defaulted,
                'padded': False,
                'status': filament_state if filament_state != 'identified' else 'ready',
                'slot_status': slot_state,
                'sku': '', 'type': '',
                'rfid': 2 if filament_state == 'identified' else 0,
                'brand': '',
                'color': [0, 0, 0],
            })
        while len(slots) < 4:
            slots.append({
                'index': len(slots),
                'status': None, 'slot_status': 'unknown',
                'filament_state': None, 'filament_word': None, 'padded': True,
                'filament_defaulted': False,
                'sku': '', 'type': '', 'rfid': 0, 'brand': '',
                'color': [0, 0, 0],
            })

        dry_status = {'status': 'stop', 'target_temp': 0,
                      'duration': 0, 'remain_time': 0}
        dry_reported = False
        dry_present = 2 in fields
        for wtype, dry_payload in fields.get(2, []):
            if wtype != 2:
                continue
            try:
                dsub = pb_decode(dry_payload)
            except Exception:
                dry_status = dict(dry_status, status='unknown')
                break
            dry_reported = any(wt == 0 for wt, _ in dsub.get(1, []))
            dry_status = {
                'status': DRY_STATES.get(_fval(dsub, 1, 0), 'unknown'),
                'target_temp': _fval(dsub, 2, None),
                'duration': _fval(dsub, 3, None),
                'remain_time': _fval(dsub, 4, None),
            }
            break

        any_busy = any(
            s.get('slot_status') in ('feeding', 'rollback', 'preloading')
            for s in slots)
        return {
            'status': 'busy' if any_busy else 'ready',
            'dryer_status': dry_status,
            'dryer_status_reported': dry_reported,
            'dryer_status_present': dry_present,
            'temp_reported': 3 in fields,
            'humidity_reported': 4 in fields,
            'temp': _fval(fields, 3, 0),
            'humidity': _fval(fields, 4, 0),
            'enable_rfid': 1 if _fval(fields, 5, 0) else 0,
            'fan_speed': 0,
            'feed_assist_count': _fval(fields, 7, 0),
            'cont_assist_time': float(_fval(fields, 8, 0)),
            'slots': slots,
        }
