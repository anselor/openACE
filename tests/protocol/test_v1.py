import json
import struct
import pytest
from openace.protocol.common import Request, ProtocolError
from openace.protocol.v1 import V1Framing, calc_crc, FRAME_START, FRAME_END


def frame(payload: bytes, crc=None, end=FRAME_END) -> bytes:
    crc = calc_crc(payload) if crc is None else crc
    return FRAME_START + struct.pack("<H", len(payload)) + payload + struct.pack("<H", crc) + bytes([end])


def test_crc_known_vector():
    # DuckACE/ACEResearch CRC-16 variant; vectors computed with multiACE's calc_crc on 2026-09-15.
    assert calc_crc(b"") == 0xFFFF
    assert calc_crc(b'{"id": 1, "method": "get_status"}') == 0x7284


def test_encode_produces_valid_frame_round_trip():
    f = V1Framing()
    data = f.encode(Request("get_status", {}, 7))
    assert data[:2] == FRAME_START and data[-1] == FRAME_END
    payload_len = struct.unpack("<H", data[2:4])[0]
    payload = data[4:4 + payload_len]
    assert json.loads(payload) == {"id": 7, "method": "get_status", "params": {}}
    responses = f.decode(bytearray(frame(b'{"id": 7, "code": 0, "msg": "success", "result": {"status": "ready"}}')))
    assert len(responses) == 1 and responses[0].id == 7 and responses[0].result["status"] == "ready"


def test_decode_rejects_bad_crc_and_bad_end_marker():
    f = V1Framing()
    good = b'{"id": 1, "code": 0, "msg": "ok", "result": {}}'
    assert f.decode(bytearray(frame(good, crc=0x1234))) == []
    assert f.decode(bytearray(frame(good, end=0x00))) == []


def test_decode_handles_partial_and_garbage_prefix():
    f = V1Framing()
    good = frame(b'{"id": 2, "code": 0, "msg": "ok", "result": {}}')
    buf = bytearray(b"\x00\x01" + good[:10])
    assert f.decode(buf) == []           # partial: nothing consumed past the start marker
    buf.extend(good[10:])
    out = f.decode(buf)
    assert len(out) == 1 and out[0].id == 2 and len(buf) == 0


def test_decode_drops_invalid_json_but_keeps_following_frame():
    f = V1Framing()
    bad = frame(b"{not json")
    good = frame(b'{"id": 3, "code": 0, "msg": "ok", "result": {}}')
    out = f.decode(bytearray(bad + good))
    assert [r.id for r in out] == [3]


def test_encode_rejects_oversize_request():
    f = V1Framing()
    with pytest.raises(ProtocolError, match="too large"):
        f.encode(Request("x", {"blob": "a" * 2000}, 1))


def test_handshake_and_ids():
    f = V1Framing()
    assert [r.method for r in f.handshake()] == ["get_info"]
    assert ("28e9", "018a") in f.USB_IDS and f.DEFAULT_BAUD == 115200


def _find_crc_collision_id():
    from openace.protocol.v1 import calc_crc, CRC_COLLISION
    for i in range(200000):
        body = {"id": i, "method": "get_status", "params": {}}
        payload = json.dumps(body).encode("utf-8")
        if calc_crc(payload) == CRC_COLLISION:
            return i
    for i in range(200000):
        body = {"id": 1, "method": "get_status", "params": {"pad": str(i)}}
        payload = json.dumps(body).encode("utf-8")
        if calc_crc(payload) == CRC_COLLISION:
            return ("params", i)
    raise AssertionError("no CRC collision found in search range")


def test_encode_raises_on_crc_collision_instead_of_mutating_id():
    from openace.protocol.v1 import CrcCollision
    f = V1Framing()
    found = _find_crc_collision_id()
    if isinstance(found, tuple):
        req = Request("get_status", {"pad": str(found[1])}, 1)
    else:
        req = Request("get_status", {}, found)
    with pytest.raises(CrcCollision):
        f.encode(req)
    assert req.id == (1 if isinstance(found, tuple) else found)   # encode never mutates the Request's id


def test_decode_drops_non_dict_frame_but_keeps_following_frame():
    f = V1Framing()
    not_dict = frame(b"[]")
    good = frame(b'{"id": 4, "code": 0, "msg": "ok", "result": {}}')
    out = f.decode(bytearray(not_dict + good))
    assert [r.id for r in out] == [4]


def test_decode_drops_frame_with_non_int_id_but_keeps_following_frame():
    f = V1Framing()
    bad_id = frame(json.dumps({"id": "x", "code": 0, "msg": "ok", "result": {}}).encode("utf-8"))
    good = frame(b'{"id": 5, "code": 0, "msg": "ok", "result": {}}')
    out = f.decode(bytearray(bad_id + good))
    assert [r.id for r in out] == [5]


def test_the_v1_crc_is_crc16_mcrf4xx_and_matches_the_v2_implementation():
    """Correction to the source memo: V1's CRC is not an unnamed custom algorithm.

    `calc_crc` is a nibble-table form of CRC-16/MCRF4XX -- check value 0x6F91 for "123456789" -- which is
    the same algorithm `openace/protocol/v2.py:crc16_kermit` implements as a bit loop under a misleading
    upstream name. Both generations use one CRC; only the framing around it differs.
    """
    from openace.protocol.v1 import calc_crc
    from openace.protocol.v2 import crc16_kermit
    assert calc_crc(b"123456789") == 0x6F91
    assert crc16_kermit(b"123456789") == 0x6F91
    for i in range(256):
        sample = bytes([i, (i * 7) % 251, i % 13])
        assert calc_crc(sample) == crc16_kermit(sample)
