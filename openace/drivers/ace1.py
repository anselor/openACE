"""ACE 1 experimental binding for the shared ACE runtime.

ACE 1 has no project hardware validation. Its declarations and identity workflow are exercised only
against simulators and the pinned upstream emulator.
"""
from .profiles import ACE1, OpenReport, UnitIdentity
from .runtime import AceConfig, AceRuntime

Ace1Config = AceConfig


class Ace1Driver(AceRuntime):
    profile = ACE1
