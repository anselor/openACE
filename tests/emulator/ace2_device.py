"""A STATEFUL ACE 2 device for pty tests. Every behaviour here is SIMULATED, not observed.

There is no upstream ACE 2 emulator: ACEResearch's is V1-only and speaks a different framing, so nothing
in this file is inherited fidelity (`docs/research/phase3-source-selection.md` sections 6 and 8.1).

**This file shares openACE's codec, and that bounds what it can prove.** The encoder below builds
payloads with `openace/protocol/v2.py`'s own helpers, and the tests decode them with the same module, so
an error in openACE's encoding would be invisible here: the two halves would agree with each other and
disagree with the device. These tests validate the DRIVER and the TRANSPORT -- correlation, deadlines,
bounded motion, the refusal to treat an ack as completion -- and never the protocol itself. Independent
protocol validation comes from the phase-1 byte fixtures and from hardware captures, and nothing else.

Simulated, and therefore NOT evidence about hardware (roadmap phase 3: "Upstream static responses, added
simulated behaviours, and independently captured hardware evidence remain distinguishable"):

  S1. A bounded feed/rollback occupies the slot for `length / speed` seconds and then reports `ready`.
      Whether a real ACE 2 reports `ready` promptly at the end of a bounded move, and whether it does so
      before or after the filament has physically stopped, is a HARDWARE question (see the plan's
      "verify on hardware" step for task 5).
  S2. A stop command makes the slot report `ready` at the next status read.
  S3. `feed_assist_count` and `cont_assist_time` increment while assist is on. Real semantics unknown.
  S4. Errors are raised only when a test asks for them; the mapping from a physical jam to a particular
      `*_error` code is unverified.
  S5. Temperature/humidity are constants by default. A test may make them settable (DRY-02): status
      fields 3/4 and each GET_TEMP field can be encoded as a varint, fixed32 or fixed64 (or a fixed32
      carrying an integer) and given a value sequence, one value per read, the last one held. The
      wire types a real ACE 2 uses are exactly what hardware run H1 is for.

Anything a test asserts about openACE's own behaviour (correlation, deadlines, bounded motion, refusal
to treat an ack as completion) is real; anything it asserts about the DEVICE is this file's fiction.
"""
import struct
import threading
import time

from openace.protocol import v2 as p2
from .ace_frames import decode_v2_requests, encode_v2_response

SLOT_CODE = dict((name, code) for code, name in p2.SLOT_STATES.items())
FILAMENT_CODE = dict((name, code) for code, name in p2.FILAMENT_STATES.items())


def pb_bytes(field, data):
    return p2.pb_varint((field << 3) | 2) + p2.pb_varint(len(data)) + data


def pb_string(field, text):
    return pb_bytes(field, text.encode("utf-8"))


class Slot:
    def __init__(self):
        self.present = False
        self.sku = ""
        self.material = ""
        self.rgb = (0, 0, 0)
        self.state = "ready"
        self.busy_until = 0.0
        self.assist = False
        self.stall = False               # a move that never finishes: exercises the host deadline
        self.pending_start = None     # simulated ACK-before-dequeue/setup race
        self.telemetry = (0, 0, 0)
        self.telemetry_override = None  # independent synthetic motor/filament readings
        self.next_error = None           # the *_error the next move ends in
        self.assist_counter_samples = [] # one burst-local tuple consumed by each GET_FEED_INFO


class Ace2Device:
    """`on_bytes(data) -> [frames]`, plus a small test-control surface."""

    # The production profile qualifies unloaded-probe counters only on the firmware proven by the
    # hardware experiment. Tests that exercise degradation override this with a newer-style value.
    FIRMWARE = "V1.1.31"
    BOOT = "1.0.1-sim"

    def __init__(self, uid=(0x11111111, 0x22222222, 0x33333333), slots=4, speed_scale=20.0):
        self.uid = uid
        self.slots = [Slot() for _ in range(slots)]
        self.speed_scale = speed_scale   # simulated mm/s per requested speed unit: keeps tests quick
        self.buffer = bytearray()
        self.requests = []               # [(seq, cmd)] for assertions
        self.moves = []                  # [(index, length, mode, speed)] as DECODED from the wire
        self.lock = threading.RLock()
        self.assist_count = 0
        self.dequeue_delay_s = 0.0
        self.setup_delay_s = 0.0
        self.stop_times = []
        self.offline = False             # answer nothing at all, as a wedged unit would
        self.silent_stops = 0            # this many STOPs get no acknowledgement (live ACE2 on an idle slot)
        self.silent_moves = 0            # this many moves are carried out but never acknowledged
        # S5: {(message, field): [wire, values, next index]}; message is "status" or "temp".
        self.sensors = {("status", 3): ["varint", [28], 0], ("status", 4): ["varint", [41], 0]}
        for field, value in ((1, 28), (2, 28), (3, 30), (4, 30), (5, 26), (6, 41)):
            self.sensors[("temp", field)] = ["varint", [value], 0]
        self.temp_silent = 0             # this many GET_TEMP requests get no reply (the host times out)

    # ---------------------------------------------------------------- test controls
    def insert(self, index, material="PLA", sku="SKU-1", rgb=(255, 102, 0)):
        with self.lock:
            slot = self.slots[index]
            slot.present, slot.material, slot.sku, slot.rgb = True, material, sku, rgb

    def set_filament_state(self, index, state):
        """Override the simulated wire enumeration (None omits the field)."""
        with self.lock:
            self.slots[index].filament_state = state

    def remove(self, index):
        with self.lock:
            self.slots[index] = Slot()

    def fail_next_move(self, index, error="feed_error"):
        with self.lock:
            self.slots[index].next_error = error

    def stall_next_move(self, index, stall=True):
        with self.lock:
            self.slots[index].stall = stall

    def queue_assist_counter_samples(self, index, samples):
        """Test control: successive reads see independent burst-local counter tuples."""
        with self.lock:
            self.slots[index].assist_counter_samples = list(samples)

    def set_sensor(self, message, field, wire="varint", values=(0,)):
        """S5: encode `message`'s `field` ("status" 3/4 or "temp" 1..n) as `wire` (varint, fixed32,
        fixed64, fixed32_int) with `values`, one per read, the last one held. None omits the field."""
        with self.lock:
            self.sensors[(message, int(field))] = [wire, list(values), 0]

    def _sensor(self, message, field):
        entry = self.sensors.get((message, field))
        if entry is None:
            return b""
        wire, values, index = entry
        value = values[min(index, len(values) - 1)]
        entry[2] = index + 1
        if value is None:
            return b""
        if wire == "varint":
            return p2.pb_uint32(field, int(value))
        if wire == "fixed32":
            return p2.pb_varint((field << 3) | 5) + struct.pack("<f", float(value))
        if wire == "fixed32_int":
            return p2.pb_varint((field << 3) | 5) + struct.pack("<I", int(value))
        if wire == "fixed64":
            return p2.pb_varint((field << 3) | 1) + struct.pack("<d", float(value))
        raise ValueError("unknown wire %r" % wire)

    def is_moving(self, index):
        with self.lock:
            return self._state(self.slots[index]) in ("feeding", "rollback")

    # ---------------------------------------------------------------- wire
    def on_bytes(self, data):
        self.buffer.extend(data)
        out = []
        for seq, cmd, payload in decode_v2_requests(self.buffer):
            self.requests.append((seq, cmd))
            if self.offline:
                continue
            reply = self._handle(cmd, payload)
            if cmd == p2.Cmd.STOP_FEED_OR_ROLLBACK and self.silent_stops > 0:
                # The live V1.1.31 behaviour on an already-idle slot (2026-09-26..28): the stop is
                # carried out -- or needs nothing -- but no acknowledgement ever comes back.
                self.silent_stops -= 1
                continue
            if cmd == p2.Cmd.GET_TEMP and self.temp_silent > 0:
                self.temp_silent -= 1
                continue
            if cmd == p2.Cmd.FEED_OR_ROLLBACK and self.silent_moves > 0:
                # The command was written and runs, but its acknowledgement is lost: the host can only
                # say the move POSSIBLY executed.
                self.silent_moves -= 1
                continue
            out.append(encode_v2_response(seq, cmd, reply))
        return out

    def _handle(self, cmd, payload):
        fields = p2.pb_decode(payload) if payload else {}
        with self.lock:
            if cmd == p2.Cmd.DISCOVER_DEVICE:
                return (p2.pb_uint32(1, self.uid[0]) + p2.pb_uint32(2, self.uid[1])
                        + p2.pb_uint32(3, self.uid[2]))
            if cmd == p2.Cmd.GET_INFO:
                return pb_string(1, self.FIRMWARE) + pb_string(2, self.BOOT)
            if cmd == p2.Cmd.GET_FEED_INFO:
                for slot in self.slots:
                    if slot.assist and slot.assist_counter_samples:
                        slot.telemetry = tuple(slot.assist_counter_samples.pop(0))
                return b"".join(pb_bytes(1, b"".join(p2.pb_uint32(i + 1, value & ((1 << 64) - 1))
                                  for i, value in enumerate(slot.telemetry_override or slot.telemetry)))
                                 for slot in self.slots)
            if cmd == p2.Cmd.GET_STATUS:
                return self._status_payload()
            if cmd == p2.Cmd.GET_FILAMENT_INFO:
                return self._filament_payload(int(p2._fval(fields, 1, 0)))
            if cmd == p2.Cmd.FEED_OR_ROLLBACK:
                return self._start_move(fields)
            if cmd == p2.Cmd.STOP_FEED_OR_ROLLBACK:
                return self._stop(int(p2._fval(fields, 1, 0)))
            if cmd == p2.Cmd.GET_TEMP:
                return b"".join(self._sensor("temp", field)
                                for field in sorted(f for m, f in self.sensors if m == "temp"))
            return b""                      # ack with no payload: every other supported command

    def _start_move(self, fields):
        index = int(p2._fval(fields, 1, 0))
        speed = int(p2._fval(fields, 2, 0)) or 1
        length = int(p2._fval(fields, 3, 0))
        mode = int(p2._fval(fields, 4, 0))
        self.moves.append((index, length, mode, speed))
        slot = self.slots[index]
        if not slot.present:
            return p2.pb_uint32(1, 4)       # non-zero code field -> Response.ok is False
        if self.dequeue_delay_s or self.setup_delay_s:
            slot.pending_start = (time.monotonic() + self.dequeue_delay_s + self.setup_delay_s,
                                  mode, length, speed)
            slot.state = "ready"  # deliberately expose a premature idle sample
            return b""
        self._activate(slot, mode, length, speed)
        return b""

    def _activate(self, slot, mode, length, speed):
        reverse = mode in (p2.FEED_MODE_ROLLBACK, p2.FEED_MODE_ROLLBACK_ASSIST)
        decoder_sign = -1 if reverse else 1
        # Synthetic per-move reset; not a model of buffer mechanics or interrupted travel.
        # ACE 2 V1.1.31 reports motor steps/length as magnitudes on rollback;
        # only the physical filament decoder is signed.
        slot.telemetry = (int(length * 12.34855) + 6, length, decoder_sign * length)
        if mode in (p2.FEED_MODE_ASSIST, p2.FEED_MODE_ROLLBACK_ASSIST):
            slot.assist = True
            slot.state = "assisting" if mode == p2.FEED_MODE_ASSIST else "rollback_assisting"
            slot.busy_until = 0.0
            self.assist_count += 1
            return b""
        slot.state = "feeding" if mode == p2.FEED_MODE_FEED else "rollback"
        if slot.stall:
            slot.busy_until = float("inf")
        else:
            slot.busy_until = time.monotonic() + float(length) / (speed * self.speed_scale)
        return b""

    def _stop(self, index):
        self.stop_times.append(time.monotonic())
        slot = self.slots[index]
        self._state(slot)  # starts past their simulated setup boundary are now stoppable
        slot.busy_until = 0.0
        slot.assist = False
        slot.stall = False
        slot.next_error = None
        # V1.1.31 (ace2-pro-firmware-research docs/09 section 5): a stop does NOT clear an error
        # state -- it stops the motor at most and leaves the status as it is. Only a new move does.
        if not slot.state.endswith("_error"):
            slot.state = "ready"
        return b""

    def latch_error(self, index, error="assist_error"):
        """Put a slot into a latched error state, as the real unit does after a buffer double-assert."""
        slot = self.slots[index]
        slot.busy_until, slot.assist = 0.0, False
        slot.state = error

    def _state(self, slot):
        """Resolve a move that has run out its simulated time (S1)."""
        if slot.pending_start is not None and time.monotonic() >= slot.pending_start[0]:
            _, mode, length, speed = slot.pending_start
            slot.pending_start = None
            self._activate(slot, mode, length, speed)
        if slot.state in ("feeding", "rollback") and time.monotonic() >= slot.busy_until:
            if slot.next_error:
                slot.state, slot.next_error = slot.next_error, None
            else:
                slot.state = "ready"
        return slot.state

    def _status_payload(self):
        payload = b""
        for slot in self.slots:
            state = self._state(slot)
            filament = getattr(slot, "filament_state", 2 if slot.present else 0)
            payload += pb_bytes(9, p2.pb_uint32(1, SLOT_CODE[state])
                                + (p2.pb_uint32(2, filament) if filament is not None else b""))
        payload += pb_bytes(2, p2.pb_uint32(1, 0) + p2.pb_uint32(2, 0)
                            + p2.pb_uint32(3, 0) + p2.pb_uint32(4, 0))
        payload += self._sensor("status", 3) + self._sensor("status", 4) + p2.pb_uint32(5, 1)
        payload += p2.pb_uint32(7, self.assist_count) + p2.pb_uint32(8, 0)
        return payload

    def _filament_payload(self, index):
        slot = self.slots[index]
        rgba = (slot.rgb[0] << 24) | (slot.rgb[1] << 16) | (slot.rgb[2] << 8)
        return (p2.pb_uint32(1, index) + pb_string(3, slot.sku) + pb_string(4, slot.material)
                + pb_bytes(5, p2.pb_uint32(1, rgba)))
