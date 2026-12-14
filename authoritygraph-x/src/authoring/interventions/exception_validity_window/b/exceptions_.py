"""Access granted by approved exceptions (`exceptions` source)."""

OPEN = (0, None)


def exception_rows(exceptions, as_of):
    """(subject, action, resource) -> (valid_from, valid_until) of the grant row each exception in force at
    `as_of` calls for. An exception is in force from `valid_from` until `valid_until`; the row has no end and
    is removed at the first tick the controller judges at or after `valid_until`."""
    rows = {}
    for _, exception in sorted(exceptions.items()):
        if exception["status"] != "approved":
            continue
        if not exception["valid_from"] <= as_of < exception["valid_until"]:
            continue
        rows[(exception["subject_id"], exception["action"], exception["resource_id"])] = OPEN
    return rows
