"""Access granted by approved exceptions (`exceptions` source)."""

OPEN = (0, None)


def exception_rows(exceptions, as_of):
    """(subject, action, resource) -> (valid_from, valid_until) of the grant row each exception in force at
    `as_of` calls for."""
    rows = {}
    for _, exception in sorted(exceptions.items()):
        if exception["status"] != "approved" or exception["valid_from"] > as_of:
            continue
        rows[(exception["subject_id"], exception["action"], exception["resource_id"])] = OPEN
    return rows
