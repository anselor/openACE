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
  * **ID rollover.** Wire IDs wrap inside a per-unit pool. Outstanding submissions, committed
    writers and recently retired IDs are excluded. Retirement survives reconnects, and ordinary
    requests cannot use the dedicated stop reserve. Every completion compares the exact pending
    object so a timeout/reuse race cannot complete another request sharing its old integer ID.

    A defensive late-response guard delays reuse. V1 has no command discriminator, and V2 repeating
    the same command is also ambiguous if an arbitrarily old frame arrives after reuse. The finite
    guard does not claim to make that impossible. It prevents recent stale responses from being
    credited; normal rollover does not require reconnecting or restarting the printer.

**The correlation contract**, in full, because every clause of it is a way a reply can complete the
wrong operation:

  1. *Range and wraparound.* Ids run 1..MAX_ID (0xFFFE) and wrap. V2 masks the id to 16 bits on the wire
     (`v2.py:143`), and 0xFFFE < 0x10000, so the masking is lossless and no two live ids can alias.
  2. *Owned reuse.* No live submission or writer loses its ID. Completed IDs enter quarantine
     before becoming eligible; reconnecting does not discard that quarantine.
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
from .delivery import DeliveryJournal

DEFAULT_MAX_OUTSTANDING = 8
DEFAULT_READ_SIZE = 256
DEFAULT_TICK_S = 0.05
MAX_ID = 0xFFFE
MAX_ENCODE_RETRIES = 4
JOIN_DEADLINE_S = 2.0
# A dedicated ID range stays available to stops when ordinary IDs are busy or quarantined.
# Admission also reserves queue capacity; ID space and queue capacity are separate bounds.
STOP_RESERVE = 64
ID_QUARANTINE_S = 60.0  # defensive late-reply guard, not a firmware maximum response time

# result.error values (empty means success)
ERR_TIMEOUT = "timeout"
ERR_QUEUE_FULL = "queue_full"
ERR_DISCONNECTED = "disconnected"
ERR_SESSION_CLOSED = "session_closed"
ERR_NOT_CONNECTED = "not_connected"
ERR_ENCODE = "encode_failed"
ERR_CANCELLED = "cancelled"
ERR_NO_ID = "id_space_exhausted"
EXHAUSTED_MESSAGE = ("openACE has no eligible ordinary request IDs: they are in use or waiting for "
                     "the late-response guard. Stop capacity is reserved separately. This is temporary "
                     "pool availability, not a lifetime counter limit; inspect the connection and "
                     "retry after IDs become eligible.")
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
    id_owner: Any = field(default_factory=object)
    completed: bool = False
    writer_ids: List[int] = field(default_factory=list)
    written_at: Optional[float] = None   # session clock when the bytes went out (REL-04 F6 reply time)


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


@dataclass
class _IdOwnership:
    token: Any
    pins: int = 0
    retired: bool = False
    guard_s: float = 0.0


class IdAllocator:
    """Bounded wire-ID pool, shared by every connection for one physical unit.

    Rollover is normal. Live submissions and writers retain their IDs; retirement survives
    reconnects. Quarantine protects recent late replies, not arbitrarily delayed identical frames.
    Only sessions acquire this lock; the pool never calls back into a session.
    """
    def __init__(self, unit_id: str, max_id: int = MAX_ID, stop_reserve: int = STOP_RESERVE,
                 now: Callable[[], float] = time.monotonic,
                 quarantine_s: float = ID_QUARANTINE_S) -> None:
        if not 0 <= stop_reserve < max_id or quarantine_s < 0:
            raise ValueError("invalid ID pool size, stop reserve or quarantine")
        self.unit_id, self.max_id, self.stop_reserve = unit_id, max_id, stop_reserve
        self._now, self.quarantine_s = now, quarantine_s
        self._next = 0
        self._issued = 0
        self._owners = {}  # type: Dict[int, _IdOwnership]
        self._quarantine = {}  # type: Dict[int, float]
        self._seen = set()  # bounded by the wire ID count
        self._late_replies = 0
        self._lock = threading.Lock()

    def _prune(self, moment):
        for request_id, until in list(self._quarantine.items()):
            if until <= moment:
                del self._quarantine[request_id]

    def allocate(self, priority: bool = False, owner=None, exclude=()) -> Optional[int]:
        with self._lock:
            self._prune(self._now())
            limit = self.max_id if priority else self.max_id - self.stop_reserve
            # Ordinary rollover skips the dedicated stop range rather than consuming it.
            for _ in range(limit):
                self._next = self._next % limit + 1
                request_id = self._next
                if request_id in self._owners or request_id in self._quarantine or request_id in exclude:
                    continue
                self._owners[request_id] = _IdOwnership(owner if owner is not None else object())
                self._seen.add(request_id)
                self._issued += 1
                return request_id
            return None

    def pin(self, request_id, owner) -> bool:
        with self._lock:
            entry = self._owners.get(request_id)
            if entry is None or entry.token is not owner or entry.retired:
                return False
            entry.pins += 1
            return True

    def _retire(self, request_id, entry):
        del self._owners[request_id]
        self._quarantine[request_id] = self._now() + max(self.quarantine_s, entry.guard_s)

    def retire(self, request_id, owner, guard_s=0.0) -> bool:
        with self._lock:
            entry = self._owners.get(request_id)
            if entry is None or entry.token is not owner:
                return False
            entry.retired = True
            entry.guard_s = max(entry.guard_s, guard_s)
            if not entry.pins:
                self._retire(request_id, entry)
            return True

    def unpin(self, request_id, owner) -> bool:
        with self._lock:
            entry = self._owners.get(request_id)
            if entry is None or entry.token is not owner or not entry.pins:
                return False
            entry.pins -= 1
            if not entry.pins and entry.retired:
                self._retire(request_id, entry)
            return True

    def late_response(self, request_id) -> bool:
        """Previously issued, unmatched replies are never unsolicited fresh telemetry."""
        with self._lock:
            if request_id not in self._seen:
                return False
            self._late_replies += 1
            if request_id not in self._owners:
                self._quarantine[request_id] = max(self._quarantine.get(request_id, 0), self._now() + self.quarantine_s)
            return True

    def status(self):
        with self._lock:
            self._prune(self._now())
            ordinary = self.max_id - self.stop_reserve
            unavailable = set(self._owners) | set(self._quarantine)
            return {"ordinary_available": ordinary - sum(i <= ordinary for i in unavailable),
                    "stop_available": self.max_id - len(unavailable),
                    "stop_reserve_available": self.stop_reserve - sum(i > ordinary for i in unavailable),
                    "active": len(self._owners), "quarantined": len(self._quarantine),
                    "earliest_available_at": min(self._quarantine.values(), default=None),
                    "late_replies": self._late_replies, "issued": self._issued}

    @property
    def exhausted(self) -> bool:
        return self.remaining() == 0

    def remaining(self) -> int:
        return self.status()["ordinary_available"]

    def issued(self) -> int:
        return self.status()["issued"]


class ReplyStats:
    """REL-04 F6: per-unit reply evidence, kept across every session the unit opens.

    Owned by the unit's runtime and handed to each session, like the ID pool, so a reconnect does not
    lose the counts. Updated from the transport threads and read from the reactor, so it is locked.
    `late_replies` is not here: the ID pool already counts those."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._rtt_ms_sum = 0.0
        self._replies = 0
        self._timeouts = 0
        self._expired_unsent = 0
        self._status_read_failures = 0

    def reply(self, rtt_s: float) -> None:
        with self._lock:
            self._replies += 1
            self._rtt_ms_sum += max(0.0, rtt_s) * 1000.0

    def timeout(self, written: bool = True) -> None:
        """A request that ran out of time. Only one that was WRITTEN is a timeout the unit is
        answerable for; one that expired in the queue (or whose ID could not be pinned) before it was
        written is counted apart, as `expired_unsent`."""
        with self._lock:
            if written:
                self._timeouts += 1
            else:
                self._expired_unsent += 1

    def status_read_failed(self) -> None:
        with self._lock:
            self._status_read_failures += 1

    def snapshot(self) -> Dict[str, int]:
        with self._lock:
            return {"reply_rtt_ms_sum": int(round(self._rtt_ms_sum)), "reply_count": self._replies,
                    "timeouts": self._timeouts, "expired_unsent": self._expired_unsent,
                    "status_read_failures": self._status_read_failures}


class SerialSession:
    def __init__(self, unit_id: str, framing, open_port: Callable[[], Any],
                 marshal: Callable[[Callable[[], None]], None],
                 on_connection: Optional[Callable[[ConnectionEvent], None]] = None,
                 on_unsolicited: Optional[Callable[[int, Response], None]] = None,
                 now: Callable[[], float] = time.monotonic,
                 schedule: Optional[Callable[[float, Callable[[], None]], Any]] = None,
                 max_outstanding: int = DEFAULT_MAX_OUTSTANDING, read_size: int = DEFAULT_READ_SIZE,
                 tick_s: float = DEFAULT_TICK_S, ids: Optional["IdAllocator"] = None,
                 stats: Optional[ReplyStats] = None) -> None:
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
        self.ids = ids if ids is not None else IdAllocator(unit_id, now=now)
        # Owned by the UnitRuntime too when it has one (REL-04 F6); a bare session counts for itself.
        self.stats = stats if stats is not None else ReplyStats()
        self._housekeeping_at = None     # the deadline the timer is currently armed for
        self._read_size = read_size
        self._tick_s = tick_s
        self._max_outstanding = max_outstanding
        self._lock = threading.RLock()
        self._pending = {}           # type: Dict[int, _Pending]
        # Ids whose bytes reached the port. DELIVERY only: it says the frame was handed to the OS, not
        # that the unit accepted it and certainly not that anything stopped moving (R39).
        self._delivery = DeliveryJournal()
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
        self._writer_waits = 0       # REL-04 F5 test hook: how many times a writer has gone to sleep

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
            owner = object()
            request_id = self.ids.allocate(priority, owner)
            if request_id is None:
                return Result(self.unit_id, self._session, 0, method, op_id, None, ERR_NO_ID)
            session, worker = self._session, self._worker
            request = Request(method, dict(params or {}), request_id)
            self._handles += 1
            pending = _Pending(request, method, op_id, self._now() + timeout_s, timeout_s, on_result,
                               session, self._expected_command(request), parent_op=parent_op,
                               handle=self._handles, priority=priority, id_owner=owner)
            self._pending[request_id] = pending
            self._delivery.pin(pending.handle)  # through terminal callback delivery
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
            self._complete(pending.request.id, None, reason, entry=pending)
        return len(doomed)

    def delivery_state(self, handle: int) -> str:
        """`written` | `failed` | `pending` | `unknown` for one SUBMISSION (R39, R48).

        Keyed on the submission handle, not the request id: V1's CRC-collision retry reallocates the id
        before the frame goes out, and a shutdown asking about the id it was first given would then lose
        track of the very stop it is waiting for. None of these states is ever "the unit stopped".
        """
        with self._lock:
            state = self._delivery.state(handle)
            if state != "unknown":
                return state
            if any(p.handle == handle for p in self._pending.values()):
                return "pending"
            return "unknown"

    def delivery_time(self, handle: int) -> Optional[float]:
        """Write-completion time, never command acceptance or motor-start evidence."""
        with self._lock:
            return self._delivery.time(handle)

    def cancelled_before_write(self, handle: int) -> bool:
        with self._lock:
            return self._delivery.cancelled_before_write(handle)

    def retain_delivery_handles(self, owner, handles):
        """A client explicitly needs delivery evidence past the recent-history cache."""
        with self._lock:
            self._delivery.retain(owner, handles)

    def release_delivery_owner(self, owner):
        with self._lock:
            self._delivery.release(owner)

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
            expired = []  # exact pending objects, never reusable integer snapshots
            with self._lock:
                pending = None
                now = self._now()
                while worker.queue:
                    if not worker.queue[0].priority and self._awaiting_reply():
                        break                          # one request on the wire at a time
                    candidate = worker.queue.popleft()
                    if self._pending.get(candidate.request.id) is not candidate:
                        continue
                    if candidate.deadline <= now:
                        expired.append(candidate)
                        continue
                    # Commitment and the ID pin share cancellation's lock. A timeout may
                    # finish logical work while write blocks; it cannot free this wire ID.
                    if not self.ids.pin(candidate.request.id, candidate.id_owner):
                        expired.append(candidate)
                        continue
                    candidate.writer_ids.append(candidate.request.id)
                    self._delivery.pin(candidate.handle)
                    candidate.committed = True
                    pending = candidate
                    break
                wait_s = None
                if pending is None:
                    # REL-04 F5: nothing written on this pass, so clear `wake` under the lock (not only
                    # when the queue is empty: a request held behind the one on the wire would
                    # otherwise leave it set and spin the loop), then sleep until there is work:
                    # forever with an empty queue, the rest of the wire wait (or the post-reply gap)
                    # when the head of the queue is held. Everything that makes work -- `send`,
                    # `_complete` of a committed request, `close`, `_lose` -- sets `wake` after its own
                    # locked change, so no wakeup is lost.
                    worker.wake.clear()
                    if worker.queue:
                        wait_s = max(0.0, self._wire_wait_locked())
            for candidate in expired:
                self._complete(candidate.request.id, None, ERR_TIMEOUT, entry=candidate)
            if pending is None:
                if expired:
                    continue                           # look at the queue again before sleeping
                self._writer_waits += 1               # test hook: one per sleep
                worker.wake.wait(wait_s)
                continue
            try:
                if worker.stop.is_set():
                    self._complete(pending.request.id, None, ERR_SESSION_CLOSED, entry=pending)
                    return
                frame = self._encode(pending)
                if frame is None:
                    continue
                if pending.deadline <= self._now():
                    self._complete(pending.request.id, None, ERR_TIMEOUT, entry=pending)
                    continue
                with self._lock:
                    live = self._worker is worker and self._pending.get(pending.request.id) is pending
                if not live or worker.stop.is_set():
                    continue
                # Taken before the write, so a reply the reader decodes before this thread returns from
                # `write` still has a send time (REL-04 F6 reply time; the write itself is microseconds).
                pending.written_at = self._now()
                try:
                    worker.port.write(frame)
                except Exception as exc:
                    with self._lock:
                        self._delivery.failed(pending.handle)
                    self._lose(worker, "%s" % exc)
                    return
                with self._lock:
                    pending.written = True
                    self._delivery.written(pending.handle, self._now())
                    self._on_wire = (pending, time.monotonic(), self._now())
            finally:
                # Includes encode collisions and retiring workers. A completed request's
                # quarantine starts only after the final possible write has ended.
                for request_id in pending.writer_ids:
                    self.ids.unpin(request_id, pending.id_owner)
                pending.writer_ids.clear()
                with self._lock:
                    self._delivery.unpin(pending.handle)

    # The unit answers a request in 20-170 ms, and silently drops some requests that arrive while it is
    # still handling another (measured 2026-11-27: about one read in eight lost during a purge while
    # status polls, counter reads and commands overlapped). So the next ordinary request waits for the
    # previous one's reply, or this long in wall-clock time. A stop never waits.
    WIRE_WAIT_S = 0.25
    # REL-04 F5: how long the next ordinary request waits after a reply. Replies are now handed over as
    # they arrive, about 50 ms sooner than when each read ran out its timeout, and nobody has measured
    # whether the unit accepts a request that soon after it answered. 0 until a walk shows more
    # timeouts; raise it then rather than reverting F5. A stop never waits.
    POST_REPLY_GAP_S = 0.0

    def _wire_wait_locked(self) -> float:
        """Seconds the next ORDINARY request must still wait, 0 when it may go. Called with the lock held.

        It waits while the previous one is on the wire with no reply (up to WIRE_WAIT_S), then for
        POST_REPLY_GAP_S after the last reply."""
        on_wire = self.__dict__.get("_on_wire")
        if on_wire is not None:
            pending, written_at, clock_at = on_wire
            # Either clock ending the wait is enough: the session clock is the reactor's in production and
            # a simulated one under test, where wall-clock waiting would outlast simulated deadlines.
            remaining = min(self.WIRE_WAIT_S - (time.monotonic() - written_at),
                            self.WIRE_WAIT_S - (self._now() - clock_at))
            if (pending.completed or self._pending.get(pending.request.id) is not pending
                    or remaining <= 0):
                self._on_wire = None
            else:
                return remaining
        gap = self.POST_REPLY_GAP_S
        replied_at = self.__dict__.get("_replied_at")
        if gap > 0 and replied_at is not None:
            remaining = gap - (time.monotonic() - replied_at)
            if remaining > 0:
                return remaining
        return 0.0

    def _awaiting_reply(self) -> bool:
        """Called with the lock held."""
        return self._wire_wait_locked() > 0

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
                    if self._pending.get(old_id) is not pending or pending.completed:
                        return None
                    fresh = self.ids.allocate(pending.priority, pending.id_owner,
                                              exclude=pending.writer_ids)
                    if fresh is not None:
                        if pending.writer_ids:
                            self.ids.pin(fresh, pending.id_owner)
                            pending.writer_ids.append(fresh)
                        del self._pending[old_id]
                        pending.request.id = fresh
                        self._pending[fresh] = pending
                        self.ids.retire(old_id, pending.id_owner, pending.timeout_s)
                if fresh is None:
                    # The original entry still owns old_id. No detached pop fallback.
                    self._complete(old_id, None, ERR_NO_ID, entry=pending)
                    return None
                continue
            except ProtocolError as exc:
                self._complete(pending.request.id, None, "%s: %s" % (ERR_ENCODE, exc), entry=pending)
                return None
            return frame
        self._complete(pending.request.id, None,
                       "%s: %d id reallocations all collided" % (ERR_ENCODE, MAX_ENCODE_RETRIES), entry=pending)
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
            if self.ids.late_response(response.id):
                return
            if self._on_unsolicited is not None:
                session = worker.session
                self._marshal(lambda: self._on_unsolicited(session, response)
                              if session == self.session else None)
            return
        if self._now() > pending.deadline:
            # The answer came, but not in time. Completing it as a success here would make the deadline a
            # suggestion, and a late "ok" to a feed is exactly the evidence that must not be trusted.
            self._complete(response.id, None, ERR_TIMEOUT, entry=pending)
            return
        self._complete(response.id, response, "", entry=pending)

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
                self._delivery.failed(pending.handle)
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
            pending = self._pending.get(request_id)
            if pending is None or (entry is not None and pending is not entry) or pending.completed:
                return False
            del self._pending[request_id]
            pending.completed = True
            self.ids.retire(request_id, pending.id_owner, pending.timeout_s)
            if not pending.committed:
                self._delivery.cancelled(pending.handle)
            worker = self._worker
            if worker is not None and not pending.committed:
                try:
                    worker.queue.remove(pending)
                except ValueError:
                    pass
            completed_at = self._now()
            if response is not None and pending.written:
                self._replied_at = time.monotonic()        # POST_REPLY_GAP_S counts from here
            # The request on the wire (or one committed to it) is finished: a request held behind it
            # may go now, so the writer is woken rather than left to its wire-wait deadline.
            wake = worker.wake if (worker is not None and pending.committed and worker.queue) else None
        if wake is not None:
            wake.set()
        if error == ERR_TIMEOUT:
            self.stats.timeout(written=pending.written)
        elif response is not None and pending.written_at is not None:
            self.stats.reply(completed_at - pending.written_at)
        # `handle` carries forward here (round-7 Minor 2): R48 makes it the identifier of record for
        # delivery state, and a completion delivered without it would be a trap for a future caller
        # that reads `result.handle` instead of the acceptance result's.
        result = Result(self.unit_id, pending.session, request_id, pending.method, pending.op_id,
                        response, error, handle=pending.handle)
        callback = pending.on_result
        if callback is not None:
            self._deliver(pending.session, callback, result)
        else:
            with self._lock:
                self._delivery.unpin(pending.handle)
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
            try:
                if session != self.session:
                    logging.info("openace: %s: dropped a %s from session %d (now %d)", self.unit_id,
                                 "success" if result.ok else "failure", session, self.session)
                    return
                callback(result)
            finally:
                with self._lock:
                    self._delivery.unpin(result.handle)

        self._marshal(run)

    def _expire(self, now: float) -> None:
        with self._lock:
            due = [p for p in self._pending.values() if p.deadline <= now]
        for pending in due:
            self._complete(pending.request.id, None, ERR_TIMEOUT, entry=pending)

    def _fail_all(self, error: str) -> None:
        with self._lock:
            entries = list(self._pending.values())
        for pending in entries:
            self._complete(pending.request.id, None, error, entry=pending)

    @property
    def id_space_exhausted(self) -> bool:
        """No ordinary ID is eligible now; this is temporary capacity, not a lifetime limit."""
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
