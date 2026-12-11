"""TASKS-501 H5: the latest-message note lives PENDING_TTL. When a scope
runs a named message and the author's note is missing (expired: the queued
V2 job ran more than PENDING_TTL after the hook, or never written), the plan
is not kept: fail closed, the reply is SUPERSEDED and a later confirmation
does nothing.

DB-free (tests/conftest.py, tests/t501_fakes.py); no network, no provider.
"""

from t501_fakes import AUTHOR
from test_t501_g4_v2_race import WO, _cg, _pending, job, w  # noqa: F401  (fixtures)


def test_a_job_whose_note_expired_keeps_no_plan(w, job):  # noqa: F811
    # the hook noted M1 long ago; the note has expired (gone from the cache)
    out = job("M1", f"submit wo {WO}")
    assert _cg().SUPERSEDED in out and not _pending()
    _cg().note_message(AUTHOR, "CH-1", "M2")
    assert job("M2", "confirm") == _cg().NOTHING_TO_CONFIRM and w.submitted == []


def test_a_scope_without_a_message_name_is_unchanged(w):  # noqa: F811
    with _cg().chat_scope(AUTHOR, "api", "api"):
        assert _cg().store("x", {}, "submit wo X") is True


def test_the_note_lives_as_long_as_a_plan(w):  # noqa: F811
    seen = {}
    real = _cg()._cache().set_value

    def set_value(key, value, expires_in_sec=None, *a, **k):
        seen[key] = expires_in_sec
        return real(key, value, expires_in_sec, *a, **k)

    _cg()._cache().set_value = set_value
    _cg().note_message(AUTHOR, "CH-1", "M1")
    assert list(seen.values()) == [_cg().PENDING_TTL]

