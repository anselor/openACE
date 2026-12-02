"""Non-blocking native SD suspension, with one bounded reactor retry.

No G-code macro, mutex or serial wait belongs here. A native pause request stops subsequent
file dispatch; it does not unwind the current macro. Synchronous checkpoints own that unwind.
Only inability to establish reader suspension escalates to shutdown, never a failed park.
"""
import logging


class NativeSuspension:
    def __init__(self, host):
        self.host = host
        self.ticket = None

    def cancel(self):
        self.ticket = None

    def confirmed(self):
        """A suspension accepted for this live job, independently of formal PAUSE."""
        return self.ticket is not None and self._current(self.ticket) and self._handshake()

    def _current(self, ticket):
        return (self.ticket is ticket and self.host._job_generation == ticket["generation"]
                and self.host.job_active and not self.host.printer.is_shutdown())

    def _handshake(self):
        sd = self.host.printer.lookup_object("virtual_sdcard", None)
        active = getattr(sd, "is_active", None)
        if active is None:
            return False
        try:
            return not active() or bool(sd.must_pause_work)
        except Exception:
            return False

    def _send(self, ticket):
        if not self._current(ticket):
            return False
        pr = self.host.printer.lookup_object("pause_resume", None)
        sender = getattr(pr, "send_pause_command", None)
        try:
            if sender is None:
                ticket["detail"] = "native pause API is unavailable"
                return False
            sd = self.host.printer.lookup_object("virtual_sdcard", None)
            origin = getattr(sd, "is_cmd_from_sd", None)
            if origin is None:
                ticket["detail"] = "SD dispatch origin API is unavailable"
                return False
            if not self._handshake() and getattr(pr, "is_paused", False):
                # Clear a proven stale flag before must_pause_work hides the running-reader
                # evidence. Otherwise cmd_PAUSE later skips SAVE_GCODE_STATE and RESUME restores
                # coordinates from an earlier pause. No vendor macro is called here.
                pr.is_paused = False
            if sd.is_active() and not origin():
                # Installed WM 1.1.13 virtual_sdcard.do_pause waits on reactor.pause when called
                # between file lines. An event callback must not wait on that reader. Perform
                # the non-blocking part of that exact Klipper handshake instead: its dispatch
                # loop honours must_pause_work; pause_resume needs these flags for do_resume.
                # This is a Klipper binding detail, not a filament-unit/core operation.
                sd.must_pause_work = True
                pr.sd_paused = True
                pr.pause_command_sent = True
                return self._handshake()
            # A stale sent flag suppresses upstream's native request. Only clear it when there
            # is no suspension handshake; never dispatch CLEAR_PAUSE through the G-code mutex.
            if not self._handshake() and getattr(pr, "pause_command_sent", False):
                pr.pause_command_sent = False
            sender()
        except Exception as exc:
            ticket["detail"] = "%s: %s" % (type(exc).__name__, exc)
            logging.warning("openace: native suspension raised: %s", ticket["detail"])
        return self._handshake()

    def request(self, reason):
        host = self.host
        if not host.job_active or host.printer.is_shutdown():
            return False
        if getattr(host, "_hold", None) is not None:
            # RB-14: a start-up hold owns the pause flags. Clearing `is_paused` as stale here would
            # undo the hold's pause; the fault itself stays latched and the retry's first checkpoint
            # consumes it. The hold clears the whole suspension unit before every retry (R2-3).
            logging.info("openace: native suspension not requested during the start-up hold: %s", reason)
            hold = host._hold
            if getattr(hold, "state", None) == "retrying":
                # A fault reported while the retry moved (review 14): the hold holds again after
                # the attempt returns, even if the attempt itself succeeded.
                hold.retry_faults.append(str(reason))
            return True
        if self.ticket is not None and self._current(self.ticket):
            if self._handshake():
                return True
            if self.ticket["waiting"]:
                return False
        ticket = {"generation": host._job_generation, "reason": reason,
                  "detail": "reader remained active without a pending pause", "escalated": False,
                  "waiting": False}
        self.ticket = ticket
        if self._send(ticket):
            return True
        ticket["waiting"] = True
        def retry(eventtime):
            if not self._current(ticket):
                return
            ticket["waiting"] = False
            if self._handshake() or self._send(ticket):
                return
            if not self._current(ticket) or ticket["escalated"]:
                return
            ticket["escalated"] = True
            message = "openace: print suspension failed after one native retry (%s): %s" % (
                ticket["detail"], ticket["reason"])
            host.last_error = message
            logging.error("%s; invoking shutdown because the print cannot be suspended", message)
            host.printer.invoke_shutdown(message)
        host.reactor.register_async_callback(retry)
        return False
