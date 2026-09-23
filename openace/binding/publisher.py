"""Coalescing lane_data publisher (spec section 3).

Threading contract (roadmap phase-2 "publishing ... without blocking the reactor"): the worker runs off
the reactor thread and touches NOTHING but the injected transport. It never creates a timer and never
calls into Klipper. Every outcome leaves through `on_result`, which the binding immediately marshals onto
the reactor thread with `reactor.register_async_callback`; retry timers are armed there and call back into
`retry()`. One worker at a time, one pending snapshot (latest wins).

Cancellation is checked between network operations, not only at the start: `stop()` can land while a
request is in flight, so the worker re-checks before each write. A request already issued may finish, but
no further mutation begins — a stopped publisher never writes another row.
"""
import json
import threading
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional
from urllib import request as urlrequest
from urllib.error import URLError, HTTPError
from urllib.parse import urlencode

OUR_PREFIX = "openace_tool_"
NAMESPACE = "lane_data"
MAX_RETRIES = 3
RETRY_BASE_S = 2.0


class TransportError(Exception):
    pass


class NamespaceNotFound(TransportError):
    """Raised for a genuine HTTP 404 on the namespace GET -- never inferred from error text, since the
    base URL (and so the string "404") can appear in an unrelated transport failure's message."""
    pass


@dataclass
class PublishResult:
    revision: int
    ok: bool
    error: str = ""
    foreign_keys: List[str] = field(default_factory=list)
    declined: str = ""
    retry_after: Optional[float] = None
    generation: int = 0


class UrllibTransport:
    def __init__(self, base_url: str, timeout_s: float = 3.0) -> None:
        self.base = base_url.rstrip("/")
        self.timeout = timeout_s

    def _call(self, method: str, query: str = "", body: Optional[dict] = None):
        url = "%s/server/database/item%s" % (self.base, ("?" + query) if query else "")
        data = json.dumps(body).encode("utf-8") if body is not None else None
        req = urlrequest.Request(url, data=data, method=method, headers={"Content-Type": "application/json"})
        try:
            resp = urlrequest.urlopen(req, timeout=self.timeout)
            try:
                return json.loads(resp.read().decode("utf-8") or "{}")
            finally:
                resp.close()
        except HTTPError as e:
            if e.code == 404:
                raise NamespaceNotFound("%s %s: 404" % (method, url))
            raise TransportError("%s %s: %s" % (method, url, e))
        except (URLError, OSError, ValueError) as e:
            raise TransportError("%s %s: %s" % (method, url, e))

    def get_namespace(self, ns: str) -> Dict[str, dict]:
        try:
            r = self._call("GET", urlencode({"namespace": ns}))
        except NamespaceNotFound:
            return {}
        return dict((r.get("result") or {}).get("value") or {})

    def post_item(self, ns: str, key: str, value: dict) -> None:
        self._call("POST", body={"namespace": ns, "key": key, "value": value})

    def delete_item(self, ns: str, key: str) -> None:
        self._call("DELETE", urlencode({"namespace": ns, "key": key}))


def check_conflict(foreign_keys: List[str], afc_present: bool) -> Optional[str]:
    if foreign_keys and afc_present:
        return ("lane_data already has %d row(s) from another publisher (e.g. %s) and an AFC object is present; "
                "openACE inventory publication declined (set inventory_publication: off to silence)"
                % (len(foreign_keys), foreign_keys[0]))
    return None


class LaneDataPublisher:
    def __init__(self, transport, run_in_thread: Callable[[Callable[[], None]], None],
                 on_result: Callable[[PublishResult], None], afc_present: bool = False,
                 generation: int = 0) -> None:
        self.transport = transport
        self.generation = generation
        self._run = run_in_thread
        self._on_result = on_result
        self._afc_present = afc_present
        self._lock = threading.Lock()
        self._pending = None  # type: Optional[tuple]
        self._in_flight = False
        self._attempt = 0
        self._stopped = False
        self._stop_reason = ""

    # ----- reactor-thread API -----
    @property
    def stopped(self) -> bool:
        return self._stopped

    def stop(self, reason: str) -> None:
        with self._lock:
            self._stopped = True
            self._stop_reason = reason
            self._pending = None

    def request(self, rows: Dict[str, dict], revision: int) -> None:
        with self._lock:
            if self._stopped:
                return
            self._pending = (dict(rows), revision)
            if self._in_flight:
                return
            self._in_flight = True
        self._run(self._work)

    def retry(self) -> None:
        """Called from the reactor thread by the timer the binding armed for a failed attempt."""
        with self._lock:
            if self._stopped or self._pending is None or self._in_flight:
                return
            self._in_flight = True
        self._run(self._work)

    # ----- worker thread -----
    def _cancelled(self) -> bool:
        with self._lock:
            return self._stopped

    def _work(self) -> None:
        with self._lock:
            if self._stopped or self._pending is None:
                self._in_flight = False
                return
            rows, revision = self._pending
            self._pending = None

        result_to_send = None
        should_continue = False
        counted = False          # this work cycle has already charged _attempt (see the delivery block)
        foreign = []

        try:
            # Read, then DECIDE, then write: ownership of the namespace is settled before any mutation.
            existing = self.transport.get_namespace(NAMESPACE)
            if self._cancelled():
                with self._lock:
                    self._in_flight = False
                return                                    # stopped during the GET: write nothing at all
            foreign = sorted(k for k in existing if not k.startswith(OUR_PREFIX))
            conflict = check_conflict(foreign, self._afc_present)
            if conflict:
                with self._lock:
                    self._stopped = True
                    self._stop_reason = conflict
                    self._in_flight = False
                result_to_send = PublishResult(revision, False, "", foreign, declined=conflict,
                                               generation=self.generation)
            else:
                for key, value in sorted(rows.items()):
                    if self._cancelled():
                        with self._lock:
                            self._in_flight = False
                        return
                    if existing.get(key) != value:
                        self.transport.post_item(NAMESPACE, key, value)
                for key in sorted(existing):
                    if self._cancelled():
                        with self._lock:
                            self._in_flight = False
                        return
                    if key.startswith(OUR_PREFIX) and key not in rows:
                        self.transport.delete_item(NAMESPACE, key)
                with self._lock:
                    self._attempt = 0
                    more = self._pending is not None
                    self._in_flight = more
                    should_continue = more
                result_to_send = PublishResult(revision, True, "", foreign, generation=self.generation)
        except Exception as e:
            with self._lock:
                self._attempt += 1
                attempt = self._attempt
                if self._pending is None:
                    self._pending = (rows, revision)
                self._in_flight = False
            counted = True
            retry_after = RETRY_BASE_S * attempt if attempt <= MAX_RETRIES else None
            result_to_send = PublishResult(revision, False, str(e), [], retry_after=retry_after,
                                           generation=self.generation)

        if result_to_send is not None:
            try:
                self._on_result(result_to_send)
                if should_continue:
                    self._run(self._work)
            except Exception:
                # A raising callback (or a raising re-arm) is a failed attempt like any transport
                # error -- not a silently wedged _in_flight that blocks every future request().
                #
                # ONE work cycle is ONE attempt. When the transport already failed, `counted` says this
                # cycle was charged in the except branch above, and charging it again here would skip a
                # backoff step (2s then 6s instead of 2s, 4s, 6s) and give up after two failures instead
                # of three -- for the single combined failure the operator was told to expect one retry
                # delay for.
                with self._lock:
                    if not counted:
                        self._attempt += 1
                    if self._pending is None:
                        self._pending = (rows, revision)
                    self._in_flight = False
                raise
