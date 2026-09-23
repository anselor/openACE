"""How an openACE fault becomes a g-code outcome.

Phase 1 (2026-09-23). Pure decision, no Klipper: the host supplies three observations and this returns
what to do. Keeping it here means the policy can be tested exhaustively without a printer, and means
there is exactly ONE place that decides, which was the whole problem before -- 99 raise sites each
deciding for themselves, and the ones reachable from the running file deciding wrongly.

The three observations, and why two are not enough (Codex, 2026-09-23):

  * `from_sd` -- did this command come out of the file being printed? Klipper answers this itself, via
    `virtual_sdcard.is_cmd_from_sd()`, which is true for the whole dispatch of one SD line INCLUDING
    nested macro expansion, and which upstream's own `sdcard_loop` uses for exactly this purpose.
  * `in_boundary` -- is an openACE start-macro boundary installed around this call, i.e. is there
    something that can catch a typed interruption after the macro body unwinds?
  * `running_macros` vs `protected` -- which macros are mid-execution, and did the target declare them.

Origin alone is not enough because it says a refusal came from the file, not whether the remainder of
an enclosing macro is safe to abandon. Collapsing the two into one boolean recreates the original
defect by another route: either the macro keeps running past a fault, or the print dies.
"""

# Outcomes.
RAISE = "raise"
# The operator typed it. An error message is exactly right and nothing is printing that we would harm.

PAUSE_AND_RETURN = "pause_and_return"
# A command straight out of the file, with no macro around it. Pause and return normally: the virtual
# SD card stops before its next line, and the print is resumable.

UNWIND = "unwind"
# Inside a macro the target declared and openACE wrapped. Raise the typed interruption; the boundary
# catches it once the macro body has unwound, pauses, and records the fault for RESUME.

UNWIND_UNPROTECTED = "unwind_unprotected"
# Inside a macro nobody declared, so nothing can catch the interruption and the remainder of that macro
# cannot be reasoned about. There is no good answer here. We pause and unwind anyway, accepting that
# the print ends, because a macro continuing past a filament fault is what cold-purged a nozzle on
# 2026-09-22, and a damaged hotend outlives a lost print. This case is meant to be unreachable: the
# ready-time scan warns about every macro that could produce it.


class Decision(object):
    __slots__ = ("outcome", "unprotected", "why")

    def __init__(self, outcome, unprotected=(), why=""):
        self.outcome = outcome
        self.unprotected = tuple(unprotected)
        self.why = why

    def __repr__(self):
        return "Decision(%s, unprotected=%r)" % (self.outcome, self.unprotected)


def decide(from_sd, in_boundary, running_macros=(), protected=()):
    """Choose the outcome for a fault raised here. Pure; see the module docstring for the inputs."""
    if not from_sd:
        return Decision(RAISE, why="the operator issued this command")
    running = set(running_macros or ())
    if not running:
        return Decision(PAUSE_AND_RETURN, why="a file command with no macro around it")
    unprotected = sorted(running - set(protected or ()))
    if unprotected:
        return Decision(UNWIND_UNPROTECTED, unprotected,
                        "inside undeclared macro(s) %s, whose remaining body cannot be abandoned safely"
                        % ", ".join(unprotected))
    if not in_boundary:
        # Every running macro is declared, yet no boundary is installed. The wrapper should have set one,
        # so this is an inconsistency rather than a normal path, and it is treated as the unsafe case
        # rather than assumed benign.
        return Decision(UNWIND_UNPROTECTED, sorted(running),
                        "declared macro(s) %s are running with no boundary installed"
                        % ", ".join(sorted(running)))
    return Decision(UNWIND, why="inside a declared macro with a boundary to catch the interruption")
