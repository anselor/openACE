# klipper/extras/openace_heater.py
"""M104/M109 routing, extracted from `openace.py`.

Dependency shape: no state of its own. `host` is the `OpenACE` instance; the guard
(`host._require_established`) and the job map are read through it on every command, so a test that
replaces one of those on the instance still sees its replacement called.

HeaterHost contract (everything this module touches):
    printer, gcode, reactor, adapter, store, config.stock_temp_policy, ownership
    heater_routing, heater_routing_reason, heater_primitive, _pending_temp, _current_tool, _job_map
    _require_established(gcmd)

Phase-3 note: nothing here learns about motion. Routing still resolves a logical tool exactly once and
calls the adapter's PHYSICAL heater primitive, so the vendor's own `box_modify_t<n>` mapping is never
applied a second time (phase-2 Global Constraint 12).
"""
import logging

from openace.coordinator.temp_policy import route_temp_command

# Said in status whenever heater routing is unavailable, so nobody has to infer what "unavailable" means.
UNROUTED_NOTE = ("vendor M104/M109 untouched; T<n> on those commands keeps the vendor's physical-head "
                 "meaning; logical tool aliases are not temperature-routed")


class HeaterRouting:
    def __init__(self, host):
        self.host = host

    def active_head(self):
        host = self.host
        th = host.printer.lookup_object("toolhead", None)
        if th is None:
            return None
        # One implementation of the lookup, shared with the printer adapter (M2).
        return host.store.topology.head_for_extruder(th.get_extruder().get_name())

    def idle_standby(self, gcmd, previous_head, destination_head, started_in_job):
        """D12: cool only the departed physical head after a successful idle selection.

        Check lifecycle both sides of the yielding selection. A print that began or ended during
        selection must not let this idle policy overwrite its slicer temperatures.
        """
        host = self.host
        host._reconcile_print_state()
        if started_in_job or host.job_active or host.printer.is_shutdown():
            return
        # Operator policy (2026-09-20): outside a print nothing needs heat once the selection is
        # done -- the departed head AND the freshly loaded head both go to standby_temp. During a
        # print the slicer owns temperatures and this policy never touches them.
        heads = []
        if previous_head is not None and previous_head != destination_head:
            heads.append(previous_head)
        if destination_head is not None:
            heads.append(destination_head)
        if not heads:
            return
        if host.heater_primitive is None:
            gcmd.respond_info("openace: selection succeeded; standby was not applied: "
                              "no verified physical heater primitive")
            return
        for name in heads:
            head = host.store.topology.heads[name]
            try:
                host.heater_primitive.heat_physical(head.extruder_index, host.config.standby_temp, False)
            except Exception as exc:
                # Selection succeeded; do not misreport its loaded-state evidence as a failed change.
                raise gcmd.error("openace: selection succeeded, but standby for %s failed: %s"
                                 % (name, exc))

    def failed_standby(self, gcmd, head, started_in_job):
        """D27: do not leave a failed idle swap's working head hot.

        During a print the slicer remains the sole standby-temperature authority.  This cleanup is
        best effort so a heater-routing problem cannot hide the selection and recovery reason that
        the operator actually needs.
        """
        host = self.host
        host._reconcile_print_state()
        if (started_in_job or host.job_active or head is None or host.printer.is_shutdown()):
            return
        if host.heater_primitive is None:
            gcmd.respond_info("openace: failed selection left %s temperature unchanged: "
                              "no verified physical heater primitive" % head)
            return
        physical = host.store.topology.heads[head]
        try:
            host.heater_primitive.heat_physical(
                physical.extruder_index, host.config.standby_temp, False)
        except Exception as exc:
            gcmd.respond_info("openace: failed selection could not apply standby to %s: %s"
                              % (head, exc))

    def install(self):
        """Resolve the physical heater primitive, and wrap M104/M109 only if openACE owns T<n>.

        These are two different questions, and phase 3 separated them: the coordinator heats a head
        through the primitive during a tool change whether or not openACE owns the temperature commands,
        while WRAPPING M104/M109 is only meaningful when the logical aliases are openACE's. Tying the
        primitive to ownership left a printer that can select and feed unable to heat.
        """
        host = self.host
        cf = host.printer.lookup_object("configfile", None)
        settings = cf.get_status(host.reactor.monotonic()).get("settings", {}) if cf is not None else {}
        primitive, reason = host.adapter.heater_primitive(host.printer, host.gcode, settings)
        host.heater_primitive = primitive
        if not host.ownership.own:
            host.heater_routing = "unavailable"
            host.heater_routing_reason = "openACE does not own T<n>; %s" % UNROUTED_NOTE
            return
        if primitive is None:
            host.heater_routing = "unavailable"
            host.heater_routing_reason = "%s; %s" % (reason, UNROUTED_NOTE)
            logging.warning("openace: heater routing unavailable: %s", host.heater_routing_reason)
            return
        host.heater_routing_reason = reason
        host.heater_routing = "routed"
        for cmd in ("M104", "M109"):
            prev = host.gcode.register_command(cmd, None)
            if prev is None:
                continue
            host.gcode.register_command(cmd, self.make_wrapper(cmd, prev), desc="openACE-routed %s" % cmd)

    def make_wrapper(self, cmd, prev):
        host = self.host
        wait = cmd == "M109"

        def handler(gcmd):
            params = gcmd.get_command_parameters()
            if "T" not in params:
                return prev(gcmd)                       # no T: the vendor handler keeps its own behaviour
            # A T-addressed M104/M109 is a routed operation, so the order matters and is: reconcile the
            # print state, apply the guard, and only THEN resolve the destination. Resolving first would
            # read `_job_map` as it was before reconciliation - the finished print's override - and
            # heat the head that job used rather than the one this command means now.
            try:
                tool = int(params["T"])
                target = float(params.get("S", 0.0))
            except ValueError:
                raise gcmd.error("openace: %s takes numeric T and S values; got T=%r S=%r"
                                 % (cmd, params.get("T"), params.get("S")))
            if host._require_established(gcmd):
                return None    # refused and paused: the print stops here, the command does not heat
            if host._checkpoint(gcmd):     # C4: a fault latched before this heat
                return None
            try:
                action = route_temp_command(tool, target, wait, host._current_tool, host._active_head(),
                                            host._job_map, host.store.default_map,
                                            host.config.stock_temp_policy)
            except ValueError as e:
                raise gcmd.error("openace: %s" % e)
            if action.kind == "passthrough":
                return prev(gcmd)
            if action.kind == "defer":
                host._pending_temp[action.head] = action.target
                gcmd.respond_info("openace: deferred %.0fC for T%d until it is selected (head %s busy)"
                                  % (action.target, tool, action.head))
                return None
            head = host.store.topology.heads[action.head]
            # The logical tool was resolved exactly once, here. The primitive is a PHYSICAL handler, so the
            # vendor's own tool mapping is not applied a second time.
            host.heater_primitive.heat_physical(head.extruder_index, action.target, action.wait)
            # C4: heating YIELDS (M109 waits), so this is the checkpoint that matters most -- the vendor's
            # next statement after M109 is the purge. Nothing can interleave between here and it.
            host._checkpoint(gcmd)
            return None
        return handler
