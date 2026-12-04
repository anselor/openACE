import pytest
from openace.protocol.common import Request, ProtocolError
from openace.protocol.v2 import (V2Framing, Cmd, crc16_kermit, pb_uint32, pb_bool, pb_decode,
                                 PREAMBLE, END_MARKER, FLAG_RESPONSE)


def response_frame(seq: int, cmd: int, payload: bytes) -> bytes:
    """GENERATED, not captured.

    This builds a frame with the same CRC function the decoder uses, so it proves the decoder is the
    inverse of this construction -- not that either matches an ACE 2. Only a byte capture from hardware
    can do that, and none exists yet; every fixture in this file is generated and is labelled so
    (phase-3 R14). An independently sourced fixture must carry its provenance in a comment: where the
    bytes came from, when, and from which firmware.
    """
    inner = bytes([FLAG_RESPONSE, seq & 0xFF, seq >> 8, cmd, len(payload)]) + payload
    crc = crc16_kermit(inner)
    return PREAMBLE + inner + bytes([crc & 0xFF, crc >> 8, END_MARKER])


def test_crc16_kermit_reference():
    # CRC-16/MCRF4XX check value; matches multiACE's hardware-proven implementation (init 0xFFFF)
    assert crc16_kermit(b"123456789") == 0x6F91


def test_encode_feed_filament_payload():
    f = V2Framing()
    data = f.encode(Request("feed_filament", {"index": 2, "length": 120, "speed": 50}, 5))
    assert data[:2] == PREAMBLE and data[-1] == END_MARKER
    assert data[2] == 0x00                       # request flag
    assert data[3] | (data[4] << 8) == 5         # seq
    assert data[5] == Cmd.FEED_OR_ROLLBACK
    payload = data[7:7 + data[6]]
    fields = pb_decode(payload)
    assert fields[1][0][1] == 2 and fields[2][0][1] == 50 and fields[3][0][1] == 120 and fields[4][0][1] == 0


def test_unknown_method_is_refused_not_downgraded():
    f = V2Framing()
    with pytest.raises(ProtocolError, match="unsupported method"):
        f.method_to_cmd("bogus", {})


def test_decode_status_normalizes_slots():
    f = V2Framing()
    # status payload: field 9 repeated slot messages {1: slot_state, 2: filament_state}
    slot0 = pb_uint32(1, 1) + pb_uint32(2, 2)   # feeding, identified
    slot1 = pb_uint32(1, 0) + pb_uint32(2, 0)   # ready, empty
    payload = (bytes([0x4A, len(slot0)]) + slot0 + bytes([0x4A, len(slot1)]) + slot1
               + pb_uint32(3, 25))               # temp
    out = f.decode(bytearray(response_frame(9, Cmd.GET_STATUS, payload)))
    assert len(out) == 1
    r = out[0]
    assert r.id == 9 and r.ok
    assert r.result["status"] == "busy"
    assert r.result["slots"][0]["slot_status"] == "feeding" and r.result["slots"][0]["status"] == "ready"
    assert r.result["slots"][1]["status"] == "empty"
    assert len(r.result["slots"]) == 4 and r.result["temp"] == 25


def test_decode_rejects_bad_crc_and_ignores_request_frames():
    f = V2Framing()
    good = response_frame(1, Cmd.GET_STATUS, b"")
    bad = bytearray(good); bad[-2] ^= 0xFF
    assert f.decode(bytearray(bad)) == []
    req = bytearray(good); req[2] = 0x00
    inner = bytes(req[2:-3]); crc = crc16_kermit(inner); req[-3] = crc & 0xFF; req[-2] = crc >> 8
    assert f.decode(req) == []


def test_error_code_surfaces_in_response():
    f = V2Framing()
    out = f.decode(bytearray(response_frame(4, Cmd.FEED_OR_ROLLBACK, pb_uint32(1, 3))))
    assert out[0].code == 3 and not out[0].ok and out[0].msg == "error_3"


def test_handshake_and_ids():
    f = V2Framing()
    assert [r.method for r in f.handshake()] == ["discover_device", "get_info"]
    assert ("1a86", "55d3") in f.USB_IDS and f.DEFAULT_BAUD == 230400


def test_start_feed_assist_encodes_no_length_so_no_device_side_bound_is_carried():
    """R21: the evidence behind refusing to claim `assist_device_bounded` on ACE 2.

    `_method_to_v2` builds the FEED_OR_ROLLBACK payload for assist with `pb_uint32(3, 0)` -- the length
    field is a literal zero, whatever the caller asks for. So there is no wire mechanism that carries an
    assist bound, and a configuration option claiming the device bounds assist would be a claim the
    bytes contradict. Asserted on the EMITTED BYTES rather than on the source, so the day the encoding
    changes, this test is what notices.
    """
    framing = V2Framing()
    frame = framing.encode(Request("start_feed_assist", {"index": 2, "speed": 30, "length": 40}, 7))
    payload = frame[7:7 + frame[6]]
    fields = pb_decode(payload)
    assert fields[1][0][1] == 2                   # slot
    assert fields[2][0][1] == 30                  # speed
    assert fields[3][0][1] == 0                   # length: ZERO, although 40 was asked for
    assert fields[4][0][1] == 2                   # FEED_MODE_ASSIST

    bounded = framing.encode(Request("feed_filament", {"index": 2, "speed": 30, "length": 40}, 7))
    assert pb_decode(bounded[7:7 + bounded[6]])[3][0][1] == 40   # a bounded feed does carry its length


@pytest.mark.parametrize('sub', [
    b'\x10',                    # field 2 varint with no value
    b'\x10\x80',               # unterminated value
    b'\x15\x00',               # truncated fixed32 field 2
    b'\x11\x00',               # truncated fixed64 field 2
    b'\x12\x02\x00',           # truncated length-delimited field 2
    b'\x80',                    # unterminated tag
    b'\x00',                    # invalid field zero
    b'\x13',                    # unsupported wire type (group)
    b'\x10' + b'\x80' * 10,     # oversized varint
])
def test_malformed_slot_never_acquires_omitted_empty_default(sub):
    from openace.drivers.status import normalize_v2
    payload = b'\x4a' + bytes([len(sub)]) + sub
    result = V2Framing().decode(bytearray(response_frame(1, Cmd.GET_STATUS, payload)))[0].result
    slot = result['slots'][0]
    assert slot['filament_state'] is None and slot['filament_word'] is None
    assert slot['filament_defaulted'] is False
    assert normalize_v2(result).slot(0).present is None


@pytest.mark.parametrize('payload', [b'\x4a\x05\x08\x00', b'\x4a\x80', b'\x4a'])
def test_truncated_status_envelope_cannot_fabricate_a_reported_empty_slot(payload):
    from openace.drivers.status import normalize_v2
    result = V2Framing().decode(bytearray(response_frame(1, Cmd.GET_STATUS, payload)))[0].result
    assert all(s.present is None for s in normalize_v2(result).slots)


@pytest.mark.parametrize('sub', [b'', pb_uint32(1, 0), pb_uint32(12, 55)])
def test_valid_reported_slot_defaults_omitted_filament_to_zero(sub):
    from openace.drivers.status import normalize_v2
    payload = b'\x4a' + bytes([len(sub)]) + sub
    result = V2Framing().decode(bytearray(response_frame(1, Cmd.GET_STATUS, payload)))[0].result
    entry = result['slots'][0]
    assert entry['filament_state'] == 0 and entry['filament_word'] == 'empty'
    assert entry['filament_defaulted'] is True and entry['padded'] is False
    assert normalize_v2(result).slot(0).present is False
    assert all(s.present is None for s in normalize_v2(result).slots[1:])


# ---------------------------------------------------------------- DRY-02: payload and wire_fields
import json  # noqa: E402
import struct  # noqa: E402

from openace.protocol.v2 import pb_varint, wire_fields  # noqa: E402


def _fixed32(field, value):
    return pb_varint((field << 3) | 5) + struct.pack('<f', value)


def _fixed64(field, value):
    return pb_varint((field << 3) | 1) + struct.pack('<d', value)


def _bytes(field, data):
    return pb_varint((field << 3) | 2) + pb_varint(len(data)) + data


def test_v2_responses_carry_their_payload_and_v1_leaves_it_none():
    from openace.protocol.v1 import V1Framing
    payload = pb_uint32(3, 24) + pb_uint32(4, 41)
    response = V2Framing().decode(bytearray(response_frame(7, Cmd.GET_STATUS, payload)))[0]
    assert response.payload == payload
    assert response.result['temp'] == 24          # the normal path decodes exactly as before
    from openace.protocol.v1 import FRAME_END, FRAME_START, calc_crc
    reply = json.dumps({"id": 5, "code": 0, "msg": "success", "result": {"status": "ready"}}).encode()
    frame = (FRAME_START + struct.pack("<H", len(reply)) + reply + struct.pack("<H", calc_crc(reply))
             + bytes([FRAME_END]))
    v1 = V1Framing()
    decoded = v1.decode(bytearray(frame))
    assert decoded and decoded[0].result == {"status": "ready"} and decoded[0].payload is None
    assert v1.wire_fields(b"\x08\x01") is None and V2Framing().wire_fields(b"\x08\x01") == {"1": [[0, 1]]}


def test_wire_fields_keeps_each_wire_type_with_its_raw_bytes():
    payload = pb_uint32(3, 24) + _fixed32(4, 41.5) + _fixed64(5, 27.25)
    fields = wire_fields(payload)
    assert fields["3"] == [[0, 24]]                                  # varint: no raw
    assert fields["4"] == [[5, 41.5, struct.pack('<f', 41.5).hex()]]
    assert fields["5"] == [[1, 27.25, struct.pack('<d', 27.25).hex()]]
    assert "1" not in fields                                         # an absent field is absent


def test_wire_fields_keeps_every_repeat_and_skips_what_it_is_told():
    payload = pb_uint32(1, 1) + pb_uint32(1, 2) + _bytes(9, b"\x08\x00") + _bytes(9, b"\x08\x01")
    assert wire_fields(payload)["1"] == [[0, 1], [0, 2]]
    assert wire_fields(payload)["9"] == [[2, "0800", "0800"], [2, "0801", "0801"]]
    assert "9" not in wire_fields(payload, skip=(9,))


def test_wire_fields_decodes_the_nested_dryer_block_the_same_way():
    dryer = pb_uint32(1, 1) + pb_uint32(2, 45) + _fixed32(4, 28.0)
    payload = _bytes(2, dryer) + pb_uint32(3, 24)
    outer = wire_fields(payload)
    assert outer["2"] == [[2, dryer.hex(), dryer.hex()]]
    inner = wire_fields(bytes.fromhex(outer["2"][0][2]))
    assert inner == {"1": [[0, 1]], "2": [[0, 45]], "4": [[5, 28.0, struct.pack('<f', 28.0).hex()]]}


@pytest.mark.parametrize("tail", [b"\x25\x00\x00", b"\x20", b"\x20\x80", b"\x12\x05\x01"])
def test_a_malformed_payload_gives_what_decoded(tail):
    payload = pb_uint32(3, 24) + tail
    fields = wire_fields(payload)
    assert fields.get("3") == [[0, 24]]
    json.dumps(fields, allow_nan=False)


def test_nan_and_infinite_floats_are_strings_so_the_record_is_strict_json():
    payload = _fixed32(1, float("nan")) + _fixed32(2, float("inf")) + _fixed64(3, float("-inf"))
    fields = wire_fields(payload)
    assert [fields[k][0][1] for k in ("1", "2", "3")] == ["nan", "inf", "-inf"]
    assert fields["1"][0][2] == struct.pack('<f', float("nan")).hex()
    json.dumps({"fields": fields}, allow_nan=False)
