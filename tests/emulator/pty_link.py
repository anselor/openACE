"""A virtual serial link (`pty.openpty`) plus fault injection, for transport/driver tests.

The transport opens the slave path with real pyserial and runs its real reader/writer threads, so the
tests that use this exercise the actual codec and the actual threading -- not a stand-in.

Teardown is deterministic: `close()` stops the pump thread, joins it, and closes both descriptors, so a
test can never leave a thread parked on a pty after it returns. Every test using a link should use it as
a context manager or close it in a fixture.

A `device` is anything with `on_bytes(data) -> Iterable[bytes]`; it sees exactly the bytes the host
wrote and returns whole frames to send back.
"""
import errno
import os
import pty
import select
import threading
import time


class FaultInjector:
    """Knobs a test sets between requests. Each applies to the NEXT response unless stated."""

    def __init__(self):
        self.garbage_before = b""       # bytes prepended to the next response (line noise, a stray 0xFF)
        self.drop_next = 0              # swallow this many responses entirely -> the deadline fires
        self.corrupt_crc_next = 0       # flip one bit in the CRC field of this many responses
        self.split_next = 0             # send this many responses in two writes, with `split_delay_s`
        self.split_delay_s = 0.05
        self.truncate_next = 0          # send only the first half of this many responses

    def apply(self, frame):
        """Return the list of byte chunks to write for one response frame (possibly empty)."""
        if self.drop_next > 0:
            self.drop_next -= 1
            return []
        if self.corrupt_crc_next > 0:
            self.corrupt_crc_next -= 1
            frame = bytearray(frame)
            frame[-2] ^= 0x01           # the low CRC byte; both framings put the CRC before the end byte
            frame = bytes(frame)
        if self.truncate_next > 0:
            self.truncate_next -= 1
            return [frame[: max(1, len(frame) // 2)]]
        out = [frame]
        if self.garbage_before:
            out = [self.garbage_before] + out
            self.garbage_before = b""
        if self.split_next > 0:
            self.split_next -= 1
            joined = b"".join(out)
            half = max(1, len(joined) // 2)
            return [joined[:half], None, joined[half:]]     # None means "pause split_delay_s here"
        return out


class PtyLink:
    def __init__(self, device):
        self.device = device
        self.faults = FaultInjector()
        self._master, self._slave = pty.openpty()
        self.path = os.ttyname(self._slave)
        self.written = bytearray()                 # every byte the host sent, for assertions
        self._stop = threading.Event()
        self._closed = False
        self._thread = threading.Thread(target=self._pump, name="pty-%s" % os.path.basename(self.path))
        self._thread.daemon = True
        self._thread.start()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def disconnect(self):
        """Yank the cable: the host's next read fails. The slave path stops working immediately."""
        self._stop.set()
        self._thread.join(2.0)
        if self._master >= 0:
            os.close(self._master)
            self._master = -1

    def close(self):
        if self._closed:
            return
        self._closed = True
        self._stop.set()
        if self._thread.is_alive():
            self._thread.join(2.0)
        for attr in ("_master", "_slave"):
            fd = getattr(self, attr)
            if fd >= 0:
                try:
                    os.close(fd)
                except OSError:
                    pass
                setattr(self, attr, -1)

    def _pump(self):
        while not self._stop.is_set():
            try:
                readable, _, _ = select.select([self._master], [], [], 0.02)
            except (OSError, ValueError):
                return
            if not readable:
                continue
            try:
                data = os.read(self._master, 4096)
            except OSError as exc:
                if exc.errno in (errno.EIO, errno.EBADF):
                    return
                continue
            if not data:
                continue
            self.written.extend(data)
            for frame in self.device.on_bytes(data) or []:
                for chunk in self.faults.apply(frame):
                    if chunk is None:
                        time.sleep(self.faults.split_delay_s)
                        continue
                    try:
                        os.write(self._master, chunk)
                    except OSError:
                        return
