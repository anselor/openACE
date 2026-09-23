"""AnyCubic ACE (original) serial framing.

Ported from multiACE `multiace/klipper/extras/ace_protocol_v1.py` (GPL-3.0),
itself derived from DuckACE (utkabobr) and ACEResearch (printers-for-people).
openACE change: received frames are CRC- and end-marker-checked before parsing.
"""
import json
import struct
from typing import List

from .common import Framing, ProtocolError, Request, Response

FRAME_START = b"\xFF\xAA"
FRAME_END = 0xFE
MAX_PAYLOAD_LEN = 2048
MAX_REQUEST_LEN = 1024
HEADER_LEN = 4
TRAILER_LEN = 3
MIN_FRAME_LEN = HEADER_LEN + TRAILER_LEN
CRC_COLLISION = 0xAAFF


class CrcCollision(ProtocolError):
    """The payload's CRC equals CRC_COLLISION (looks like a frame start marker on the wire).
    encode() never mutates the Request to dodge this -- ids are allocated by the transport; the
    phase-3 transport catches this and retries with a freshly allocated id."""


def calc_crc(buffer: bytes) -> int:
    # This is CRC-16/MCRF4XX (check 0x6F91 for "123456789"), not an unnamed custom algorithm --
    # a nibble-table form of the same CRC that v2.py:crc16_kermit implements as a bit loop under
    # a misleading upstream name. See test_the_v1_crc_is_crc16_mcrf4xx_and_matches_the_v2_implementation.
    crc = 0xFFFF
    for byte in buffer:
        data = byte
        data ^= crc & 0xFF
        data ^= (data & 0x0F) << 4
        crc = ((data << 8) | (crc >> 8)) ^ (data >> 4) ^ (data << 3)
    return crc & 0xFFFF


class V1Framing(Framing):
    NAME = "ace"
    USB_IDS = (("28e9", "018a"),)
    DEFAULT_BAUD = 115200

    def encode(self, req: Request) -> bytes:
        body = {"id": req.id, "method": req.method, "params": req.params}
        payload = json.dumps(body).encode("utf-8")
        if len(payload) > MAX_REQUEST_LEN:
            raise ProtocolError("request payload too large: %d bytes" % len(payload))
        crc = calc_crc(payload)
        if crc == CRC_COLLISION:
            # openACE change: ids are allocated by the transport, so encode() never mutates the
            # Request to dodge a colliding CRC (unlike upstream, which re-rolled it in place). The
            # caller (phase-3 transport) allocates a fresh id and retries.
            raise CrcCollision("payload CRC collides with the frame-start marker for request id %d" % req.id)
        return (FRAME_START + struct.pack("<H", len(payload)) + payload
                + struct.pack("<H", crc) + bytes([FRAME_END]))

    def decode(self, buffer: bytearray) -> List[Response]:
        results = []  # type: List[Response]
        while len(buffer) >= MIN_FRAME_LEN:
            start = buffer.find(FRAME_START)
            if start < 0:
                if buffer.endswith(b"\xFF"):
                    del buffer[:-1]
                else:
                    del buffer[:]
                break
            if start > 0:
                del buffer[:start]
            if len(buffer) < HEADER_LEN:
                break
            payload_len = struct.unpack("<H", bytes(buffer[2:4]))[0]
            if payload_len > MAX_PAYLOAD_LEN:
                del buffer[:2]
                continue
            total_len = HEADER_LEN + payload_len + TRAILER_LEN
            if len(buffer) < total_len:
                break
            payload = bytes(buffer[HEADER_LEN:HEADER_LEN + payload_len])
            crc_in = struct.unpack("<H", bytes(buffer[HEADER_LEN + payload_len:HEADER_LEN + payload_len + 2]))[0]
            end = buffer[total_len - 1]
            del buffer[:total_len]
            if end != FRAME_END or crc_in != calc_crc(payload):
                continue  # openACE: integrity failure drops the frame
            try:
                obj = json.loads(payload.decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                continue
            if not isinstance(obj, dict):
                continue
            try:
                resp_id = int(obj.get("id", 0))
                code = int(obj.get("code", 0))
            except (TypeError, ValueError):
                continue
            results.append(Response(resp_id, code, str(obj.get("msg", "")), obj.get("result", {}) or {}))
        return results
