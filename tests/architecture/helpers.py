def operation_footprint(c, op_id):
    """The scattered representation step 2 replaces; kept test-side on purpose."""
    reservations = sorted(k for k, holder in c.operation_manager.reservations.all().items() if holder == op_id)
    submissions = sorted(k for k, known in c.operation_manager.submissions_status().items() if known[0] == op_id)
    assist = sorted((u, s) for (u, s), owner in c.operation_manager.assist_tokens_status().items() if owner == op_id)
    owners = sorted(h for h, owner in c.buffer_owners.items()
                    if owner.owner_id == op_id or owner.abort_scope == op_id)
    obligation = next((x for x in c.operation_manager.recovery_obligations()
                       if x.op_id == op_id), None)
    return {
        "head": c.operation_manager.head(op_id),
        "slots": sorted(c.operation_manager.slots(op_id)),
        "reservation_keys": reservations,
        "unresolved_units": sorted(obligation.unresolved_units if obligation else ()),
        "motion_uncertain": obligation.motion_reason if obligation else None,
        "held_after_abort": bool(obligation and obligation.held),
        "printer_submissions": submissions,
        "assist_tokens": assist,
        "quieted_head": c.operation_manager.quieted_status().get(op_id),
        "buffer_owner_heads": owners,
    }


EMPTY_FOOTPRINT = {
    "head": None,
    "slots": [],
    "reservation_keys": [],
    "unresolved_units": [],
    "motion_uncertain": None,
    "held_after_abort": False,
    "printer_submissions": [],
    "assist_tokens": [],
    "quieted_head": None,
    "buffer_owner_heads": [],
}
