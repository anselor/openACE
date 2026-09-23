"""Generated protobuf fixtures, not hardware captures.

Schema: hakimio gist 551915aa02b7e248721bed672ad46e0b history
9c90ebf61ea3fd403b3b4aaa865cfd5a213421d8, ace2-pro.proto raw revision
1ea53a1a96bdd86b5eb65bb31ba79b10d71e13b2. Proto3 int32 siblings.
"""
import struct

import pytest

from openace.protocol.common import Request
from openace.protocol.v2 import Cmd, V2Framing, pb_uint32, pb_varint
from tests.protocol.test_v2 import response_frame


def lane(payload):
    return b'\x0a' + pb_varint(len(payload)) + payload


def int32(number, value):
    return pb_uint32(number, value if value >= 0 else value & 0xffffffffffffffff)


def decode(payload):
    frame = response_frame(12, Cmd.GET_FEED_INFO, payload)
    result, = V2Framing().decode(bytearray(frame))
    assert result.id == 12
    return result.result['feed_info']


def test_read_command_has_no_motion_parameters():
    frame = V2Framing().encode(Request('get_feed_info', {}, 12))
    assert frame[5:7] == bytes([76, 0])


def test_four_lanes_signed_and_zero_independent_siblings():
    values = [(123, 10, 2), (-123, -10, -2), (0, 0, 0), (12, 1, 4)]
    payload = b''.join(lane(b''.join(int32(i, v) for i, v in enumerate(row, 1)))
                       for row in values)
    slots = decode(payload)
    assert [(s['steps'], s['length'], s['decoder']) for s in slots] == values
    assert all(s['valid'] and not s['padded'] and not s['defaulted'] for s in slots)


def test_present_empty_message_defaults_zero_but_missing_lane_does_not():
    slots = decode(lane(b''))
    assert slots[0]['valid']
    assert [slots[0][name] for name in ('steps', 'length', 'decoder')] == [0, 0, 0]
    assert slots[0]['defaulted'] == ['steps', 'length', 'decoder']
    assert all(s['padded'] and not s['valid'] and s['decoder'] is None for s in slots[1:])


@pytest.mark.parametrize('bad', [pb_uint32(1, 3), b'\x0a\x01\x80', b'\x0a\x02\x0d\x00'])
def test_invalid_lane_preserves_following_lane_index(bad):
    slots = decode(bad + lane(int32(3, 17)))
    assert slots[0]['index'] == 0 and not slots[0]['valid']
    assert slots[1]['index'] == 1 and slots[1]['decoder'] == 17


@pytest.mark.parametrize('payload', [b'', b'\x0a\x05\x08', b'\x0a\x00\x80'])
def test_absent_or_truncated_envelope_never_fabricates_valid_zero(payload):
    assert all(not s['valid'] and s['decoder'] is None for s in decode(payload))


@pytest.mark.parametrize('bad', [
    pb_uint32(3, 1) + pb_uint32(3, 2),
    b'\x1d' + struct.pack('<f', 1.0),
    b'\x1d' + struct.pack('<f', float('nan')),
    b'\x19' + struct.pack('<d', float('inf')),
    b'\x1a\x00',
    pb_uint32(3, 1 << 40),
    pb_uint32(3, 1 << 64),
])
def test_invalid_field_is_unavailable_without_discarding_valid_sibling(bad):
    slot = decode(lane(int32(1, 42) + bad))[0]
    assert not slot['valid'] and slot['decoder'] is None
    assert slot['steps'] == 42 and slot['fields_valid']['steps']
    assert not slot['fields_valid']['decoder']
    assert 'decoder' in slot['reason']


@pytest.mark.parametrize('raw, expected', [
    (0x7fffffff, 2147483647), (0x80000000, -2147483648),
    (0xffffffff, -1), (0xffffffff80000000, -2147483648),
    (0xffffffffffffffff, -1),
])
def test_int32_boundaries(raw, expected):
    slot = decode(lane(pb_uint32(3, raw)))[0]
    assert slot['valid'] and slot['decoder'] == expected


def test_unknown_fields_are_ignored_without_changing_lane_order():
    slots = decode(pb_uint32(99, 4) + lane(int32(3, 8) + pb_uint32(55, 123)))
    assert slots[0]['valid'] and slots[0]['decoder'] == 8
    assert slots[1]['padded']


def test_more_than_four_lanes_is_unavailable_not_truncated():
    assert all(not s['valid'] for s in decode(lane(b'') * 5))


def test_four_negative_lanes_fit_the_response_limit():
    payload = b"".join(lane(int32(1, -123) + int32(2, -10) + int32(3, -10))
                       for _ in range(4))
    assert len(payload) == 140
    slots = decode(payload)
    assert len(slots) == 4 and all(s["valid"] and s["decoder"] == -10 for s in slots)
