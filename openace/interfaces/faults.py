"""Structured openACE faults.

Phase 1 (2026-09-23). Before this, every refusal was a bare `gcode.error` carrying only a message, and
the only way to react to one was to match its text. That is why refusals reached from the running file
ended prints: the code deciding what to do could not tell an openACE filament problem from a genuine
Klipper safety error, so it treated them alike and let both propagate.

A fault is DATA, not a message. It says what went wrong, where, and what could make it right again.
`refusal.decide()` is the only place that turns one into a g-code outcome; nothing else may re-derive
that decision, and nothing anywhere may branch on a fault's text.

What is NOT a fault: a thermal fault, an MCU shutdown, a value out of range, a vendor macro raising, or
any exception openACE did not construct. Those are the printer telling us to stop, and they must keep
propagating untouched. Wrapping one to obtain pause semantics would trade a lost print for a damaged
machine.
"""

# Categories. A category says what KIND of thing went wrong, and deliberately does not say whether the
# print may continue -- that is `retry` plus the boundary, because the same category means different
# things in different places (Codex, 2026-09-23).
FILAMENT_ABSENT = "filament_absent"          # no filament where one was required
UNIT_COMMUNICATION = "unit_communication"    # the ACE is unreachable, or its session changed
ROUTING_UNKNOWN = "routing_unknown"          # no destination resolves for the tool being addressed
MOTION_UNRESOLVED = "motion_unresolved"      # a move or stop could not be confirmed
SELECTION_FAILED = "selection_failed"        # a selection workflow reported an unsuccessful phase
INTERNAL_ERROR = "internal_error"            # an unclassified non-Klipper exception in openACE

CATEGORIES = (FILAMENT_ABSENT, UNIT_COMMUNICATION, ROUTING_UNKNOWN, MOTION_UNRESOLVED, SELECTION_FAILED, INTERNAL_ERROR)

# Retry policies. What RESUME is permitted to do, decided where the fault is RAISED, because that is the
# only place that knows whether the machine was left in a state a retry could safely repeat.
RETRY_AFTER_FIX = "after_fix"            # the operator corrects the cause, then RESUME replays
RETRY_AFTER_RECOVERY = "after_recovery"  # OPENACE_RECOVER must confirm state first; RESUME alone is unsafe
RETRY_NEVER = "never"                    # nothing to retry; the job cannot continue as written

RETRY_POLICIES = (RETRY_AFTER_FIX, RETRY_AFTER_RECOVERY, RETRY_NEVER)

#: How strict each policy is. A recovery obligation may only ever be RAISED: if a lost link is latched
#: first and unresolved motion follows, keeping the weaker policy would let a resume happen while
#: something may still be moving (Codex, 2026-09-23).
STRICTNESS = {RETRY_AFTER_FIX: 0, RETRY_AFTER_RECOVERY: 1, RETRY_NEVER: 2}


class OpenACEFault(Exception):
    """A refusal openACE itself raised, with enough structure to decide what happens to the print.

    `reason` is the operator-facing sentence. Everything else is for the code that has to choose between
    raising, pausing and unwinding, and for the message that explains the choice afterwards.
    """

    def __init__(self, category, reason, retry=RETRY_AFTER_FIX, head=None, unit=None, slot=None,
                 operation=None, session=None, job_generation=None, recovery=None):
        if category not in CATEGORIES:
            raise ValueError("unknown openACE fault category %r" % (category,))
        if retry not in RETRY_POLICIES:
            raise ValueError("unknown openACE retry policy %r" % (retry,))
        Exception.__init__(self, reason)
        self.category = category
        self.reason = reason
        self.retry = retry
        self.head = head
        self.unit = unit
        self.slot = slot
        self.operation = operation
        self.session = session
        self.job_generation = job_generation
        # The concrete thing an operator should do, when there is one worth naming beyond the reason.
        self.recovery = recovery

    def where(self):
        """The addressed location, as an operator would name it: `h1<-ace0:2`, `h1`, `ace0:2` or ''."""
        head = self.head or ""
        if self.unit is not None and self.slot is not None:
            source = "%s:%d" % (self.unit, self.slot)
            return "%s<-%s" % (head, source) if head else source
        return head

    def describe(self):
        """The full operator-facing sentence: what happened, where, and what to do about it."""
        where = self.where()
        text = "%s: %s" % (where, self.reason) if where else self.reason
        if self.recovery:
            text = "%s. %s" % (text, self.recovery)
        elif self.retry == RETRY_AFTER_RECOVERY:
            # RESUME runs the recovery itself (owner, 2026-11-28: the screen told them to "Run
            # OPENACE_RECOVER before resuming" for a pause one press of Resume cleared).
            text = "%s. Press Resume to continue (openACE checks the unit first)" % text
        return text

    def __repr__(self):
        return "OpenACEFault(%s, %r, retry=%s, at=%r)" % (self.category, self.reason, self.retry,
                                                          self.where())
