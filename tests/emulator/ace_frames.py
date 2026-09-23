"""The device half of both wire protocols: decode REQUEST frames, encode RESPONSE frames.

`openace/protocol/` is written from the host's point of view -- `encode` makes requests, `decode` keeps
only frames flagged as responses -- so an emulator needs the mirror image. It is deliberately written
against the same constants and CRC functions the production codec uses: if a fixture and the codec ever
disagree about framing, that is a real disagreement, not two independent transcriptions.
"""
import json
import struct

from openace.protocol import v1 as p1
from openace.protocol import v2 as p2


def decode_v2_requests(buffer):
    """[(seq, cmd, payload)] consumed from `buffer` (a bytearray, mutated like the host codec does)."""
    out = []
    while len(buffer) >= p2.MIN_FRAME_LEN:
        start = buffer.find(p2.PREAMBLE)
        if start < 0:
            del buffer[:]
            break
        if start:
            del buffer[:start]
        if len(buffer) < p2.HEADER_LEN:
            break
        payload_len = buffer[6]
        total = p2.HEADER_LEN + payload_len + p2.TRAILER_LEN
        if len(buffer) < total:
            break
        inner = bytes(buffer[2:p2.HEADER_LEN + payload_len])
        crc_in = buffer[p2.HEADER_LEN + payload_len] | (buffer[p2.HEADER_LEN + payload_len + 1] << 8)
        end = buffer[total - 1]
        flags, seq, cmd = buffer[2], buffer[3] | (buffer[4] << 8), buffer[5]
        payload = bytes(buffer[p2.HEADER_LEN:p2.HEADER_LEN + payload_len])
        del buffer[:total]
        if end != p2.END_MARKER or crc_in != p2.crc16_kermit(inner) or (flags & p2.FLAG_RESPONSE):
            continue
        out.append((seq, cmd, payload))
    return out


def encode_v2_response(seq, cmd, payload=b""):
    inner = bytearray([p2.FLAG_RESPONSE, seq & 0xFF, (seq >> 8) & 0xFF, cmd & 0xFF, len(payload) & 0xFF])
    inner.extend(payload)
    crc = p2.crc16_kermit(bytes(inner))
    return p2.PREAMBLE + bytes(inner) + bytes([crc & 0xFF, (crc >> 8) & 0xFF, p2.END_MARKER])


def decode_v1_requests(buffer):
    """[dict] of decoded request payloads ({'id','method','params'})."""
    out = []
    while len(buffer) >= p1.MIN_FRAME_LEN:
        start = buffer.find(p1.FRAME_START)
        if start < 0:
            del buffer[:]
            break
        if start:
            del buffer[:start]
        if len(buffer) < p1.HEADER_LEN:
            break
        payload_len = struct.unpack("<H", bytes(buffer[2:4]))[0]
        total = p1.HEADER_LEN + payload_len + p1.TRAILER_LEN
        if len(buffer) < total:
            break
        payload = bytes(buffer[p1.HEADER_LEN:p1.HEADER_LEN + payload_len])
        crc_in = struct.unpack("<H", bytes(buffer[p1.HEADER_LEN + payload_len:
                                                 p1.HEADER_LEN + payload_len + 2]))[0]
        end = buffer[total - 1]
        del buffer[:total]
        if end != p1.FRAME_END or crc_in != p1.calc_crc(payload):
            continue
        try:
            obj = json.loads(payload.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            continue
        if isinstance(obj, dict):
            out.append(obj)
    return out


def encode_v1_response(request_id, result=None, code=0, msg="success"):
    body = {"id": request_id, "code": code, "msg": msg, "result": result or {}}
    payload = json.dumps(body).encode("utf-8")
    return (p1.FRAME_START + struct.pack("<H", len(payload)) + payload
            + struct.pack("<H", p1.calc_crc(payload)) + bytes([p1.FRAME_END]))


class EchoDevice:
    """The smallest device that answers: one success response per request, no state at all.

    This is the transport-level fixture. It establishes request/response, correlation and fault handling
    over a real pty, and nothing else -- it must never be mistaken for evidence about ACE behaviour
    (roadmap phase 3: "Upstream static responses, added simulated behaviours, and independently captured
    hardware evidence remain distinguishable").
    """

    def __init__(self, generation):
        self.generation = generation
        self.buffer = bytearray()
        self.seen = []                    # [(seq, cmd)] for V2, [dict] for V1

    def on_bytes(self, data):
        self.buffer.extend(data)
        if self.generation == "ace2":
            frames = []
            for seq, cmd, _payload in decode_v2_requests(self.buffer):
                self.seen.append((seq, cmd))
                frames.append(encode_v2_response(seq, cmd, b""))
            return frames
        frames = []
        for obj in decode_v1_requests(self.buffer):
            self.seen.append(obj)
            frames.append(encode_v1_response(int(obj.get("id", 0)), {"echo": obj.get("method", "")}))
        return frames
