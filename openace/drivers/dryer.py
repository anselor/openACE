"""Protected, non-rotating dryer commands and observational status.

ACE2 firmware bounds are documented in ace-hardware.md and the reversing
project's 07-subsystems-and-safety §1. The 24-hour limit is openACE policy,
not a firmware promise. No raw PTC, fan or spool-motion commands are exposed.
"""
from copy import deepcopy
import math
from ..interfaces.types import OpResult, UNSUPPORTED


DRYER_FRESH_S = 15.0


class DryerControl:
    def __init__(self, runtime):
        self.runtime = runtime
        self.sample = None
        self.pending_start = None
        self.pending_session = None

    def status(self):
        r = self.runtime
        limits = r.profile.dryer_limits
        connected = r.snapshot().connected
        result = dict(unit=r.unit_id, session=r.session.session,
                      supported=limits is not None, connected=connected,
                      limits=(dict(minimum_c=limits[0], maximum_c=limits[1],
                                   maximum_minutes=limits[2]) if limits else None),
                      state='unknown', temperature_c=None, humidity_percent=None,
                      target_c=None, remaining_minutes=None, duration_minutes=None,
                      sample_age_s=None, abnormal=False,
                      # DRY-01: whether this unit reports its box humidity, and what hardware run H1
                      # established about that reading (None until H1 has passed).
                      humidity_supported=bool(getattr(r.profile, 'dryer_humidity', False)),
                      humidity_reading=self._reading(r.profile))
        if self.sample is not None:
            session, observed_at, values = self.sample
            if session == r.session.session:
                age = max(0., r._now() - observed_at)
                result['sample_age_s'] = age
                if connected and age <= DRYER_FRESH_S:
                    result.update(deepcopy(values))
        return result

    @staticmethod
    def _reading(profile):
        reading = getattr(profile, 'humidity_reading', None)
        if reading is None:
            return None
        return dict(source=reading.source, resolution_rh=reading.resolution_rh,
                    min_samples=reading.min_samples,
                    resolution_c=getattr(reading, 'resolution_c', 1.0))

    def observe(self, raw):
        r = self.runtime
        if not isinstance(raw, dict):
            return
        dryer = raw.get('dryer_status')
        # The unit's status reply is protobuf: a field at its zero value is left out, and "stop" IS
        # zero. So a dryer that is off arrives as a submessage without a status field, or as no
        # submessage at all, and reading that as "unknown" showed "Dryer ?" on the screen whenever the
        # dryer was simply off (owner, 2026-11-27). A reply that decoded says the dryer is stopped;
        # only a submessage that failed to decode is unknown (the decoder marks it so).
        reported = isinstance(dryer, dict)
        values = dict(state='unknown', target_c=None, remaining_minutes=None,
                      duration_minutes=None, temperature_c=None, humidity_percent=None, abnormal=False)
        def number(value):
            return value if type(value) in (int, float) and math.isfinite(value) else None
        if reported:
            state = dryer.get('status')
            if state in ('stop','starting','keeping','stopping','ptc_error','ntc_error'):
                values['state'] = state
            else:
                # A dryer status that is present but not a state openACE knows (undecodable, or an
                # enum outside the known set): not normal, so no humidity plan may run (DRY-01 §1.10).
                values['abnormal'] = True
            for key, source in (('target_c','target_temp'), ('remaining_minutes','remain_time'),
                                ('duration_minutes','duration')):
                values[key] = number(dryer.get(source))
                if key in ('remaining_minutes', 'duration_minutes') and values[key] is not None:
                    values[key] /= 60.0
        for key, source in (('temperature_c','temp'), ('humidity_percent','humidity')):
            if raw.get(source + '_reported') is True:
                values[key] = number(raw.get(source))
        self.sample = r.session.session, r._now(), values

    def set(self, temperature_c, duration_minutes, on_done):
        r = self.runtime
        limits = r.profile.dryer_limits
        if limits is None:
            return OpResult(False, '', UNSUPPORTED)
        if not r.snapshot().connected:
            return OpResult(False, '', 'unit disconnected')
        stopping = (type(temperature_c) is int and type(duration_minutes) is int
                    and temperature_c == duration_minutes == 0)
        if not stopping and (type(temperature_c) is not int or type(duration_minutes) is not int
                or not limits[0] <= temperature_c <= limits[1]
                or not 1 <= duration_minutes <= limits[2]):
            return OpResult(False, '', 'drying requires integer %d..%d C and 1..%d minutes' % limits)
        if self.pending_session != r.session.session:
            self.pending_start = None
        if not stopping and (self.pending_start is not None or self.status()['state'] in
                             ('starting','keeping','stopping','ptc_error','ntc_error')):
            return OpResult(False, '', 'dryer is active, faulted, or a start is pending; stop and inspect status first')
        session = r.session.session
        ticket = object()
        completed = False
        if stopping:
            self.pending_start = None
        else:
            self.pending_start = ticket
            self.pending_session = session

        def current():
            return r.snapshot().connected and r.session.session == session

        def finish(state, reason=''):
            nonlocal completed
            if completed:
                return
            completed = True
            if self.pending_start is ticket:
                self.pending_start = None
            on_done(dict(state=state, session=session, reason=reason))

        def acknowledged(result):
            ok = current() and result.ok and getattr(result, 'session', session) == session
            finish('acknowledged' if ok else 'unknown',
                   '' if ok else (result.error or ('unit session changed' if not current() else 'dryer command was not acknowledged')))

        def start_after_read(result):
            if not current() or self.pending_start is not ticket:
                finish('unknown', 'unit session changed or start was superseded by stop')
                return
            if not result.ok or getattr(result,'session',session) != session:
                finish('unknown', result.error or 'status session changed')
                return
            raw = result.response.result
            self.observe(raw)
            status = self.status()
            # Firmware omits the entire dry submessage in its idle branch.
            # That admits a NEW cycle, but is still not a physical heater-off
            # measurement. A present but undecodable submessage admits nothing.
            idle = (isinstance(raw,dict) and raw.get('dryer_status_present') is False
                    or status['state'] == 'stop')
            if not idle or status['temperature_c'] is None:
                finish('refused', 'dryer is active, faulted, or its current status is incomplete')
                return
            submitted = r.session.send('drying', dict(temp=temperature_c,
                duration=duration_minutes, auto_roll=False), r.config.request_timeout_s, acknowledged)
            if not submitted.ok:
                finish('refused', submitted.error)

        method = 'drying_stop' if stopping else 'get_status'
        submitted = r.session.send(method, {}, r.config.request_timeout_s,
                                   acknowledged if stopping else start_after_read)
        if not submitted.ok and self.pending_start is ticket:
            self.pending_start = None
        return OpResult(submitted.ok, '', '' if submitted.ok else submitted.error)
