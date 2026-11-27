"""ACE 2 binding for the shared ACE runtime."""
from .profiles import ACE2, OpenReport, UnitIdentity
from .runtime import (
    ACTIVE_POLL_S, ASSIST_BUFFER, ASSIST_DEVICE_BOUNDED, ASSIST_DISABLED,
    CONFIGURATION_METHODS, DEFAULT_REQUEST_TIMEOUT_S, IDLE_POLL_S, MOTION_METHODS,
    OBSERVATION_METHODS, AceConfig, AceRuntime, _Move,
)

Ace2Config = AceConfig


class Ace2Driver(AceRuntime):
    profile = ACE2
