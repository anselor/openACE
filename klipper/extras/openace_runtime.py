"""Device runtime: reactor bridge, unit bring-up, status polling, and the motion gate.

This is where the three worlds meet, and each keeps its own rules:

  * **Transport threads** touch only their port and the injected `marshal`. `ReactorBridge.marshal`
    is `reactor.register_async_callback`, so every driver callback runs on the reactor thread
    (`design.md:80`).
  * **The coordinator** is synchronous and yields through `CoordinatorConfig.pump`. Here `pump` is
    `reactor.pause(...)`, which is how Klipper itself waits inside a command handler -- upstream
    `heaters._wait_for_temperature` loops on `reactor.pause(eventtime + 1.)`. Pausing lets timers,
    async callbacks and other greenlets run while the G-code command that called it stays unfinished,
    which is exactly the "wait without letting later moves overtake the tool change" the spec asks for
    (`design.md:125`).
  * **Deadlines** come from `ReactorClock`, so a test with a fake reactor controls them.

Whether an operation may run is decided by live facts at the point of use (macros registered, sensor
objects present, units connected, slots occupied), never by a configuration switch.
"""
import logging
import os

from openace.coordinator.select import Coordinator, CoordinatorConfig, Selection
from openace.drivers.ace1 import Ace1Driver
from openace.drivers.ace2 import Ace2Driver
from openace.drivers.runtime import AceConfig
from openace.model.loaded import LoadedRegistry
from openace.protocol.v1 import V1Framing
from openace.protocol.v2 import V2Framing
from openace.transport.discovery import (AmbiguousBinding, BindingNotFound, DiscoveryError, discover,
                                         inventory_fingerprint, resolve_binding)
from openace.transport.serial_port import PortError, open_port
from openace.transport.session import JOIN_DEADLINE_S, IdAllocator, ReplyStats, SerialSession

FRAMINGS = {"ace": V1Framing, "ace2": V2Framing}
DRIVERS = {"ace": Ace1Driver, "ace2": Ace2Driver}
# The unit heartbeat's floor. The driver asks for 5 Hz while one of its operations is in flight and 0.5 Hz
# otherwise (`Ace2Driver.next_poll_interval`); this only stops the timer being armed in the past.
MIN_POLL_S = 0.05
PUMP_TICK_S = 0.02
# How long `OPENACE_RECOVER` waits for one unit's reopen to answer before moving on. It covers the
# previous session's thread join plus a full identification round-trip, and it is bounded because the
# command must come back to the operator either way: a unit that did not answer stays disconnected and
# says so, rather than holding the G-code stream open indefinitely.
REOPEN_DEADLINE_S = 15.0


class ReactorClock:
    """The coordinator's Clock, backed by Klipper's reactor. One-shot timers, unregistered when they fire."""

    def __init__(self, reactor):
        self.reactor = reactor

    def now(self):
        return self.reactor.monotonic()

    def schedule(self, at, fn):
        holder = {}

        def fire(eventtime):
            self.reactor.unregister_timer(holder["timer"])
            fn()
            return self.reactor.NEVER

        holder["timer"] = self.reactor.register_timer(fire, at)
        return holder["timer"]


class ReactorBridge:
    def __init__(self, reactor, tick_s=PUMP_TICK_S):
        self.reactor = reactor
        self.tick = tick_s

    def marshal(self, fn):
        """Called ON A TRANSPORT THREAD. Does one thing: hand the work to the reactor."""
        self.reactor.register_async_callback(lambda eventtime: fn())

    def pump(self):
        """Yield to the reactor so callbacks, timers and other greenlets run. Never a busy loop."""
        self.reactor.pause(self.reactor.monotonic() + self.tick)


class UnitPoller:
    """Drives one unit's status heartbeat from a reactor timer, at the cadence the driver asks for.

    The driver decides the rate because only it knows whether an operation is in flight; the timer just
    honours it. When the unit is not connected the timer idles at the background rate rather than
    stopping, so a reconnect is noticed without a second mechanism.
    """

    def __init__(self, reactor, driver):
        self.reactor = reactor
        self.driver = driver
        self.timer = None
        self.last_poll = float("-inf")
        driver.set_activity_listener(self.wake)

    def wake(self):
        # Motion admission cannot inherit an idle two-second delay. Keep one timer and never
        # exceed active cadence, even if several stops are admitted in the same reactor turn.
        if self.timer is not None:
            due = max(self.reactor.monotonic() + MIN_POLL_S, self.last_poll + 0.2)
            self.reactor.update_timer(self.timer, due)

    def start(self):
        if self.timer is None:
            self.timer = self.reactor.register_timer(self._tick, self.reactor.NEVER)
        self.reactor.update_timer(self.timer, self.reactor.monotonic() + MIN_POLL_S)

    def stop(self):
        """Unregister, not just park (I3): `UnitRuntime.open` builds a NEW `UnitPoller` on every
        close/re-open cycle (`OPENACE_UNIT_ACCEPT`, a renewal, a re-identify after a replacement is
        accepted), so parking at `NEVER` would leave one more permanently-registered reactor timer
        behind on every cycle -- the "one owner per timer" constraint, and Global Constraint 10's
        one-reader/one-writer-thread budget, both cut against that."""
        if self.timer is not None:
            self.reactor.unregister_timer(self.timer)
            self.timer = None

    def _tick(self, eventtime):
        self.last_poll = eventtime
        self.driver.poll()
        return eventtime + max(MIN_POLL_S, self.driver.next_poll_interval())


class IdentityRecord:
    """The three things that get called "identity", kept apart (R9).

    * `location` -- the configured `usb_path`. Binds a PLACE. A unit bound only by location cannot tell
      a replacement from the original, and says so rather than implying it checked.
    * `adapter` -- the USB serial number. It may name a USB-serial bridge or a modified cable rather
      than the ACE, which is why it is labelled "adapter" and never "unit".
    * `device` -- the firmware UID (ACE 2's `discover_device`). The only candidate for real unit
      identity, and its stability is pending hardware.

    The record lives on the UnitRuntime, not on a driver: driver instances are per session, and the
    comparison has to survive a reconnect to mean anything.
    """

    def __init__(self, location=None, adapter=None, device=None):
        self.location = location
        self.adapter = adapter
        self.device = device

    @classmethod
    def from_document(cls, saved):
        saved = saved or {}
        return cls(saved.get("location"), saved.get("adapter"), saved.get("device"))

    def to_document(self):
        return {"location": self.location, "adapter": self.adapter, "device": self.device}

    @property
    def distinguishable(self):
        """Can this record tell one physical unit from another at all?"""
        return bool(self.device or self.adapter)

    def observed(self, candidate, identity):
        """What this connection actually evidenced (R22).

        Identification returns whatever exists: a firmware UID, an adapter serial, or neither. "Neither"
        is a legitimate outcome for a location-bound unit and is recorded as such rather than treated as
        a failure.
        """
        device = None
        if identity is not None:
            device = identity.key() if any(identity.uid) else None
        return IdentityRecord(candidate.by_path or candidate.device if candidate else None,
                              candidate.serial_number if candidate else None,
                              device)

    def replacement_of(self, other):
        """Is `other` evidence that a DIFFERENT unit is now on this binding?

        Only a change in something that distinguishes units counts. A location that stayed the same
        proves nothing either way, and saying otherwise would be a claim the evidence cannot support.
        """
        if not (self.distinguishable and other.distinguishable):
            return ""
        if self.device and other.device and self.device != other.device:
            return "firmware UID changed from %s to %s" % (self.device, other.device)
        if self.adapter and other.adapter and self.adapter != other.adapter:
            return "USB adapter serial changed from %s to %s" % (self.adapter, other.adapter)
        return ""

    def describe(self):
        if self.device:
            return "device %s" % self.device
        if self.adapter:
            return "adapter serial %s (identifies the cable/adapter, not necessarily the unit)" \
                % self.adapter
        return "location %s only: identity not distinguishable" % (self.location or "unknown")


class CandidateCache:
    """REL-04 F4: the last full sysfs walk, shared by the hot-plug scan, the unbound-unit retry and
    every `bind()` that walks.

    Only a walk over ALL framings may be recorded here: the screen rows and the retry are built from
    every generation's candidates, and a one-generation walk would hide the others. The fingerprint is
    the one taken immediately before that walk. After any walk that found the inventory changed, one
    more walk is asked for (`needs_walk`) even if the fingerprint then holds steady: udev may finish
    its links between two checks."""

    def __init__(self, counters=None):
        self.candidates = None        # the last full walk's list, or None before the first
        self.fingerprint = None
        self.confirm = False          # a confirming walk is due
        self.counters = counters

    def needs_walk(self, fingerprint):
        return self.candidates is None or self.confirm or fingerprint != self.fingerprint

    def record(self, fingerprint, candidates):
        """Store a full walk and the fingerprint taken just before it."""
        self.confirm = self.candidates is not None and fingerprint != self.fingerprint
        self.fingerprint, self.candidates = fingerprint, list(candidates)
        if self.counters is not None:
            self.counters.add("candidate_walks")


class UnitRuntime:
    """One configured `[openace_unit]`: its port binding, transport session and driver."""

    #: The host's shared `CandidateCache`, when it has one (REL-04 F4). A walk in `bind()` refreshes it.
    candidate_cache = None

    def __init__(self, unit, bridge, driver_config=None, sysfs_root="/", record=None):
        self.unit = unit
        self.bridge = bridge
        self.driver_config = driver_config or AceConfig(slots=unit.slots)
        self.sysfs_root = sysfs_root
        self.candidate = None
        self.session = None
        self.driver = None
        self.poller = None
        # One allocator per UNIT, for the life of the runtime: handed to every session this unit ever
        # opens, preserving active ownership and retirement across reconnects and renewals.
        # Binding/identity inspection can instantiate a runtime without a reactor.
        # Live communication always shares the bridge's monotonic clock.
        self.ids = (IdAllocator(unit.id, now=bridge.reactor.monotonic)
                    if bridge is not None else IdAllocator(unit.id))
        # REL-04 F6: reply times and failures for this unit, kept across reconnects like the ID pool.
        self.reply_stats = ReplyStats()
        self.record = record or IdentityRecord()
        self.observed_record = None        # what the refused connection evidenced, kept for ACCEPT
        self.slot_text = None              # (unit id, slot) -> "ACE A slot 2", for the driver's log lines
        self.replaced_reason = ""          # set when a replacement is detected; cleared by ACCEPT
        self.adopted = None                # AUD-05 A1: what the last identification adopted, for the host
        self.crossed = None                # AUD-05 A1 review: this port reaches another unit's ACE
        self.uid_owner = None              # (asking unit id, firmware UID) -> the unit that UID is on record for
        self.status = "not started"
        self.error = ""
        # Bumped whenever an attempt in flight is ABANDONED. `open()` captures
        # it and its completion callback checks it again: a reopen that timed out must not be allowed to
        # arrive late and change status, adopt an identity or hand a driver to the coordinator.
        self.epoch = 0

    def bind(self, claimed=None, candidates=None):
        """Resolve the configured binding to exactly one attached port, or refuse.

        `claimed` is the set of endpoints other configured units already resolved to. Two units landing
        on one endpoint means at least one binding is wrong, and BOTH are refused (R9): picking a winner
        would be the guess the whole identity design exists to avoid.

        `candidates` (REL-04 F4) is a list from an earlier walk; only the unbound-unit retry tick
        passes one. Every other caller -- open, reopen and auto-reconnect, startup, unit add -- walks
        sysfs here, so a device node back after a hub reset is seen at once, not at the next scan. The
        walk covers every framing (same cost: one walk), refreshes the shared cache, and is then
        filtered to this unit's generation.
        """
        framing = FRAMINGS[self.unit.generation]
        if candidates is None:
            cache = self.candidate_cache
            fingerprint = inventory_fingerprint(self.sysfs_root) if cache is not None else None
            candidates = discover(list(FRAMINGS.values()), self.sysfs_root)
            if cache is not None:
                cache.record(fingerprint, candidates)
        candidates = [c for c in candidates if getattr(c, "generation", framing.NAME) == framing.NAME]
        # `self.candidate` is assigned BEFORE the check below can raise (M6): `_start_units`'s conflict
        # scan reads `rt.candidate` off every unit that ran `bind()`, refused or not, to find every
        # rival on a contested endpoint. Raising before this assignment would leave a refused unit's
        # `candidate` at `None`, and the scan would see only one side of the collision -- silently
        # letting the other one bind and open.
        self.candidate = resolve_binding(self.unit.id, self.unit.binding, candidates,
                                         generation=framing.NAME)
        if claimed is not None and self.candidate.device in claimed:
            raise AmbiguousBinding(
                "unit %s and unit %s both resolve to %s; openACE refuses both rather than choosing one"
                % (self.unit.id, claimed[self.candidate.device], self.candidate.device))
        return self.candidate

    def check_identity(self, identity):
        """Compare what was observed against what is on record (R9) and adopt it. Returns "".

        AUD-05 A1: a unit that comes back with a different adapter serial (another cable or adapter) or
        firmware UID (another unit) is adopted, not refused. Refusing paused every tool change of a
        running print and could not be accepted until the print ended. `adopted` tells the host what
        changed, so it can say so and keep the head records as history (`_unit_heads_uncertain`)."""
        observed = self.record.observed(self.candidate, identity)
        reason = self.record.replacement_of(observed)
        self.adopted = None
        self.crossed = None
        owner = (self.uid_owner(self.unit.id, observed.device)
                 if reason and observed.device and self.uid_owner is not None else None)
        if owner:
            # Review of AUD-05 A1: this firmware UID is another configured unit's. It is never adopted
            # here: that would make this unit's slots drive the other ACE. The host re-binds each unit
            # to its own device when the bindings cross (`crossed`), and refuses otherwise.
            self.crossed = {"owner": owner, "candidate": self.candidate}
            self.replaced_reason = (
                "unit %s's USB connection reaches unit %s's ACE (firmware UID %s), not its own; check "
                "which ACE each USB cable goes to" % (self.unit.id, owner, observed.device))
            return self.replaced_reason
        self.replaced_reason = ""
        if reason:
            self.adopted = {"reason": reason, "previous": self.record.device,
                            "device_changed": bool(self.record.device and observed.device
                                                   and self.record.device != observed.device)}
            logging.warning("openace: unit %s: %s; adopting the unit now attached", self.unit.id, reason)
        self.record = IdentityRecord(observed.location, observed.adapter or self.record.adapter,
                                     observed.device or self.record.device)
        return ""

    def accept_replacement(self):
        """`OPENACE_UNIT_ACCEPT`: adopt the identity that was REVIEWED, not a blank one (R22).

        Discarding the observed device identity here would leave the unit unidentifiable again, so the
        next replacement would go unnoticed -- the opposite of what accepting one is for. Loaded state
        is a separate matter and is cleared by the caller: the filament in this unit's slots is not the
        filament that was in the old one's.
        """
        self.replaced_reason = ""
        self.record = self.observed_record or self.record.observed(self.candidate, None)
        self.observed_record = None

    def open(self, on_done, marshal=None, port_factory=None, candidate=None):
        """`candidate` lets a caller that already ran `bind()` (`_start_units`'s "bind every unit
        first, then open" pass, R33) hand over the SAME resolution, port and endpoint-claim check
        included, instead of this re-running `bind()` on its own (M5): a second, unconsulted discovery
        pass could land on an endpoint another unit had since claimed, between the two passes. A caller
        with no prior bind of its own (`OPENACE_UNIT_ACCEPT`'s reopen) omits it and gets one here."""
        if candidate is not None:
            self.candidate = candidate
        else:
            try:
                candidate = self.bind()
            except DiscoveryError as exc:
                self.status, self.error = "unbound", str(exc)
                on_done(False, str(exc))
                return
        framing = FRAMINGS[self.unit.generation]()
        factory = port_factory or (lambda: open_port(candidate.device, self.unit.generation))
        clock = ReactorClock(self.bridge.reactor)
        self.session = SerialSession(self.unit.id, framing, factory, marshal or self.bridge.marshal,
                                     schedule=lambda delay, fn: clock.schedule(clock.now() + delay, fn),
                                     ids=self.ids, now=clock.now, stats=self.reply_stats)
        # The generation picks the driver; nothing here hard-codes one (R1).
        # A `usb_path:` binding is an explicit operator decision to bind a LOCATION, so the driver is
        # told about it and stops demanding an identifier the operator has already said does not exist.
        # A `usb_serial:` binding keeps every strict check: it names a device, and a port that stopped
        # reporting that serial is evidence, not an inconvenience.
        self.driver = DRIVERS[self.unit.generation](self.unit.id, self.session, self.driver_config,
                                                    usb_serial=candidate.serial_number,
                                                    location_bound=self.unit.binding.startswith("usb_path:"),
                                                    now=clock.now, slot_text=(
                                                        None if self.slot_text is None else
                                                        lambda slot, uid=self.unit.id, words=self.slot_text:
                                                        words(uid, slot)))
        self.session._on_connection = self.driver.on_connection
        epoch, session, driver = self.epoch, self.session, self.driver

        def finished(report):
            if self.epoch != epoch or self.session is not session or self.driver is not driver:
                # This attempt was abandoned (a reopen that ran out of time) or superseded. Its answer
                # describes a connection openACE has already disowned, so nothing may be built on it:
                # not a status, not an identity comparison, and above all not the driver handoff the
                # caller's `on_done` performs. The attempt's own session is shut down by whoever
                # abandoned it; all that is left here is to say nothing.
                logging.info("openace: unit %s: discarding a late answer from an abandoned connection "
                             "attempt", self.unit.id)
                return
            if report.ok:
                refusal = self.check_identity(report.identity)
                if refusal:
                    self.status, self.error = "replaced", refusal
                    logging.warning("openace: %s", refusal)
                    self.close("identity refused")
                    on_done(False, refusal)
                    return
            self.status = "ready" if report.ok else "failed"
            self.error = report.reason
            if report.ok:
                self.poller = UnitPoller(self.bridge.reactor, self.driver)
                self.poller.start()
            else:
                logging.warning("openace: unit %s: %s", self.unit.id, report.reason)
            on_done(report.ok, report.reason)

        try:
            self.driver.open(finished)
        except PortError as exc:
            self.status, self.error = "failed", str(exc)
            on_done(False, str(exc))

    def may_renew(self, coordinator=None):
        """Whether this unit may be renewed right now (R16). Returns a refusal reason, or "".

        An empty request table is NOT idleness: an acknowledged feed may still be moving with nothing
        outstanding, and closing the port under it would lose the only channel that could stop it. So
        the runtime asks the DRIVER whether it has a live operation, and the coordinator whether a stop
        is unresolved, before it takes the link away.
        """
        if self.driver is None or self.status != "ready":
            return "unit %s is not connected" % self.unit.id
        if self.driver.has_active_operation():
            return ("unit %s has motion in flight; renewing would close the only link that could stop it"
                    % self.unit.id)
        if coordinator is not None and coordinator.stop_pending.get(self.unit.id):
            return "unit %s has an unresolved stop" % self.unit.id
        return ""

    def renew(self, on_done, coordinator=None):
        """Close, reopen and RE-IDENTIFY (R16). The driver's `open` does the identification round-trip,
        and a mismatch refuses the unit exactly as it does at startup."""
        refusal = self.may_renew(coordinator)
        if refusal:
            on_done(False, refusal)
            return False
        logging.info("openace: renewing unit %s", self.unit.id)
        self.driver.close("renewal")
        self.driver.open(lambda report: on_done(report.ok, report.reason))
        return True

    def may_reopen(self):
        """Whether a controlled reopen may be attempted right now (D1). Returns a refusal, or "".

        This is NOT `may_renew`. A renewal takes a WORKING link away and puts it back, so it asks
        whether anything is in flight. A reopen is the opposite situation: the link is already gone,
        and the only questions are whether it is really gone and whether the operator still owes an
        identity decision. Whether the previous session's threads have terminated is asked separately,
        by `await_termination`, because the answer to that one is worth WAITING for.
        """
        if self.replaced_reason:
            return self.replaced_reason
        if self.driver is not None and self.driver.snapshot().connected:
            return "unit %s is already connected" % self.unit.id
        return ""

    def await_termination(self):
        """Wait until nothing from the previous session can still touch the port.

        Two workers must never hold one unit, and the evidence that the previous one is gone is that
        its threads are not alive -- not that its join deadline has not expired yet, and not that its
        port fd was closed. A reader parked between `read()` returning and its loop noticing `stop`,
        and a writer part-way through a frame, are both still running and both still touch session
        state; `close()` closing the fd only unblocks them, it does not end them.

        So this WAITS, and it waits the way everything in a Klipper command waits: `bridge.pump()` is
        `reactor.pause`, which yields to timers, async callbacks and other greenlets. It never sleeps
        and never blocks the reactor. If the join deadline passes with something still alive, it
        returns the reason and the reopen is refused rather than overlapped.
        """
        session = self.session
        if session is None:
            return ""
        deadline = session._now() + JOIN_DEADLINE_S
        pending = session.pending_termination()
        while pending and session._now() < deadline:
            self.bridge.pump()
            pending = session.pending_termination()
        if not pending:
            return ""
        # Never "restart Klipper": during a paused print that ends the print.
        return ("%s; openACE will not open a second connection over it. Wait a moment for it to "
                "finish, then try again." % pending)

    def abandon_reopen(self, reason):
        """Disown a reopen attempt that ran out of time.

        The attempt may still be inside `open_port`, or waiting on an identification reply. Leaving it
        to land later would mean a unit that reported a timed-out reconnect to the operator quietly
        becoming `ready` afterwards -- with an identity comparison and a driver handoff nobody asked
        for, at a moment when recovery has already moved on and told the operator the unit is down.

        Two things make that impossible. The epoch is bumped, so `open`'s completion callback discards
        whatever arrives. And the attempt's own session is shut down, so the starter finds itself
        superseded and closes the port instead of connecting on it. Getting the unit back then takes a
        new, explicit `OPENACE_RECOVER`.
        """
        self.epoch += 1
        if self.session is not None:
            self.session.shutdown("reopen abandoned: %s" % reason)
        if self.driver is not None:
            self.driver.close("reopen abandoned: %s" % reason)
        if self.poller is not None:
            self.poller.stop()
        self.status, self.error = "failed", reason

    def reopen(self, on_done, claimed=None):
        """Reopen a unit whose session closed while its port stayed present (D1).

        Everything a first open does, in the same order and with the same refusals: the id allocator is
        the RUNTIME's, so no id is reused across the reconnect (R35a); the binding is resolved again
        against the endpoints other units have already claimed, because a port that moved while the
        cable was out must not be adopted silently; and `open()` runs identification and compares the
        result against the persisted record, so a DIFFERENT unit on the binding is refused here exactly
        as it is at startup, until `OPENACE_UNIT_ACCEPT`.

        What it deliberately does not do is restore loaded state. A link coming back says nothing about
        what is in the slots or at the heads; every head stays unknown until recovery proves otherwise.
        """
        refusal = self.may_reopen()
        if refusal:
            on_done(False, refusal)
            return False
        logging.info("openace: reopening unit %s", self.unit.id)
        self.close("reopen")
        if self.session is not None:
            # Final for the OLD session object (R17): a starter racing this must not reopen the port
            # behind the new session's back.
            self.session.shutdown("reopen")
        blocked = self.await_termination()
        if blocked:
            self.status, self.error = "failed", blocked
            on_done(False, blocked)
            return False
        try:
            candidate = self.bind(claimed=claimed)
        except DiscoveryError as exc:
            self.status, self.error = "unbound", str(exc)
            on_done(False, str(exc))
            return False
        self.status, self.error = "reopening", ""
        self.open(on_done, candidate=candidate)
        return True

    def cost_counters(self):
        """REL-04 F6: this unit's reply counts since boot, with the ID pool's late replies."""
        row = self.reply_stats.snapshot()
        row["late_replies"] = int(self.ids.status().get("late_replies", 0))
        return row

    def close(self, reason="klippy:disconnect"):
        self.epoch += 1  # Invalidate pending identify callbacks before close can yield.
        if self.poller is not None:
            self.poller.stop()
        if self.driver is not None:
            self.driver.close(reason)
        self.status = "closed"

    def describe(self):
        connected = bool(self.driver and self.driver.snapshot().connected)
        # `ready` is a statement about a LINK, so it may not outlive one (D1, ruling 4). The unit is
        # opened and identified, then the cable comes out: `self.status` is still the last thing the
        # open reported, and status read "ready" beside "connected: false". Reporting the connection
        # is the honest answer, and it is the one the action text is written against.
        status = "disconnected" if (self.status == "ready" and not connected) else self.status
        diagnostics = self.driver.diagnostics() if self.driver is not None else {}
        slots = [dict(row) for row in diagnostics.get("slots", [])]
        view = getattr(self, "view", None)
        if view is not None:
            try:
                identities = dict((slot.index, slot.has_identity) for slot in view.snapshot().slots)
                for row in slots:
                    row["has_identity"] = identities.get(row.get("index"), False)
            except Exception:
                pass
        return {"status": status, "error": self.error,
                "port": self.candidate.device if self.candidate else None,
                "identity": self.record.describe(),
                "identity_distinguishable": self.record.distinguishable,
                "replacement_suspected": bool(self.replaced_reason),
                "firmware": self._device_firmware(),
                "port_present": self.port_present(),
                "connected": connected,
                "assist_mode": self.driver_config.assist_mode,
                "assist_regulation": ("device buffer; no finite length/time bound; USB-loss stop unverified"
                                      if self.driver_config.assist_mode == "buffer" else "disabled or legacy"),
                # D7: the words behind the presence bools, so a "no spool present" refusal can be
                # checked against what the device actually reported.
                "rollback_assist_supported": bool(self.driver is not None and self.driver.capabilities().assist.rollback),
                "motion_diagnostics": diagnostics.get("motion", {}),
                "slots": slots}

    def _device_firmware(self):
        device = self.driver.snapshot().device if self.driver is not None else None
        return (device.firmware or None) if device is not None else None


    def port_present(self):
        """Is the port this unit is bound to attached RIGHT NOW?

        It is what tells "the cable is out" apart from "the session dropped but the device is still
        there", and those two need different instructions: one is a trip to the printer, the other is
        a reopen openACE can perform itself.

        A stat of the endpoint this unit last resolved to, not a discovery pass: `describe()` runs on
        every status read, and a sysfs scan per poll would be a cost Global Constraint 10 does not have
        room for. The binding is re-resolved when it matters, inside `reopen`.
        """
        device = self.candidate.device if self.candidate is not None else None
        return bool(device) and os.path.exists(device)


def build_coordinator(host, printer_adapter, units, clock, bridge):
    """Assemble the phase-1 coordinator around real drivers and a real printer adapter."""
    from openace.model.labels import slot_label, slot_words
    def read_distances(destination, fingerprint):
        return host.store.read_slot_distances(destination, fingerprint)

    def save_distances(destination, fingerprint, hub_mm, head_mm):
        """RB-25: persist first, then the cache-only apply."""
        if host.persistence != "ok":
            raise RuntimeError("persistence is %s" % host.persistence)
        candidate = host.store.slot_distance_candidate(destination, fingerprint, hub_mm=hub_mm, head_mm=head_mm)
        from openace.model.persistence import to_document
        host._persist_candidate(repr(to_document(candidate)), host.store.config_revision)
        host.store.apply_slot_distances(candidate)

    import json
    # The learned hub clearance depends on the route's GEOMETRY only: which heads and units exist and
    # how they are wired (both already part of the coordinator's fingerprint), each head's capture
    # distances and sensor, each unit's identity, and the [openace_path] sections. Operator,
    # 2026-09-20: budgets, speeds and other [openace] options changed nightly and every change
    # threw the learned distance away; those never change how far the hub is.
    # `extruder_index` (batch C) is skipped while UNSET so the fingerprints stored before it existed stay
    # byte-identical; an explicit index is real geometry and changes it. Other None values stay: they
    # were always part of the fingerprint.
    def _geometry(cfg, drop=("feed_speed", "retract_speed", "name")):
        items = cfg.__dict__ if hasattr(cfg, "__dict__") else (dict(cfg) if isinstance(cfg, dict) else {"v": cfg})
        # PURGE-02: `sensor_to_nozzle_mm` and `purge_multiplier` are not route geometry: never in it.
        return sorted((k, str(v)) for k, v in items.items()
                      if k not in drop and k not in ("sensor_to_nozzle_mm", "purge_multiplier")
                      and not (k == "extruder_index" and v is None))
    fingerprint = json.dumps({
        "heads": [_geometry(c) for c in (getattr(host, "_head_cfgs", ()) or ())],
        "units": [_geometry(c) for c in (getattr(host, "_unit_cfgs", ()) or ())],
        "paths": sorted((k, str(v)) for k, v in (getattr(host, "path_clear_mm", {}) or {}).items()),
        "unload_modes": sorted((k, str(v)) for k, v in (getattr(host, "unload_modes", {}) or {}).items()),
    }, sort_keys=True, default=str)
    config = CoordinatorConfig(read_slot_distances=read_distances, save_slot_distances=save_distances,
                               source_label=lambda d: slot_label(host.store.unit_letters, d.unit, d.slot),
                               slot_text=lambda unit_id, slot: slot_words(host.store.unit_letters, unit_id, slot),
                               hub_margin_mm=host.config.hub_margin_mm,
                               hub_backoff_step_mm=host.config.hub_backoff_step_mm,
                               shared_stall_band_mm=host.config.shared_stall_band_mm,
                               withdraw_step_mm=host.config.withdraw_step_mm,
                               rest_withdraw_fraction=host.config.rest_withdraw_fraction,
                               print_active=lambda: bool(getattr(host, "job_active", False)) and (
                                   host.lifecycle._print_state() == "printing" or getattr(host, "_resuming", False)),
                               job_active=lambda: bool(getattr(host, "job_active", False)),
                               progress=getattr(host, "_progress_event", None),
                               purge_minimum_mm3=host.target.purge_minimum_mm3,
                               purge_multiplier=lambda head: next(
                                   (c.purge_multiplier for c in (getattr(host, "_head_cfgs", ()) or ())
                                    if c.id == head and c.purge_multiplier is not None),
                                   host.target.purge_multiplier),
                               min_flush_vol_mm3=host.target.min_flush_vol_mm3,
                               adaptive_config_fingerprint=fingerprint,
                               adaptive_timeout_s=host.config.adaptive_timeout_s,
                               adaptive_probe_s=host.config.adaptive_probe_s,
                               adaptive_attempts=host.config.adaptive_attempts,
                               adaptive_corrections=host.config.adaptive_corrections,
                               adaptive_backoff_mm=host.config.adaptive_backoff_mm,
                               adaptive_clearance_mm=host.config.adaptive_clearance_mm,
                               adaptive_travel_mm=host.config.adaptive_travel_mm,
                               load_attempts=host.config.load_attempts,
                               load_verify_fraction=host.config.load_verify_fraction,
                               unload_attempts=host.config.unload_attempts,
                               unload_retries=max(0, int(host.config.unload_attempts) - 1),
                               feed_retry_mm=host.config.feed_retry_mm, path_clear_mm=dict(host.path_clear_mm),
                               hub_spring_mm=host.config.hub_spring_mm, preclear_mm=host.config.preclear_mm,
                               retract_mm=host.config.retract_mm,
                               runout_purge_mm=host.config.runout_purge_mm,
                               tip_identify_push_mm=host.config.tip_identify_push_mm,
                               tip_identify_moved_mm=host.config.tip_identify_moved_mm,
                               tip_identify_step_mm=host.config.tip_identify_step_mm,
                               assisted_reverse_step_mm=host.config.assisted_reverse_step_mm,
                               fast_load_speed=host.config.fast_load_speed,
                               fast_load_fraction=host.config.fast_load_fraction,
                               feed_to_sensor_mm=host.config.feed_to_sensor_mm,
                               unload_modes=dict(host.unload_modes),
                               source_settings=host.store.effective_source_settings(),
                               temp_tolerance=host.config.temp_tolerance,
                               ready_band_c=host.config.ready_band_c,
                               pump=bridge.pump,
                               assist_fault=host._assist_fault, spool_spent=host.note_spool_spent,
                               console=host.console_line)
    loaded = host.store.loaded if isinstance(getattr(host.store, "loaded", None), LoadedRegistry) \
        else LoadedRegistry(host.store.topology.heads)
    coordinator = Coordinator(host.store.topology, host.store.default_map, loaded, host.store.identities,
                              units, printer_adapter, clock, config)
    coordinator.bind_pause_state(host.resume_transaction)
    return coordinator


class RoutingAdapter:
    """The one seam between the binding's job state and the coordinator (R1).

    The binding owns routing. This turns its frozen job map, its slicer expectations and its
    configuration revision into a `Selection`, and it is the only thing that does. The coordinator is
    handed a resolved destination and never looks a tool up again, so there is exactly one place where a
    sliced tool becomes a head and a slot.

    It is also the only thing that pushes expectations into the coordinator, and it does so on the same
    two events the binding already has: job activate and job clear.
    """

    def __init__(self, host, coordinator):
        self.host = host
        self.coordinator = coordinator
        self.revision = 0

    def sync_job(self):
        """Called on job activate, job clear, OPENACE_JOB_MAP and every expectations update (R27).

        `set_job` drops per-head `_head_tool` provenance, which is the point: a sliced tool id is only
        meaningful within its own job, and carrying one across would index the NEXT job's purge matrix
        with the previous job's number.
        """
        self.revision += 1
        self.coordinator.set_job(None, self.host.expectations.exps)
        # The coordinator never sees a job object (routing is the binding's), so the routing revision
        # is what scopes a pause and its provenance.
        self.coordinator.job_key = self.revision
        return self.revision

    def preheat(self, tool, destination, target):
        """Speculative heating, through the same seam as a selection (R26, R36).

        It hands over the DESTINATION the binding resolved, exactly as a selection does. Passing the
        tool number instead would let the coordinator resolve it again against its own maps, and with a
        job map in force those are not the job's: the wrong nozzle would be heated, which is the
        failure the single routing authority exists to prevent.
        """
        return self.coordinator.preheat_destination(self.selection_for(tool, destination),
                                                    float(target))

    def recover(self, head):
        """Recovery reads the same live state a selection does (R26)."""
        self.refresh()
        return self.coordinator.recover(head)

    def refresh(self):
        """Re-point the coordinator at the store's LIVE objects.

        An edit REPLACES `identities`, `default_map` and `topology` (persist-then-swap) rather than
        mutating them, so a coordinator built at `klippy:ready` would otherwise keep selecting against
        the wiring and filament identities that existed then. Every entry point that reads them --
        selection, preheat, recovery -- calls this first.
        """
        self.coordinator.configuration_revision = self.host.store.config_revision
        self.coordinator.identities = self.host.store.identities
        self.coordinator.default_map = self.host.store.default_map
        self.coordinator.topology = self.host.store.topology
        self.coordinator.loaded = self.host.store.loaded

    def selection_for(self, tool, destination):
        self.refresh()
        return Selection(tool, destination, self.host.expectations.exps, self.revision,
                         self.coordinator.loaded_tool_for_head(destination.head))

    def select(self, tool, destination):
        return self.coordinator.select_destination(self.selection_for(tool, destination))

    def prepare_direct(self, head, temperature):
        self.refresh()
        return self.coordinator.prepare_direct(head, temperature)

    def complete_direct(self, head, prime_mm, step_mm):
        self.refresh()
        return self.coordinator.complete_direct(head, prime_mm, step_mm)

    def unload(self, head, to_unit):
        self.refresh()
        return self.coordinator.unload_head(head, to_unit=to_unit)
