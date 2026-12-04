# klipper/extras/openace_publication.py
"""lane_data publication, extracted from `openace.py`.

Dependency shape: the state openACE and its tests share lives on the `host` (the `OpenACE` instance)
this collaborator is constructed with, so an instance attribute a test sets -- `obj._requested_revision`,
`obj._retry_timer` -- is the same object this code sees, and a method a test replaces on the class
(`OpenACE._make_transport`, `OpenACE._make_runner`) is still the one called. Only publication's own
bookkeeping (REL-03: the rows requested and confirmed, and the stale-retry timer) lives here.

PublicationHost contract (everything this module touches):
    reactor, printer, config.inventory_publication, store
    publisher, inventory_publication, last_error
    _publisher_generation, _requested_revision, _retry_timer
    _make_transport(), _make_runner()

Threading: `_on_publish_result` runs on the publisher's worker thread and does nothing but
`reactor.register_async_callback`; every decision happens in `_apply_publish_result` on the reactor
thread (phase-2 Global Constraint 3, unchanged here).
"""
import logging
import threading

from openace.binding.cost_counters import CountingTransport
from openace.binding.publisher import LaneDataPublisher, UrllibTransport  # noqa: F401
from openace.model.lane_data import project_lane_data


# After the publisher's own quick retries are spent, a stale lane_data keeps being retried, slower,
# for as long as it is stale (REL-03 review: when idle nothing else may ever re-send). Seconds.
STALE_RETRY_S = (30.0, 60.0, 120.0, 240.0, 300.0)


class Publication:
    def __init__(self, host):
        self.host = host
        # REL-03: publication's own bookkeeping, which nothing outside this class reads.
        self._requested_rows = None       # (sequence, rows) of the latest request
        self._confirmed_rows = None       # (generation, sequence, rows) Moonraker confirmed for it
        self._stale_timer = None
        self._stale_step = 0

    def make_transport(self):
        return UrllibTransport(self.host.config.moonraker_url)

    def make_runner(self):
        return lambda fn: threading.Thread(target=fn, daemon=True).start()

    def start(self):
        host = self.host
        if host.config.inventory_publication == "off":
            host.publisher = None
            host.inventory_publication = "off"
            return
        transport = host._make_transport()
        if transport is None:
            host.publisher = None
            return
        cost = getattr(host, "cost_report", None)
        if cost is not None:
            # REL-04 F6: every lane_data request counted on the worker thread. Wrapped here rather than
            # in `make_transport`, so a transport a test or a target supplies is counted as well.
            transport = CountingTransport(transport, cost.counters)
        host._publisher_generation += 1
        host.publisher = LaneDataPublisher(transport, host._make_runner(), self.on_result,
                                           afc_present=host.printer.lookup_object("AFC", None) is not None,
                                           generation=host._publisher_generation)

    def stop(self, reason):
        """Stop publishing. This touches only publication's own timer: `_poll_timer` belongs to the print
        lifecycle, and disarming it here once left a finished print marked active forever."""
        host = self.host
        if host.publisher is not None:
            host.publisher.stop(reason)
            host.publisher = None
        if host._retry_timer is not None:
            host.reactor.update_timer(host._retry_timer, host.reactor.NEVER)
        self._cancel_stale_retry()
        self._confirmed_rows = None
        # Status is the documented operator surface for degradation: leaving "current"/"pending" in
        # place here would tell an operator reading status during a shutdown that publication is up to
        # date when it has in fact stopped. "declined" and "off" are exceptions -- they are the reason
        # publication stopped, set by `apply_result`/`start`, and stay authoritative.
        if host.inventory_publication not in ("declined", "off"):
            host.inventory_publication = "stopped"
        logging.info("openace: lane_data publication stopped (%s)", reason)

    def on_result(self, res):
        """Called on the worker thread: hop to the reactor before touching anything else."""
        self.host.reactor.register_async_callback(lambda et: self.host._apply_publish_result(res))

    def apply_result(self, res):
        host = self.host
        if host.publisher is None or res.generation != host.publisher.generation:
            return                                        # a superseded publisher's result
        if res.declined:
            host.inventory_publication = "declined"
            host.last_error = res.declined
            host._stop_publication("publication declined")
            logging.warning("openace: %s", res.declined)
            return
        if res.ok:
            if res.revision == host._requested_revision:
                host.inventory_publication = "current"
                requested = self._requested_rows
                confirmed = None
                if requested is not None and requested[0] == res.revision:
                    confirmed = (res.generation, res.revision, requested[1])
                self._confirmed_rows = confirmed
                self._stale_step = 0
            return
        host.inventory_publication = "stale"
        self._confirmed_rows = None
        host.last_error = "lane_data publish failed: %s" % res.error
        if res.retry_after is not None:
            host._arm_retry(res.retry_after)
        else:
            self.arm_stale_retry()

    def arm_stale_retry(self):
        """The quick retries are spent and lane_data is stale: try again later, backing off to a
        ceiling, until a publish succeeds. Unit events do not arrive while idle (with no unit connected
        there are none at all), so without this a change made while Moonraker was down would stay stale
        in lane_data, which Orca reads, until some unrelated edit."""
        host = self.host
        # A fresh timer each time: this can run while the previous one is still finishing (its publish
        # failed straight away), and a running timer's own return value, NEVER, decides its next wake.
        self._cancel_stale_retry()
        delay = STALE_RETRY_S[min(self._stale_step, len(STALE_RETRY_S) - 1)]
        self._stale_step += 1
        self._stale_timer = host.reactor.register_timer(self.fire_stale_retry,
                                                        host.reactor.monotonic() + delay)

    def _cancel_stale_retry(self):
        if self._stale_timer is not None:
            self.host.reactor.unregister_timer(self._stale_timer)
            self._stale_timer = None

    def fire_stale_retry(self, eventtime):
        host = self.host
        if (host.inventory_publication == "stale" and host.publisher is not None
                and not host.publisher.stopped):
            self.publish()                    # fresh rows; a failure arms the next, longer wait
        return host.reactor.NEVER

    def arm_retry(self, delay):
        """One retry timer, kept so `stop()` can cancel it. Armed on the reactor thread only."""
        host = self.host
        if host._retry_timer is None:
            host._retry_timer = host.reactor.register_timer(self.fire_retry, host.reactor.NEVER)
        host.reactor.update_timer(host._retry_timer, host.reactor.monotonic() + delay)

    def fire_retry(self, eventtime):
        publisher = self.host.publisher
        if publisher is not None and not publisher.stopped:
            publisher.retry()
        return self.host.reactor.NEVER

    def _count(self, name):
        cost = getattr(self.host, "cost_report", None)
        if cost is not None:
            cost.counters.add(name)

    def publish(self, verify=True):
        host = self.host
        if host.publisher is None:
            return
        self._count("publish_calls")
        loads = host.store.loaded.all() if hasattr(host.store.loaded, "all") else {}
        rows = project_lane_data(host.store.default_map, host.store.topology, host.identity_view(),
                                 unit_names=dict(getattr(host.store, "unit_names", {}) or {}), loads=loads)
        if not verify and self._already_published(rows):
            self._count("publish_skipped")
            return
        # A monotonic publication sequence, not the config revision: presence and load changes republish
        # without any configuration edit, and an older in-flight result must not mark newer rows current.
        host._publish_seq += 1
        host._requested_revision = seq = host._publish_seq
        self._requested_rows = (seq, rows)
        self._count("publisher_requests")
        host.publisher.request(rows, seq)

    def _already_published(self, rows):
        """True when Moonraker already holds exactly `rows` from THIS publisher, so a request would be
        a GET that finds nothing to write (REL-03: 5-10 such round trips per swap). Consulted only for
        `verify=False` publishes: rows changed in Moonraker by someone else are invisible here, so the
        callers that must catch that (a unit coming up, a reconnect, commands) always send.

        All of these must hold, or the request goes out: publication is "current" (a failed attempt
        sets "stale" and clears the record; `arm_stale_retry` keeps retrying it); the confirmed result is this
        publisher's (a restart or `start()` makes a new generation); it answered the LATEST request
        (a newer request still in flight may write different rows); and the rows are equal. Moonraker
        keeps lane_data in its database across its own restarts; a request made while it is down
        fails and so is retried."""
        host = self.host
        confirmed = self._confirmed_rows
        requested = self._requested_rows
        return (confirmed is not None and requested is not None and host.inventory_publication == "current"
                and confirmed[0] == host.publisher.generation
                and confirmed[1] == requested[0]
                and confirmed[2] == rows)
