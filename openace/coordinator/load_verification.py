"""Dormant typed contracts for verified loading.

Stage 1 deliberately does not connect these adapters to selection.  They make the later observation,
target-evidence and retry changes reviewable without changing today's workflow in between.
"""
from dataclasses import dataclass
import math
from typing import Optional

from ..interfaces.types import BurstWindowResult, FinishLoadReport
from .motion_executor import ActionResult, MotionResult, StopResult


VERIFY_PASSED = "passed"
VERIFY_FAILED = "failed"
VERIFY_DISABLED = "disabled"
VERIFY_UNSUPPORTED = "unsupported"
VERIFY_UNVERIFIED = "unverified"


@dataclass(frozen=True)
class LoadVerification:
    attempt: int
    attempts: int
    verdict: str
    extruded_mm: Optional[float] = None
    required_mm: Optional[float] = None
    ace_lower_bound_mm: Optional[float] = None
    sampler_verdict: Optional[str] = None
    gaps: int = 0
    reset_epochs: int = 0
    reason: str = ""

    def status(self):
        return {
            "attempt": self.attempt, "of": self.attempts, "verdict": self.verdict,
            "extruded_mm": self.extruded_mm, "required_mm": self.required_mm,
            "ace_lower_bound_mm": self.ace_lower_bound_mm,
            "sampler_verdict": self.sampler_verdict, "gaps": self.gaps,
            "reset_epochs": self.reset_epochs, "reason": self.reason,
        }


FAIL_RETRYABLE_FEED = "retryable_feed"
FAIL_SAFETY = "safety"


@dataclass(frozen=True)
class LoadFailure:
    """Typed terminal evidence; later classification must not search ``reason`` text."""
    kind: str
    stage: str
    reason: str
    motion: Optional[MotionResult] = None
    action: Optional[ActionResult] = None
    stop: Optional[StopResult] = None
    target: Optional[FinishLoadReport] = None
    sampler: Optional[BurstWindowResult] = None

    @property
    def retryable(self):
        return self.kind == FAIL_RETRYABLE_FEED


class RetryableFeedFailure(LoadFailure):
    def __init__(self, stage, reason, **evidence):
        super().__init__(FAIL_RETRYABLE_FEED, stage, reason, **evidence)


class SafetyLoadFailure(LoadFailure):
    def __init__(self, stage, reason, **evidence):
        super().__init__(FAIL_SAFETY, stage, reason, **evidence)


def finish_load_report(action):
    """Validate the target's optional extrusion evidence from the correlated action event."""
    raw = action.data.get("extrusion") if action is not None else None
    if not isinstance(raw, dict):
        return None
    value, complete, source = raw.get("extruded_mm"), raw.get("complete"), raw.get("source")
    if (isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value)
            or value < 0 or not isinstance(complete, bool) or not isinstance(source, str)):
        return None
    return FinishLoadReport(float(value), complete, source)


def classify_load_verification(attempt, attempts, fraction, target, sampler,
                               unavailable_reason=""):
    """Turn immutable target and unit evidence into the public five-way verdict."""
    if fraction == 0:
        return LoadVerification(attempt, attempts, VERIFY_DISABLED, reason="verification disabled")
    if target is None or target.extruded_mm is None or target.extruded_mm <= 0:
        return LoadVerification(attempt, attempts, VERIFY_UNSUPPORTED,
                                extruded_mm=(target.extruded_mm if target else None),
                                reason="target does not report positive completed extrusion")
    if not target.complete:
        return LoadVerification(attempt, attempts, VERIFY_UNVERIFIED,
                                extruded_mm=target.extruded_mm,
                                reason="target reports incomplete finish_load extrusion")
    required = float(fraction) * target.extruded_mm
    if sampler is None:
        verdict = VERIFY_UNSUPPORTED if unavailable_reason == "unsupported" else VERIFY_UNVERIFIED
        reason = ("unit does not support assist counter sampling" if verdict == VERIFY_UNSUPPORTED
                  else unavailable_reason or "assist counter window unavailable")
        return LoadVerification(attempt, attempts, verdict, target.extruded_mm, required, reason=reason)
    common = dict(extruded_mm=target.extruded_mm, required_mm=required,
                  ace_lower_bound_mm=sampler.decoder_lower_bound_mm,
                  sampler_verdict=sampler.verdict, gaps=sampler.gaps,
                  reset_epochs=sampler.reset_epochs)
    # Driver cancellation, expiry, reconnect and baseline failure all carry a reason. Gaps alone are
    # conservative under-counts and remain usable evidence.
    if sampler.reason:
        return LoadVerification(attempt, attempts, VERIFY_UNVERIFIED,
                                reason=sampler.reason, **common)
    if sampler.decoder_lower_bound_mm >= required:
        return LoadVerification(attempt, attempts, VERIFY_PASSED,
                                reason="ACE movement met the verification threshold", **common)
    return LoadVerification(attempt, attempts, VERIFY_FAILED,
                            reason="ACE movement was below the verification threshold", **common)
