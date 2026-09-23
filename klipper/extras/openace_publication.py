# klipper/extras/openace_publication.py
"""lane_data publication, extracted from `openace.py`.

Dependency shape: this collaborator owns no state. Every attribute it reads or writes lives on the
`host` (the `OpenACE` instance) it is constructed with, so an instance attribute a test sets --
`obj._requested_revision`, `obj._retry_timer` -- is the same object this code sees, and a method a test
replaces on the class (`OpenACE._make_transport`, `OpenACE._make_runner`) is still the one called.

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

from openace.binding.publisher import LaneDataPublisher, UrllibTransport  # noqa: F401
from openace.model.lane_data import project_lane_data


class Publication:
    def __init__(self, host):
        self.host = host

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
            return
        host.inventory_publication = "stale"
        host.last_error = "lane_data publish failed: %s" % res.error
        if res.retry_after is not None:
            host._arm_retry(res.retry_after)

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

    def publish(self):
        host = self.host
        if host.publisher is None:
            return
        loads = host.store.loaded.all() if hasattr(host.store.loaded, "all") else {}
        rows = project_lane_data(host.store.default_map, host.store.topology, host.store.identities,
                                 unit_names=dict(getattr(host.store, "unit_names", {}) or {}),
                                 presence=host._publication_presence(), loads=loads)
        # A monotonic publication sequence, not the config revision: presence and load changes republish
        # without any configuration edit, and an older in-flight result must not mark newer rows current.
        host._publish_seq += 1
        host._requested_revision = host._publish_seq
        host.publisher.request(rows, host._publish_seq)
