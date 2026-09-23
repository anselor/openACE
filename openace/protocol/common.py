"""Protocol-neutral request/response types and the Framing base class."""
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple


class ProtocolError(Exception):
    pass


@dataclass
class Request:
    method: str
    params: Dict[str, Any] = field(default_factory=dict)
    id: int = 0


@dataclass
class Response:
    id: int
    code: int
    msg: str
    result: Dict[str, Any]
    # The device command this frame answers, when the wire carries it. ACE 2 frames do (the command
    # byte); ACE V1's JSON replies do not, so it stays None there. The transport uses it to reject a
    # reply that correlates by id but answers a different command -- see openace/transport/session.py.
    command: Optional[int] = None

    @property
    def ok(self) -> bool:
        return self.code == 0


class Framing:
    """Ids are allocated by the transport, never by a Framing implementation: encode() must not
    mutate Request.id (e.g. to dodge a colliding CRC) -- it raises a ProtocolError subclass instead
    and leaves retry/reallocation to the caller (the phase-3 transport)."""
    USB_IDS = ()        # type: Tuple[Tuple[str, str], ...]
    DEFAULT_BAUD = 0
    NAME = ""

    def encode(self, req: Request) -> bytes:
        raise NotImplementedError

    def decode(self, buffer: bytearray) -> List[Response]:
        raise NotImplementedError

    def handshake(self) -> List[Request]:
        return [Request("get_info")]
