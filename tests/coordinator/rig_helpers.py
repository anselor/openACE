"""Small rig helpers shared by the coordinator tests (formerly in test_measure_path.py)."""


def observed_unit(unit, clock):
    """Explicit test observations, not a production estimate from commanded distance.

    Defaults describe +10mm free advance and -1mm reverse independently of requests.
    Tests replace these observations to model slip, short rollback, and bad captures: a dict with
    `decoder_mm` is the measured travel; one with `status` is the unit's verdict outright.
    """
    import copy
    unit.declare(measures_travel=True, assist_probe_travel=True)
    unit.observed_feed = {'decoder_mm': 10, 'motor_length_mm': 10, 'motor_steps': 123}
    unit.observed_reverse = {'decoder_mm': -1, 'motor_length_mm': 1, 'motor_steps': 12}
    unit.observed_assist = None

    def script(kind, slot, op, commanded):
        source = {'feeding': 'observed_feed', 'retracting': 'observed_reverse',
                  'assisting': 'observed_assist'}.get(kind)
        observation = getattr(unit, source, None) if source else None
        if isinstance(observation, list):
            observation = observation.pop(0)
        if observation is None:
            return None
        observation = copy.deepcopy(observation)
        if 'status' in observation:
            return observation
        return {'travel_mm': float(observation['decoder_mm']), 'detail': observation}
    unit.travel_script = script


def probe_rig(rig):
    """The state the adaptive probe tests start from (formerly reached through a measurement trial and
    its abort): h0 active and unknown, its inlet clear, slot 1 measured, its tube long."""
    from openace.interfaces.types import SpeedCaps
    c, p, u = rig['coord'], rig['printer'], rig['unit']
    u.declare(speeds=SpeedCaps(1, 100, 50))
    observed_unit(u, rig['clock'])
    c.loaded.mark_unknown('h0')
    p._active = 'h0'
    u.filament_reaches_head_at_mm[0] = 5
    u.filament_reaches_head_at_mm[1] = 10000
    p.set_sensor('h0', False)
    return c, p, u


def assist_ready(rig, telemetry=True, arrival=True):
    from openace.interfaces.types import ASSIST_BUFFER, AssistCaps
    c, p, u = probe_rig(rig)
    u.declare(assist=AssistCaps(kind=ASSIST_BUFFER, required_while_loading=True, rollback=True))
    # An ACE 2 pays filament out for the tip-shape pulls (rollback assist); the reverse after the
    # tip shape keeps the paired steps these fixtures model.
    pairs_unload(c)
    u.observed_assist = {'decoder_mm': 10, 'motor_length_mm': 10, 'motor_steps': 123}
    return c, p, u


def live_scope(c, head='h0', unit='ace0'):
    """A live operation scope for primitive tests (they run inside an open operation; a finished one
    issues nothing). Returns an object whose `op` is the scope id."""
    from types import SimpleNamespace
    op = 'select-live'
    if c.operation_manager.handle(op) is None:
        c.operation_manager.ensure(op, head)
        c.operation_manager.reservations.acquire(['head:%s' % head, 'printer:motion', 'unit:%s' % unit], op)
    return SimpleNamespace(op=op)


def pairs_unload(c):
    """Keep the paired-step reverse after the tip shape on every ace0 slot (the default for a unit
    with rollback assist is the assisted reverse, which the route fixtures do not model)."""
    for slot in range(4):
        c.config.unload_modes["ace0:%d" % slot] = "pairs"
