"""Serial session: owned threads, bounded admission, exactly-once completion, session isolation.

Threading contract (spec `design.md:80`, roadmap phase 3 "an upstream worker thread must not mutate
coordinator state directly"). multiACE's reader/writer threads and `send_request_to` correlation
(`multiace@c4365cb:multiace/klipper/extras/ace.py`) are REFERENCE architecture only: their unbounded
queues, shared callback/protocol state and worker-side failure-flag mutation are deliberately not
reproduced. What is implemented here instead:

  * **Session isolation (R5).** A connect builds one `_Worker` holding immutable per-session resources --
    the port, the queue, the stop event, the session id -- and the threads close over that object, never
    over session state that can change underneath them. Every delivery re-checks the session AT DELIVERY
    TIME: a success belonging to a session that is no longer live is dropped before any driver state is
    touched. A reconnect is refused while a previous worker is still alive past its join deadline, so two
    workers can never hold the same unit.
  * **Exactly-once completion (R6).** One `_complete(request_id, ...)` path pops the pending entry under
    the lock and returns whether THIS caller won it; every outcome (response, timeout, encode failure,
    cancellation, session close) goes through it, so a request completes once and once only. Accepting a
    response also re-checks its deadline: a reply that arrives after the deadline completes the request
    as a timeout and the response is dropped, because a late answer is not evidence of a timely one.
  * **Deadlines are swept from a transport-owned reactor timer (R6, R19).** The transport arms its own
    housekeeping timer the moment a port opens, through the `schedule` callback the runtime injects, and
    disarms it on close. It does not depend on a driver remembering to poll: identification happens
    before any polling exists, and a bring-up whose reply never comes has to time out just the same. The
    reader sweeps opportunistically too, but nothing depends on a worker running for a deadline to fire.
  * **Bounded admission and atomic cancellation (R7, R18).** Outstanding work -- queued plus pending --
    is capped at `max_outstanding`, with one slot RESERVED for stop/abort so a saturated queue can never
    block a stop, and a stop goes to the HEAD of the queue rather than behind whatever is waiting.
    `send()` never blocks. The queue holds live requests only: `cancel_operation()` removes them, it does
    not tombstone them, so nothing accumulates. Cancellation and the commitment to write take the SAME
    lock, so a request is either cancelled before it is committed -- and then never encoded, never
    written -- or committed and then seen through; there is no window where a cancelled request reaches
    the wire.
  * **Id policy (R8-amended, R16-amended).** Request ids are NEVER reused -- not after a timeout, not
    after a success, and **not after a reconnect or a renewal**. The counter belongs to the transport
    for the life of the runtime, not to a session, because a successful identification on a reopened
    port does not prove that a reply written by the device before the reopen cannot still arrive. An id
    that is never issued twice cannot be matched twice, whatever the wire does.

    The 16-bit space is therefore finite for the whole runtime, and the transport **fails closed** as it
    nears the end: non-stop requests are refused with a named error and `id_space_exhausted` is
    reported, while a reserved block of ids is kept back so a stop -- an abort -- can still be sent. A
    restart re-opens the port with a fresh runtime, and that is all a restart is claimed to do: it is
    not a proven barrier against a reply already on the wire.

    Renewal (a controlled close/reopen) is still available for a unit whose runtime says it is idle, and
    is authorised by the runtime rather than by this module, because an empty request table is NOT
    idleness: an acknowledged feed may be moving with nothing outstanding.

**The correlation contract**, in full, because every clause of it is a way a reply can complete the
wrong operation:

  1. *Range and wraparound.* Ids run 1..MAX_ID (0xFFFE) and wrap. V2 masks the id to 16 bits on the wire
     (`v2.py:143`), and 0xFFFE < 0x10000, so the masking is lossless and no two live ids can alias.
  2. *No reuse, ever.* An id is issued once for the life of the runtime -- across reconnects and
     renewals -- so a long-running request can never have its id reissued underneath it, and a reply
     delayed across a reconnect finds an id that is retired and is dropped.
  3. *Late replies.* A reply whose id is no longer outstanding completes nothing; a reply that arrives
     after its own deadline completes its request as a timeout, not as a success.
  4. *Session invalidation.* Every request and every result carries the session id minted at connect. A
     successful reply decoded after a reconnect is discarded rather than completing anything.
  5. *Response-command matching.* When the wire carries the command a frame answers (ACE 2 does; ACE V1's
     JSON does not), a reply whose command is not the one the request encoded to does NOT complete it.
     The request stays outstanding and times out, because a device that answered the wrong question has
     told us nothing about the one we asked.

Nothing here knows what a filament is: this module moves `Request`/`Response` objects and reports
connection state. Generation behaviour lives in `openace/drivers/`.
"""
import collections
import logging
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

from ..protocol.common import ProtocolError, Request, Response
from ..protocol.v1 import CrcCollision

DEFAULT_MAX_OUTSTANDING = 8
DEFAULT_READ_SIZE = 256
DEFAULT_TICK_S = 0.05
MAX_ID = 0xFFFE
MAX_ENCODE_RETRIES = 4
JOIN_DEADLINE_S = 2.0
# The last ids are reserved for stops, so an abort is still possible after the transport has failed
# closed (R16-amended). Big enough to cover the encode-collision retries and several aborts.
STOP_RESERVE = 64

# result.error values (empty means success)
ERR_TIMEOUT = "timeout"
ERR_QUEUE_FULL = "queue_full"
ERR_DISCONNECTED = "disconnected"
ERR_SESSION_CLOSED = "session_closed"
ERR_NOT_CONNECTED = "not_connected"
ERR_ENCODE = "encode_failed"
ERR_CANCELLED = "cancelled"
ERR_NO_ID = "id_space_exhausted"
EXHAUSTED_MESSAGE = ("openACE has used every request id this runtime can issue without reusing one, so "
                     "no further commands can be correlated safely. Restart Klipper: that re-opens the "
                     "port with a fresh runtime. (It does not prove an old reply cannot still arrive; "
                     "it means openACE stops issuing ids that could be confused with one.)")
ERR_OPEN_FAILED = "open_failed"


@dataclass(frozen=True)
class Result:
    """Delivered on the reactor thread, never on a transport thread."""
    unit: str
    session: int
    request_id: int
    method: str
    op_id: Optional[str]
    response: Optional[Response] = None
    error: str = ""
    # A stable identifier for THIS submission, unlike `request_id`, which V1 collision retry may
    # replace before the frame goes out (R48). Delivery is tracked by handle.
    handle: int = 0

    @property
    def ok(self) -> bool:
        return not self.error and self.response is not None and self.response.ok


@dataclass
class _Pending:
    request: Request
    method: str
    op_id: Optional[str]
    deadline: float
    timeout_s: float
    on_result: Optional[Callable[[Result], None]]
    session: int
    expect_command: Optional[int] = None
    # The operation this request belongs to, recorded at submission (R46). Cancellation matches on
    # this token by EQUALITY; it never pattern-matches the sub-op id, because "op-1" is a prefix of
    # "op-10" and a cancel that guesses is a cancel that takes the wrong thing away.
    parent_op: Optional[str] = None
    handle: int = 0
    committed: bool = False        # the writer has taken it; cancellation can no longer take it back
    written: bool = False          # the bytes went to the port: DELIVERY, never acceptance (R39)
    priority: bool = False


@dataclass
class ConnectionEvent:
    unit: str
    session: int
    connected: bool
    reason: str = ""


@dataclass
class _Worker:
    """Immutable per-session resources. Threads close over this and never read mutable session state.

    The outgoing queue is a plain deque guarded by the session's lock rather than a `queue.Queue`,
    because cancellation has to REMOVE entries (R18) and a `Queue` offers no way to take something back
    out. `wake` replaces the blocking `get`: the writer waits on it and re-reads the deque under the
    lock, so a cancelled request is gone before the writer can see it.
    """
    session: int
    port: Any = None
    queue: Any = field(default_factory=collections.deque)
    wake: Any = field(default=None)
    stop: Any = field(default=None)
    threads: List[Any] = field(default_factory=list)
    join_deadline: float = 0.0

    def alive(self):
        return any(t.is_alive() for t in self.threads)


class IdAllocator:
    """Request ids for ONE UNIT, for the life of the runtime (R35a).

    It is handed to every `SerialSession` rather than constructed by one, because the property that
    matters -- an id is issued once and never again -- has to hold across reconnects and renewals, and a
    per-session counter cannot provide it. A software restart builds a new allocator, and that is
    honestly outside the proven boundary: it does not demonstrate that a reply written before the
    restart cannot arrive, only that openACE stops issuing ids that could be confused with one.
    """

    def __init__(self, unit_id: str, max_id: int = MAX_ID, stop_reserve: int = STOP_RESERVE) -> None:
        self.unit_id = unit_id
        self.max_id = max_id
        self.stop_reserve = stop_reserve
        self._next = 0
        self._lock = threading.Lock()

    def allocate(self, priority: bool = False) -> Optional[int]:
        with self._lock:
            if self._next >= self.max_id:
                return None
            if self._next >= self.max_id - self.stop_reserve and not priority:
                return None
            self._next += 1
            return self._next

    @property
    def exhausted(self) -> bool:
        with self._lock:
            return self._next >= self.max_id - self.stop_reserve

    def remaining(self) -> int:
        with self._lock:
            return max(0, self.max_id - self.stop_reserve - self._next)

    def issued(self) -> int:
        with self._lock:
            return self._next


class SerialSession:
    def __init__(self, unit_id: str, framing, open_port: Callable[[], Any],
                 marshal: Callable[[Callable[[], None]], None],
                 on_connection: Optional[Callable[[ConnectionEvent], None]] = None,
                 on_unsolicited: Optional[Callable[[int, Response], None]] = None,
                 now: Callable[[], float] = time.monotonic,
                 schedule: Optional[Callable[[float, Callable[[], None]], Any]] = None,
                 max_outstanding: int = DEFAULT_MAX_OUTSTANDING, read_size: int = DEFAULT_READ_SIZE,
                 tick_s: float = DEFAULT_TICK_S, ids: Optional["IdAllocator"] = None) -> None:
        self.unit_id = unit_id
        self.framing = framing
        self._open_port = open_port
        self._marshal = marshal
        self._on_connection = on_connection
        self._on_unsolicited = on_unsolicited
        self._now = now
        # Injected by the runtime as a reactor one-shot timer. Without one the transport still works --
        # the reader sweeps and the runtime may call `tick()` -- but with one, deadlines do not depend
        # on anything outside this module (R19).
        self._schedule = schedule
        # Owned by the UnitRuntime and shared across every session for this unit (R35a).
        self.ids = ids if ids is not None else IdAllocator(unit_id)
        self._housekeeping_at = None     # the deadline the timer is currently armed for
        self._read_size = read_size
        self._tick_s = tick_s
        self._max_outstanding = max_outstanding
        self._lock = threading.RLock()
        self._pending = {}           # type: Dict[int, _Pending]
        # Ids whose bytes reached the port. DELIVERY only: it says the frame was handed to the OS, not
        # that the unit accepted it and certainly not that anything stopped moving (R39).
        self._written = set()
        self._written_at = {}       # stable handle -> monotonic write completion
        self._not_written = set()  # atomically cancelled before writer commitment
        self._failed = set()          # handles whose write raised: a terminal delivery state (R48)
        self._handles = 0
        self._worker = None          # type: Optional[_Worker]
        self._retiring = []          # type: List[_Worker]
        # Starter threads `connect()` has begun. A starter is invisible to `_retiring` until it
        # publishes its worker, and between those two instants it is an opener that is about to touch
        # the port -- so "has everything on this session terminated?" has to ask about it too.
        self._openers = []           # type: List[threading.Thread]
        self._session = 0
        self._connected = False
        self._shutdown = False

    # ------------------------------------------------------------------ reactor-thread API
    @property
    def session(self) -> int:
        with self._lock:
            return self._session

    @property
    def connected(self) -> bool:
        with self._lock:
            return self._connected

    def outstanding(self) -> int:
        with self._lock:
            return len(self._pending)

    def renew(self, on_ready: Optional[Callable[[bool, str], None]] = None) -> bool:
        """A controlled close/reopen, authorised by the CALLER (R16).

        This module cannot tell whether a unit is idle: an empty request table only means nothing is
        outstanding, and an acknowledged feed may still be moving. The runtime decides, and the driver
        re-identifies afterwards -- nothing received before the first post-reopen reply to the new
        identification request may be delivered, which the retired-id set enforces on its own, because
        an old reply's id can never match a new request's.
        """
        logging.info("openace: %s: renewing the connection (%d request ids remain)",
                     self.unit_id, self.ids_remaining())
        return self.connect(on_ready)

    def connect(self, on_ready: Optional[Callable[[bool, str], None]] = None) -> bool:
        """Start a session. Returns True when the attempt was started, not when it succeeded.

        Everything that can block happens on a starter thread (R7): joining the previous session's
        threads, and opening the port. The reactor is told the outcome through `on_ready(ok, reason)`,
        marshalled like every other result. Two workers must never hold one unit, so if the previous
        session's threads are still running when their join deadline passes, the attempt FAILS with a
        named reason instead of overlapping (R5).
        """
        with self._lock:
            if self._shutdown:
                # `shutdown()` is final for this session object: a connect racing it must not reopen the
                # port afterwards (R17). The runtime builds a new session when it genuinely restarts.
                shut = True
            else:
                shut = False
        if shut:
            self._report_superseded(self._session, on_ready)
            return False
        self.close("reconnect")
        with self._lock:
            # One monotonic counter, bumped BEFORE the attempt as well as before every close (R17), and
            # one owner: a starter that finds itself superseded exits instead of overwriting a live
            # worker or reopening a port after a shutdown.
            self._session += 1
            attempt = self._session
        starter = threading.Thread(target=self._start_session, args=(attempt, on_ready),
                                   name="openace-%s-start-%d" % (self.unit_id, attempt))
        starter.daemon = True
        with self._lock:
            self._openers = [t for t in self._openers if t.is_alive()]
            self._openers.append(starter)
        starter.start()
        return True

    def _start_session(self, attempt: int, on_ready) -> None:
        deadline = self._now() + JOIN_DEADLINE_S
        while self._now() < deadline:
            with self._lock:
                if self._session != attempt or self._shutdown:
                    self._report_superseded(attempt, on_ready)
                    return
                self._reap_locked()
                if not self._retiring:
                    break
            time.sleep(0.01)
        with self._lock:
            if self._session != attempt or self._shutdown:
                self._report_superseded(attempt, on_ready)
                return
            self._reap_locked()
            if self._retiring:
                reason = ("unit %s: the previous connection's threads are still running; refusing to "
                          "open a second one" % self.unit_id)
                logging.warning("openace: %s", reason)
                if on_ready is not None:
                    self._marshal(lambda: on_ready(False, reason))
                return
            worker = _Worker(session=self._session, wake=threading.Event(),
                             stop=threading.Event())
            # Registering the starter thread under the SAME lock acquisition that publishes the
            # worker closes a window where `close()` could retire a worker whose `threads` list is
            # still empty: `_reap_locked` treats an empty `threads` as not alive and drops it on the
            # spot, silently skipping the join-deadline guard (round-7 Minor 4).
            worker.threads = [threading.current_thread()]
            self._worker = worker
            # Published: from here this thread is tracked as one of the worker's, so it stops counting
            # as an unpublished opener. Leaving it in both would make `pending_termination` report a
            # healthy, running session as "still opening the port" for the session's whole life.
            self._openers = [t for t in self._openers
                             if t is not threading.current_thread() and t.is_alive()]
            self._pending = {}
        self._open_and_read(worker, on_ready)

    def send(self, method: str, params: Optional[dict], timeout_s: float,
             on_result: Optional[Callable[[Result], None]] = None,
             op_id: Optional[str] = None, priority: bool = False,
             parent_op: Optional[str] = None) -> Result:
        """Queue one request. Never blocks, never raises: a refusal comes back as a failed Result.

        `priority` marks a stop or abort. Those may use the one reserved admission slot, so a saturated
        queue can never be the reason a stop was not sent (R7).

        The returned Result reports ACCEPTANCE only. The device's answer, the deadline expiring, or the
        session closing arrives later through `on_result`, marshalled onto the reactor thread. A command
        acknowledgement is not proof that anything moved (`design.md:84`).
        """
        with self._lock:
            if not self._connected or self._worker is None:
                return Result(self.unit_id, self._session, 0, method, op_id, None, ERR_NOT_CONNECTED)
            limit = self._max_outstanding if priority else self._max_outstanding - 1
            if len(self._pending) >= limit:
                return Result(self.unit_id, self._session, 0, method, op_id, None, ERR_QUEUE_FULL)
            request_id = self.ids.allocate(priority)
            if request_id is None:
                return Result(self.unit_id, self._session, 0, method, op_id, None, ERR_NO_ID)
            session, worker = self._session, self._worker
            request = Request(method, dict(params or {}), request_id)
            self._handles += 1
            pending = _Pending(request, method, op_id, self._now() + timeout_s, timeout_s, on_result,
                               session, self._expected_command(request), parent_op=parent_op,
                               handle=self._handles, priority=priority)
            self._pending[request_id] = pending
            # A stop goes to the HEAD of the queue: the reserved admission slot is only half the
            # guarantee, and a stop sitting behind four queued feeds is still a stop that did not
            # happen (R18).
            if priority:
                worker.queue.appendleft(pending)
            else:
                worker.queue.append(pending)
        worker.wake.set()
        self._arm_housekeeping()
        return Result(self.unit_id, session, request_id, method, op_id,
                      Response(request_id, 0, "queued", {}), "", handle=pending.handle)

    def cancel_operation(self, op_id: str, reason: str = ERR_CANCELLED) -> int:
        """Invalidate every uncommitted request of one operation and REMOVE it from the queue (R18).

        Taken under the same lock the writer takes to commit, so a request is either cancelled here
        before commitment -- and then never encoded and never written -- or already committed, in which
        case it is left alone and completes normally. Removing rather than tombstoning is what keeps the
        queue bounded by live work.
        """
        with self._lock:
            doomed = [p for p in self._pending.values()
                      if not p.committed and op_id in (p.op_id, p.parent_op)]
            worker = self._worker
            if worker is not None:
                for pending in doomed:
                    try:
                        worker.queue.remove(pending)
                    except ValueError:
                        pass
        for pending in doomed:
            self._complete(pending.request.id, None, reason)
        return len(doomed)

    def delivery_state(self, handle: int) -> str:
        """`written` | `failed` | `pending` | `unknown` for one SUBMISSION (R39, R48).

        Keyed on the submission handle, not the request id: V1's CRC-collision retry reallocates the id
        before the frame goes out, and a shutdown asking about the id it was first given would then lose
        track of the very stop it is waiting for. None of these states is ever "the unit stopped".
        """
        with self._lock:
            if handle in self._written:
                return "written"
            if handle in self._failed:
                return "failed"
            if any(p.handle == handle for p in self._pending.values()):
                return "pending"
            return "unknown"

    def delivery_time(self, handle: int) -> Optional[float]:
        """Write-completion time, never command acceptance or motor-start evidence."""
        with self._lock:
            return self._written_at.get(handle)

    def cancelled_before_write(self, handle: int) -> bool:
        with self._lock:
            return handle in self._not_written

    def queued(self) -> int:
        """How many requests are waiting to be written. Cancelled ones are gone, not tombstoned."""
        with self._lock:
            return len(self._worker.queue) if self._worker is not None else 0

    def _arm_housekeeping(self) -> None:
        """Arm the sweep for the NEXT ACTUAL DEADLINE, not on a periodic tick (R32).

        An idle unit costs nothing: with nothing outstanding there is no deadline, so no timer. The
        request is marshalled, so the timer is registered on the reactor thread even when a worker asks
        for it (R32).
        """
        if self._schedule is None:
            return
        with self._lock:
            deadlines = [p.deadline for p in self._pending.values()]
            if not deadlines:
                self._housekeeping_at = None
                return
            earliest = min(deadlines)
            if self._housekeeping_at is not None and self._housekeeping_at <= earliest:
                return                                   # already armed for this or sooner
            self._housekeeping_at = earliest
        delay = max(0.0, earliest - self._now())
        self._marshal(lambda: self._schedule(delay, self._housekeeping))

    def _housekeeping(self) -> None:
        with self._lock:
            self._housekeeping_at = None
        self.tick()
        self._arm_housekeeping()

    def tick(self, now: Optional[float] = None) -> None:
        """Reactor-driven housekeeping: expire deadlines, release quarantine, reap retired workers.

        Deadlines do NOT depend on a worker running (R6): a writer blocked on hardware flow control
        cannot stall expiry, because expiry happens here.
        """
        moment = self._now() if now is None else now
        self._expire(moment)
        with self._lock:
            self._reap_locked()

    def shutdown(self, reason: str = "shutdown") -> None:
        """Close, and refuse any connect attempt already in flight (R17)."""
        with self._lock:
            self._shutdown = True
        self.close(reason)

    def close(self, reason: str = "closed") -> None:
        """Stop the session. Returns immediately: the threads are reaped by `tick()` (R7).

        The session counter is bumped FIRST (R17), so anything a worker produced before this instant
        belongs to a session that is already past and is dropped at delivery rather than acted on.
        Every outstanding request is then completed as a failure; those failures are dropped at delivery
        when the session has moved on (R41), and the disconnect this method emits -- delivered
        unconditionally, to whoever is current -- is what releases a caller waiting on a session that is
        gone.
        """
        with self._lock:
            worker, was_connected = self._worker, self._connected
            session = self._session
            if worker is not None or was_connected:
                self._session += 1
            self._connected = False
            self._worker = None
            if worker is not None:
                worker.join_deadline = self._now() + JOIN_DEADLINE_S
                self._retiring.append(worker)
        if worker is None:
            return
        worker.stop.set()
        if worker.wake is not None:
            worker.wake.set()                         # unblocks a writer waiting for work
        if worker.port is not None:
            worker.port.close()                       # unblocks a reader parked in read()
        self._fail_all(ERR_SESSION_CLOSED)
        with self._lock:
            self._reap_locked()
        if was_connected:
            self._emit_connection(session, False, reason)

    # ------------------------------------------------------------------ worker threads
    def _report_superseded(self, attempt: int, on_ready) -> None:
        reason = ("unit %s: connection attempt %d was superseded before it opened" %
                  (self.unit_id, attempt))
        logging.info("openace: %s", reason)
        if on_ready is not None:
            self._marshal(lambda: on_ready(False, reason))

    def _open_and_read(self, worker: _Worker, on_ready) -> None:
        """The reader thread also owns the open, so the reactor never waits on a device (R7)."""
        try:
            port = self._open_port()
        except Exception as exc:
            reason = "%s: %s" % (ERR_OPEN_FAILED, exc)
            with self._lock:
                if self._worker is worker:
                    self._worker = None
                    self._retiring.append(worker)
            # No `_emit_connection` here (round-7 Minor 5): this attempt never reached `_connected =
            # True`, so a disconnect notice would tell a driver a session ended that, from the
            # driver's point of view, never began. `close()` observes the same asymmetry with its own
            # `if was_connected` guard; `on_ready(False, ...)` is the only signal this attempt owes.
            if on_ready is not None:
                self._marshal(lambda: on_ready(False, reason))
            return
        with self._lock:
            if self._worker is not worker or self._shutdown:   # closed or superseded while opening
                port.close()
                self._worker = None if self._worker is worker else self._worker
                superseded = True
            else:
                superseded = False
                worker.port = port
                self._connected = True
        if superseded:
            # The attempt still owes its caller an answer (I7). `UnitRuntime.open` passes the callback
            # that sets the unit's status, starts its poller and tells the extra the unit is ready;
            # returning silently here left a unit that lost this race sitting at whatever status it
            # held, with no poller and no error recorded. Every other abandonment path reports.
            self._report_superseded(worker.session, on_ready)
            return
        self._arm_housekeeping()
        writer = threading.Thread(target=self._writer_loop, args=(worker,),
                                  name="openace-%s-tx-%d" % (self.unit_id, worker.session))
        writer.daemon = True
        writer.start()
        worker.threads.append(writer)
        self._emit_connection(worker.session, True, "connected")
        if on_ready is not None:
            session = worker.session
            self._marshal(lambda: on_ready(True, "") if session == self.session else None)
        self._reader_loop(worker)

    def _reader_loop(self, worker: _Worker) -> None:
        buffer = bytearray()
        while not worker.stop.is_set():
            try:
                data = worker.port.read(self._read_size)
            except Exception as exc:
                self._lose(worker, "%s" % exc)
                return
            self._expire(self._now())                 # opportunistic; `tick()` is the authority
            if not data:
                continue
            buffer.extend(data)
            try:
                responses = self.framing.decode(buffer)
            except ProtocolError as exc:
                logging.warning("openace: %s: undecodable frame dropped: %s", self.unit_id, exc)
                continue
            for response in responses:
                self._accept(worker, response)

    def _writer_loop(self, worker: _Worker) -> None:
        while not worker.stop.is_set():
            expired = []  # type: List[int]
            with self._lock:
                pending = None
                now = self._now()
                while worker.queue:
                    candidate = worker.queue.popleft()
                    if self._pending.get(candidate.request.id) is not candidate:
                        continue
                    if candidate.deadline <= now:
                        expired.append(candidate.request.id)   # R30: do not commit a dead request
                        continue
                    # COMMIT under the same lock cancellation takes (R18): from here the request is
                    # going to be encoded and written, and `cancel_operation` will leave it alone.
                    candidate.committed = True
                    pending = candidate
                    break
                if pending is None:
                    worker.wake.clear()
            for request_id in expired:
                self._complete(request_id, None, ERR_TIMEOUT)
            if pending is None:
                worker.wake.wait(self._tick_s)
                continue
            if worker.stop.is_set():
                return
            frame = self._encode(pending)
            if frame is None:
                continue                              # _encode completed it with a named failure
            if pending.deadline <= self._now():
                # It expired between the commitment and the wire. Writing it now would put a command on
                # the device that openACE has already given up on, and whose reply it would drop (R30).
                self._complete(pending.request.id, None, ERR_TIMEOUT)
                continue
            try:
                worker.port.write(frame)
            except Exception as exc:
                with self._lock:
                    self._failed.add(pending.handle)
                self._lose(worker, "%s" % exc)
                return
            with self._lock:
                pending.written = True
                self._written.add(pending.handle)
                self._written_at[pending.handle] = self._now()

    def _encode(self, pending: _Pending) -> Optional[bytes]:
        """Encode, reallocating the request id when the framing refuses this one.

        V1's `encode` raises `CrcCollision` when a payload's CRC would look like a frame-start marker.
        Upstream re-rolled `request['id']` inside the codec; openACE allocates ids here, so the codec
        refuses and the transport -- the only id authority -- issues a fresh one and re-encodes.

        Every failure exit goes through `_complete`, which pops the pending entry exactly once, so a
        request that failed to encode can never also be completed by a later reply or by expiry.
        """
        for _ in range(MAX_ENCODE_RETRIES):
            try:
                frame = self.framing.encode(pending.request)
            except CrcCollision:
                # The lock only guards the `_pending` re-keying (round-7 Minor 3): `_complete` reaches
                # `_marshal` through `_deliver`, and calling it while still holding this lock would be
                # the one place this module breaks its own "marshal outside the lock" discipline.
                old_id = pending.request.id
                fresh = None
                with self._lock:
                    if self._pending.get(old_id) is not pending:
                        return None
                    del self._pending[old_id]
                    fresh = self.ids.allocate(pending.priority)
                    if fresh is not None:
                        pending.request.id = fresh
                        self._pending[fresh] = pending
                if fresh is None:
                    self._complete(old_id, None, ERR_NO_ID, entry=pending)
                    return None
                continue
            except ProtocolError as exc:
                self._complete(pending.request.id, None, "%s: %s" % (ERR_ENCODE, exc))
                return None
            return frame
        self._complete(pending.request.id, None,
                       "%s: %d id reallocations all collided" % (ERR_ENCODE, MAX_ENCODE_RETRIES))
        return None

    def _accept(self, worker: _Worker, response: Response) -> None:
        with self._lock:
            if self._worker is not worker:
                return                                # a previous connection's late answer
            pending = self._pending.get(response.id)
            mismatched = pending is not None and not self._answers(pending, response)
            if mismatched:
                pending = None
        if pending is None:
            if mismatched:
                logging.warning("openace: %s: dropped a reply to id %d answering command %s, which is "
                                "not what that request asked", self.unit_id, response.id,
                                response.command)
            if self._on_unsolicited is not None:
                session = worker.session
                self._marshal(lambda: self._on_unsolicited(session, response)
                              if session == self.session else None)
            return
        if self._now() > pending.deadline:
            # The answer came, but not in time. Completing it as a success here would make the deadline a
            # suggestion, and a late "ok" to a feed is exactly the evidence that must not be trusted.
            self._complete(response.id, None, ERR_TIMEOUT)
            return
        self._complete(response.id, response, "")

    def _lose(self, worker: _Worker, reason: str) -> None:
        """A transport-level failure on a worker: invalidate the session, then report it."""
        with self._lock:
            if self._worker is not worker or not self._connected:
                return
            # Bump the session FIRST (R31): anything this worker produced before this instant now
            # belongs to a past session and is dropped at delivery, rather than reaching a driver that
            # is about to be told the unit is gone.
            self._session += 1
            self._connected = False
            self._worker = None
            worker.join_deadline = self._now() + JOIN_DEADLINE_S
            self._retiring.append(worker)
        worker.stop.set()
        if worker.wake is not None:
            worker.wake.set()
        if worker.port is not None:
            worker.port.close()
        with self._lock:
            # Everything still outstanding on this session will never be written now, and saying so is
            # more truthful than letting a caller wait for a deadline and call it "timed out" (R48).
            for pending in self._pending.values():
                if pending.handle not in self._written:
                    self._failed.add(pending.handle)
        self._fail_all("%s: %s" % (ERR_DISCONNECTED, reason))
        self._emit_connection(worker.session, False, reason)

    # ------------------------------------------------------------------ completion and ids
    def _complete(self, request_id: int, response: Optional[Response], error: str,
                  entry: Optional[_Pending] = None) -> bool:
        """The ONE completion path. Pops atomically; returns whether this caller won the race (R6).

        Every terminal outcome comes through here -- a reply, a deadline, a cancellation, a lost session
        -- and each of them ALSO drops the request from the outgoing queue if it is still sitting there
        (R30). Leaving a completed request queued would let a stalled writer accumulate work that can
        never be answered, which is precisely the unbounded storage the bound exists to prevent.
        """
        with self._lock:
            pending = self._pending.pop(request_id, None) or entry
            if pending is None:
                return False
            if not pending.committed:
                self._not_written.add(pending.handle)
            worker = self._worker
            if worker is not None and not pending.committed:
                try:
                    worker.queue.remove(pending)
                except ValueError:
                    pass
        # `handle` carries forward here (round-7 Minor 2): R48 makes it the identifier of record for
        # delivery state, and a completion delivered without it would be a trap for a future caller
        # that reads `result.handle` instead of the acceptance result's.
        result = Result(self.unit_id, pending.session, request_id, pending.method, pending.op_id,
                        response, error, handle=pending.handle)
        callback = pending.on_result
        if callback is not None:
            self._deliver(pending.session, callback, result)
        return True

    def _deliver(self, session: int, callback, result: Result) -> None:
        """Marshal a result, re-checking the session AT DELIVERY TIME (R5).

        Nothing belonging to a session that is no longer live reaches a callback -- a failure no more
        than a success (R41). The reactor may have reconnected between the worker producing the result
        and the reactor draining it, and a stale success is exactly what must not reach a driver, while
        a stale failure would reach the NEW driver as though its own request had failed. What unblocks
        the old session's callers is the disconnect, which `_emit_connection` delivers unconditionally
        for exactly that reason; a caller waiting on a session that ended is answered there, not here.
        """
        def run():
            if session != self.session:
                # Neither successes NOR failures from an obsolete session are delivered (R41). A driver
                # instance belongs to its session: a failure aimed at the previous one would reach the
                # new driver as though its own request had failed. What unblocks the old session's
                # callers is the disconnect, which is delivered once, to the driver that is current.
                logging.info("openace: %s: dropped a %s from session %d (now %d)", self.unit_id,
                             "success" if result.ok else "failure", session, self.session)
                return
            callback(result)

        self._marshal(run)

    def _expire(self, now: float) -> None:
        with self._lock:
            due = [p.request.id for p in self._pending.values() if p.deadline <= now]
        for request_id in due:
            self._complete(request_id, None, ERR_TIMEOUT)

    def _fail_all(self, error: str) -> None:
        with self._lock:
            ids = list(self._pending)
        for request_id in ids:
            self._complete(request_id, None, error)

    @property
    def id_space_exhausted(self) -> bool:
        """True once ordinary requests can no longer be issued. Surfaced in status."""
        return self.ids.exhausted

    def ids_remaining(self) -> int:
        return self.ids.remaining()

    @staticmethod
    def _answers(pending: _Pending, response: Response) -> bool:
        """Does this reply answer the command the request encoded to? Unknown on either side means yes."""
        if pending.expect_command is None or response.command is None:
            return True
        return pending.expect_command == response.command

    def _expected_command(self, request: Request) -> Optional[int]:
        to_cmd = getattr(self.framing, "method_to_cmd", None)
        if to_cmd is None:
            return None                               # V1: the reply carries no command to match
        try:
            return to_cmd(request.method, request.params)[0]
        except ProtocolError:
            return None

    def pending_termination(self) -> str:
        """What on THIS session object has not terminated yet, or "".

        A reopen builds a new `SerialSession`, so `connect()`'s own join-deadline guard -- which
        protects a reopen that REUSES a session object -- cannot see this one's threads at all. The
        reopen asks here instead, and waits until this returns "".

        Being inside a join deadline is not proof of termination, and neither is a closed port fd: a
        reader can be parked between `read()` returning and its loop noticing `stop`, and a writer can
        be mid-frame. Both are threads that will still touch this session's state. The only evidence
        that a worker is gone is that its threads are not alive.

        Two kinds are reported. A retired WORKER, which `close()` put here. And an OPENER: a starter
        thread `connect()` began that has not published its worker yet, and which is about to open the
        port -- invisible to `_retiring` for exactly as long as it takes to get there.
        """
        with self._lock:
            self._reap_locked()
            self._openers = [t for t in self._openers if t.is_alive()]
            alive = [w for w in self._retiring if w.alive()]
            openers = len(self._openers)
        parts = []
        if alive:
            parts.append("session%s %s %s still running"
                         % ("" if len(alive) == 1 else "s",
                            ", ".join(str(w.session) for w in alive),
                            "is" if len(alive) == 1 else "are"))
        if openers:
            parts.append("%d connection attempt%s still opening the port"
                         % (openers, "" if openers == 1 else "s"))
        if not parts:
            return ""
        return "unit %s: %s" % (self.unit_id, "; ".join(parts))

    def _reap_locked(self) -> None:
        still = []
        for worker in self._retiring:
            if not worker.alive():
                continue
            if self._now() > worker.join_deadline:
                logging.warning("openace: %s: session %d threads still running past the join deadline",
                                self.unit_id, worker.session)
            still.append(worker)
        self._retiring = still

    def _emit_connection(self, session: int, connected: bool, reason: str) -> None:
        """Connection notifications are session-checked at delivery like every other result (R17).

        A `connected` notice from a session that is already past would otherwise tell a driver the unit
        is up when what is up is a different session -- or nothing at all. A DISCONNECT is delivered
        regardless, because a driver that was told about that session needs to hear it ended.
        """
        if self._on_connection is None:
            return
        # A CONNECT belongs to the session it opened and is dropped once that session is past. A
        # DISCONNECT carries the session that ENDED and is delivered unconditionally (I4): stamping it
        # with the counter's value at emit time made `connect()` -- which closes, then bumps again --
        # produce a notice that was already obsolete before it ran, so a reconnect over a live session
        # delivered no disconnect at all and the driver never failed the work it had in flight. The
        # driver decides what an old disconnect means to it; it is the only party that knows which
        # session it believes it is on.
        event = ConnectionEvent(self.unit_id, session, connected, reason)

        def run():
            if connected and session != self.session:
                logging.info("openace: %s: dropped an obsolete connect notice from session %d (now %d)",
                             self.unit_id, session, self.session)
                return
            self._on_connection(event)

        self._marshal(run)
