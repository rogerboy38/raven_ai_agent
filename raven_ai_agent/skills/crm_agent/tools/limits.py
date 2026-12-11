"""TASKS-501 A3 (VM3 major 3): the cap on a CRM reader's ``limit``."""

LIMIT_CAP = 100
DEFAULT_LIMIT = 20


def capped(limit, default=DEFAULT_LIMIT) -> int:
    """``limit`` as an int in 1..LIMIT_CAP; unset or not a number is
    ``default``, and so is 0 or a negative number; above the cap is the cap."""
    try:
        n = int(limit)
    except (TypeError, ValueError):
        n = default
    if n <= 0:
        n = default
    return min(n, LIMIT_CAP)
