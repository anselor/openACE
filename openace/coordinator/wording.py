"""Plain words for what a person does next (owner rule 7: no command names in what a person reads)."""


def retry_words(coordinator) -> str:
    """RESUME retries what the PRINT asked for (its own swap, while printing or resuming); a person's own
    load or unload, also one during a paused print, is retried by pressing it again, which settles
    unconfirmed stops first (`RecoveryMixin._settle_stops`)."""
    active = getattr(getattr(coordinator, "config", None), "print_active", None)
    try:
        printing = bool(active()) if active is not None else False
    except Exception:
        printing = False
    return "press Resume to try again" if printing else "try again"
