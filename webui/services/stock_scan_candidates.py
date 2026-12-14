"""Candidate partitioning for capped initial stock scans."""


def split_scan_candidates(requested_codes, screened_codes, *, initial_limit=100):
    """Keep the fast initial batch bounded without dropping the remaining pool."""
    limit = max(1, int(initial_limit))
    requested = list(dict.fromkeys(
        str(code).strip() for code in requested_codes or [] if str(code).strip()
    ))
    screened = list(dict.fromkeys(
        str(code).strip() for code in screened_codes or [] if str(code).strip()
    ))
    initial = requested[:limit]
    initial_set = set(initial)
    requested_tail = requested[limit:]
    requested_set = set(requested)
    expansion = list(dict.fromkeys([
        *requested_tail,
        *(code for code in screened if code not in requested_set and code not in initial_set),
    ]))
    return initial, expansion
