"""Single-flight, correlated sampling of burst-local assist counters."""
import logging
import math
from dataclasses import dataclass, field

from ..interfaces.types import (BURST_ACTIVITY, BURST_NO_OBSERVATION, BURST_VERIFIED,
                                BurstCounterSample, BurstWindowResult, OpResult, UNSUPPORTED)


@dataclass
class _Window:
    slot: int
    assist_op_id: str
    window_id: str
    direction: str
    interval_s: float
    session: int
    device: str
    opened_at: float
    on_ready: object
    samples: list = field(default_factory=list)
    previous: object = None
    decoder_lb: float = 0.0
    length_lb: float = 0.0
    steps_lb: float = 0.0
    resets: int = 0
    gaps: int = 0
    next_due: float = 0.0
    ready: bool = False
    baseline_at: object = None
    suspended: bool = False
    closing: bool = False
    preclose_read: object = None
    settle_deadline: float = 0.0
    required_mm: float = 0.0
    on_done: object = None
    unchanged: int = 0
    still_since: float = 0.0     # received_at of the last sample that showed movement (or the pre-close one)
    reason: str = ""


class BurstSamplingMixin:
    def _init_burst_sampling(self):
        self._burst_windows = {}
        self._burst_read = None                 # (window_id, requested_at)

    def begin_assist_window(self, slot, assist_op_id, window_id, direction, interval_s, on_ready):
        caps = self.capabilities().counter_sampling
        if not caps.assist_bursts:
            return OpResult(False, window_id, UNSUPPORTED)
        if direction not in ("feed", "rollback"):
            return OpResult(False, window_id, "direction must be feed or rollback")
        if (isinstance(interval_s, bool) or not isinstance(interval_s, (int, float))
                or not math.isfinite(interval_s)
                or not caps.min_interval_s <= float(interval_s) <= caps.max_interval_s):
            return OpResult(False, window_id, "sampling interval must be %.3g..%.3g seconds"
                            % (caps.min_interval_s, caps.max_interval_s))
        if window_id in self._burst_windows or self._burst_windows:
            return OpResult(False, window_id, "another assist counter window is active")
        move = self._moves.get(slot)
        snap = self.snapshot()
        device = snap.device.key if snap.device is not None else ""
        if (not snap.connected or move is None or move.kind != "assisting"
                or move.op_id != assist_op_id or move.direction != direction):
            return OpResult(False, window_id, "the correlated assist owner is not active")
        window = _Window(slot, assist_op_id, window_id, direction, float(interval_s),
                         snap.session, device, self._now(), on_ready)
        self._burst_windows[window_id] = window
        self._burst_sample(window, baseline=True)
        self.activity_callback()
        return OpResult(True, window_id)

    def finish_assist_window(self, window_id, settle_s, required_mm, on_done):
        window = self._burst_windows.get(window_id)
        if window is None:
            return OpResult(False, window_id, "assist counter window is not active")
        caps = self.capabilities().counter_sampling
        values = (settle_s, required_mm)
        if any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or v < 0
               for v in values):
            return OpResult(False, window_id, "settle and required distance must be finite and nonnegative")
        window.closing = True
        window.preclose_read = self._burst_read
        window.suspended = False               # one final post-stop sample is permitted
        window.settle_deadline = self._now() + min(float(settle_s), caps.max_interval_s)
        window.required_mm = float(required_mm)
        window.on_done = on_done
        window.unchanged = 0
        # REL-04 F5: the counters must have held still for a TIME, not only for two samples. Replies now
        # arrive as soon as the unit sends them, so two samples come sooner than when each waited out
        # the read timeout; an early close under-counts the tail of the move.
        window.still_since = window.samples[-1].received_at if window.samples else self._now()
        window.next_due = self._now()
        self._service_burst_sampling()
        self.activity_callback()
        return OpResult(True, window_id)

    def cancel_assist_window(self, window_id, reason):
        window = self._burst_windows.pop(window_id, None)
        if window is None:
            return
        if self._burst_read and self._burst_read[0] == window_id:
            cancelled = self.session.cancel_operation(window_id, reason=reason or "cancelled")
            if cancelled:
                self._burst_read = None
        window.reason = reason or "cancelled"
        if not window.ready:
            self._call(window.on_ready, False, window.reason)
        if window.on_done is not None:
            self._call(window.on_done, self._burst_result(window))

    def _cancel_all_burst_windows(self, reason):
        for window_id in list(self._burst_windows):
            self.cancel_assist_window(window_id, reason)

    def _suspend_burst_slot(self, slot):
        for window in self._burst_windows.values():
            if window.slot != slot:
                continue
            window.suspended = True
            if self._burst_read and self._burst_read[0] == window.window_id:
                cancelled = self.session.cancel_operation(window.window_id,
                                                          reason="superseded_by_stop")
                if cancelled:
                    self._burst_read = None

    def _service_burst_sampling(self):
        if self._burst_read is not None:
            return
        now = self._now()
        for window in list(self._burst_windows.values()):
            if now - window.opened_at > self.capabilities().counter_sampling.max_window_s:
                self.cancel_assist_window(window.window_id,
                                          window.reason or "sampling window exceeded its bound")
                continue
            if window.closing:
                if window.next_due <= now:
                    self._burst_sample(window)
                return
            if not window.suspended and window.ready and window.next_due <= now:
                self._burst_sample(window)
                return

    def _burst_sample(self, window, baseline=False):
        if self._burst_read is not None:
            return
        requested = self._now()
        self._burst_read = (window.window_id, requested)

        def finish(result):
            # A stop may cancel this read and permit the one final post-stop sample before the
            # cancelled callback is delivered.  Only the request that is STILL current may mutate
            # the window; otherwise the stale cancellation could close the window ahead of its final
            # sample and turn useful evidence into an artificial gap.
            if self._burst_read != (window.window_id, requested):
                return
            self._burst_read = None
            live = self._burst_windows.get(window.window_id)
            if live is not window:
                return
            sample = self._decode_burst_sample(window, requested, result)
            window.samples.append(sample)
            if baseline:
                if sample.valid:
                    directed = self._directed(window, sample)
                    if any(value < 0 for value in directed):
                        sample = BurstCounterSample(
                            sample.requested_at, sample.received_at, sample.steps, sample.length,
                            sample.decoder, False, "wrong counter direction")
                        window.samples[-1] = sample
                if sample.valid:
                    window.previous = directed
                    window.ready = True
                    window.baseline_at = sample.received_at
                    window.next_due = self._now() + window.interval_s
                    self._call(window.on_ready, True, "")
                else:
                    window.gaps += 1
                    window.reason = "baseline unavailable: " + sample.reason
                    window.suspended = True
                    self._call(window.on_ready, False, window.reason)
                return
            self._accumulate(window, sample)
            window.next_due = self._now() + window.interval_s
            if window.closing and window.preclose_read == (window.window_id, requested):
                # This read was already committed when the stop tried to cancel it.  It is useful
                # diagnostics, but it is not the required post-stop final sample.
                window.preclose_read = None
                window.next_due = self._now()
                self._service_burst_sampling()
                return
            still = window.unchanged >= 2 and self._now() - window.still_since >= 2 * window.interval_s
            if window.closing and (self._now() >= window.settle_deadline or still):
                self._burst_windows.pop(window.window_id, None)
                self._call(window.on_done, self._burst_result(window))

        accepted = self.session.send("get_feed_info", {}, self.config.request_timeout_s, finish,
                                     op_id=window.window_id, parent_op=window.window_id)
        if not accepted.ok:
            finish(None)

    def _decode_burst_sample(self, window, requested, result):
        received = self._now()
        reason = ""
        row = None
        snap = self.snapshot()
        device = snap.device.key if snap.device is not None else ""
        if not snap.connected or snap.session != window.session:
            reason = "assist counter window belongs to another session"
        elif device != window.device:
            reason = "assist counter window belongs to another device"
        elif (not window.closing and
              (self._moves.get(window.slot) is None
               or self._moves[window.slot].kind != "assisting"
               or self._moves[window.slot].op_id != window.assist_op_id
               or self._moves[window.slot].direction != window.direction)):
            reason = "assist counter window owner changed"
        elif result is None or not result.ok:
            reason = getattr(result, "error", None) or "counter read failed"
        elif result.session != window.session:
            reason = "counter response belongs to another session"
        else:
            payload = result.response.result if result.response is not None else None
            rows = payload.get("feed_info") if isinstance(payload, dict) else None
            row = rows[window.slot] if isinstance(rows, list) and len(rows) > window.slot else None
            if not isinstance(row, dict):
                reason = "slot counter row unavailable"
        values = []
        if not reason:
            flags = row.get("fields_valid", {})
            for name in ("steps", "length", "decoder"):
                value = row.get(name)
                if (isinstance(value, bool) or not isinstance(value, (int, float))
                        or not math.isfinite(value) or flags.get(name) is not True):
                    reason = "invalid %s counter" % name
                    break
                values.append(float(value))
            if row.get("padded") or row.get("valid") is not True:
                reason = row.get("reason") or "invalid counter row"
        return BurstCounterSample(requested, received,
                                  values[0] if len(values) == 3 else None,
                                  values[1] if len(values) == 3 else None,
                                  values[2] if len(values) == 3 else None,
                                  not reason, reason)

    @staticmethod
    def _directed(window, sample):
        decoder = sample.decoder if window.direction == "feed" else -sample.decoder
        return sample.steps, sample.length, decoder

    def _accumulate(self, window, sample):
        if not sample.valid:
            window.gaps += 1
            window.unchanged = 0
            return
        steps, length, decoder = self._directed(window, sample)
        if steps < 0 or length < 0 or decoder < 0:
            window.gaps += 1
            window.unchanged = 0
            window.samples[-1] = BurstCounterSample(
                sample.requested_at, sample.received_at, sample.steps, sample.length, sample.decoder,
                False, "wrong counter direction")
            window.previous = None
            return
        if window.previous is None:
            window.previous = (steps, length, decoder)
            window.gaps += 1
            return
        ps, pl, pd = window.previous
        reset = decoder < pd and length < pl and steps < ps
        ambiguous = decoder < pd and not reset
        if reset:
            ds, dl, dd = steps, length, decoder
            window.resets += 1
        elif ambiguous:
            ds = dl = dd = 0.0
            window.gaps += 1
        else:
            ds, dl, dd = max(0.0, steps - ps), max(0.0, length - pl), max(0.0, decoder - pd)
        window.steps_lb += ds
        window.length_lb += dl
        window.decoder_lb += dd
        window.unchanged = window.unchanged + 1 if ds == dl == dd == 0 else 0
        if window.unchanged == 0:
            window.still_since = sample.received_at          # it moved (or a reset said it may have)
        window.previous = (steps, length, decoder)
        if reset or ambiguous:
            window.samples[-1] = BurstCounterSample(
                sample.requested_at, sample.received_at, sample.steps, sample.length, sample.decoder,
                sample.valid, sample.reason, reset, ambiguous)

    def _burst_result(self, window):
        if window.gaps == 0 and window.decoder_lb > 0 and window.decoder_lb >= window.required_mm:
            verdict = BURST_VERIFIED
        elif window.decoder_lb > 0:
            verdict = BURST_ACTIVITY
        else:
            verdict = BURST_NO_OBSERVATION
        intervals = [later.received_at - earlier.received_at
                     for earlier, later in zip(window.samples, window.samples[1:])
                     if later.received_at >= earlier.received_at]
        return BurstWindowResult(
            self.unit_id, window.device, window.session, window.slot, window.assist_op_id,
            window.window_id, window.direction, window.opened_at, self._now(), window.interval_s,
            window.required_mm, window.decoder_lb, window.length_lb, window.steps_lb, verdict,
            tuple(window.samples), window.resets, window.gaps, window.reason,
            window.baseline_at, (sum(intervals) / len(intervals) if intervals else None))

    @staticmethod
    def _call(callback, *args):
        if callback is None:
            return
        try:
            callback(*args)
        except Exception:
            logging.exception("openace: burst counter callback failed")
