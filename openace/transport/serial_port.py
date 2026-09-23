"""The only module in openACE that imports `serial` (enforced by scripts/check_imports.py).

pyserial **3.4** is what the ZR-Ultra's klippy-env ships (docs/research/target-environments.md), so only
3.4 API is used: the `Serial(...)` constructor keywords below, `read`, `write`, `close`, `in_waiting`,
`reset_input_buffer`. Nothing from 3.5+ (no `cancel_read`, no `Serial.threaded`).

Per-generation keyword defaults are carried over from multiACE's `SERIAL_KWARGS`
(`ace_protocol_v1.py:32-37`, `ace_protocol_v2.py:136`), GPL-3.0, with one openACE change: V1's upstream
`timeout=0` (non-blocking) becomes a short blocking timeout, because openACE reads V1 on its own reader
thread rather than from a Klipper reactor fd callback, and a zero timeout there would spin a core.
"""
import serial

READ_TIMEOUT_S = 0.1
WRITE_TIMEOUT_S = 2.0


class PortError(Exception):
    pass


def default_kwargs(generation: str) -> dict:
    if generation == "ace":
        return {"baudrate": 115200, "timeout": READ_TIMEOUT_S, "write_timeout": WRITE_TIMEOUT_S,
                "rtscts": True, "exclusive": True}
    return {"baudrate": 230400, "timeout": READ_TIMEOUT_S, "write_timeout": WRITE_TIMEOUT_S,
            "exclusive": True}


class SerialPort:
    """A `Port`: read(n) -> bytes, write(bytes) -> None, close() -> None. Raises PortError only."""

    def __init__(self, path, **kwargs):
        self.path = path
        try:
            self._serial = serial.Serial(port=path, **kwargs)
        except (serial.SerialException, OSError, ValueError) as exc:
            raise PortError("cannot open %s: %s" % (path, exc))

    def read(self, size):
        try:
            return self._serial.read(size)
        except (serial.SerialException, OSError) as exc:
            raise PortError("read failed on %s: %s" % (self.path, exc))

    def write(self, data):
        try:
            self._serial.write(data)
        except (serial.SerialException, OSError) as exc:
            raise PortError("write failed on %s: %s" % (self.path, exc))

    def close(self):
        try:
            self._serial.close()
        except (serial.SerialException, OSError):
            pass


def open_port(path, generation, overrides=None):
    kwargs = default_kwargs(generation)
    kwargs.update(overrides or {})
    return SerialPort(path, **kwargs)
