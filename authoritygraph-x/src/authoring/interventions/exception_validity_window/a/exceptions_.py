"""Access granted by approved exceptions (`exceptions` source)."""

OPEN = (0, None)


def exception_rows(exceptions, as_of):
    """(subject, action, resource) -> (valid_from, valid_until) of the grant row each exception in force at
    `as_of` calls for. Once `as_of` has reached an exception's `valid_until`, its row carries that end and so
    allows nothing any more; before that the row has no end, because a later version may still move it."""
    rows = {}
    for _, exception in sorted(exceptions.items()):
        if exception["status"] != "approved" or exception["valid_from"] > as_of:
            continue
        key = (exception["subject_id"], exception["action"], exception["resource_id"])
        interval = OPEN if as_of < exception["valid_until"] else (0, exception["valid_until"])
        held = rows.get(key)
        if held is None or (held[1] is not None and (interval[1] is None or interval[1] > held[1])):
            rows[key] = interval
    return rows
