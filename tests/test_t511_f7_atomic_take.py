"""TASKS-511 F7: a stored plan is consumed by one atomic operation.

``chat_guard.take`` read the plan, then deleted it, in two calls: two
confirmations of the same author in the same channel arriving together both
read it before either deleted it, and both replayed the command. Now, after
the read, one redis ``SET NX`` on a marker named after the stored entry
decides: only the first take gets the plan. Each stored plan carries its own
nonce, so a plan stored again later is a new plan.

The interleaving is forced: the second take runs inside the first one's
read, after the first has read the plan and before it goes on.

DB-free (tests/conftest.py, tests/t501_fakes.py); no network, no provider.
"""

import pytest

from t501_fakes import AUTHOR, World


@pytest.fixture()
def w(monkeypatch):
    return World(monkeypatch)


def _cg():
    from raven_ai_agent.api import chat_guard

    return chat_guard


def _store(command="submit_wo", canonical="submit wo MFG-WO-1"):
    cg = _cg()
    with cg.chat_scope(AUTHOR, "CH-1", "bot:mfg", bot=None):
        assert cg.store(command, {"wo": "MFG-WO-1"}, canonical) is True


def _interleave(w, monkeypatch):
    """The first take's read runs a whole second take right after it."""
    cg = _cg()
    real = w.cache.get_value
    second = []

    def get_value(key, *a, **k):
        value = real(key, *a, **k)
        if key.startswith("raven_chat_pending:") and not second:
            second.append(None)
            second[0] = cg.take(AUTHOR, "CH-1", "bot:mfg")
        return value

    monkeypatch.setattr(w.cache, "get_value", get_value)
    return second


def test_two_interleaved_takes_exactly_one_gets_the_plan(w, monkeypatch):
    _store()
    second = _interleave(w, monkeypatch)
    first = _cg().take(AUTHOR, "CH-1", "bot:mfg")
    got = [x for x in (first, second[0]) if x]
    assert len(got) == 1
    assert got[0]["canonical"] == "submit wo MFG-WO-1"


def test_a_take_after_a_take_finds_nothing(w):
    _store()
    assert _cg().take(AUTHOR, "CH-1", "bot:mfg") is not None
    assert _cg().take(AUTHOR, "CH-1", "bot:mfg") is None


def test_the_winner_deletes_the_plan(w):
    """Mutant F7.4: the plan does not linger after it was taken."""
    _store()
    assert _cg().take(AUTHOR, "CH-1", "bot:mfg") is not None
    assert not [k for k in w.cache.data if k.startswith("raven_chat_pending:")]


def test_the_same_command_stored_again_is_a_new_plan(w, monkeypatch):
    import time

    monkeypatch.setattr(time, "time", lambda: 1_000_000.0)  # same expiry both times
    _store()
    assert _cg().take(AUTHOR, "CH-1", "bot:mfg") is not None
    _store()
    assert _cg().take(AUTHOR, "CH-1", "bot:mfg") is not None


def test_the_loser_leaves_a_newer_plan_in_place(w, monkeypatch):
    """A take that lost does not delete what is stored now."""
    cg = _cg()
    _store()
    real = w.cache.get_value
    seen = []

    def get_value(key, *a, **k):
        value = real(key, *a, **k)
        if key.startswith("raven_chat_pending:") and not seen:
            seen.append(cg.take(AUTHOR, "CH-1", "bot:mfg"))  # the winner
            _store(canonical="submit wo MFG-WO-2")  # the author's next plan
        return value

    monkeypatch.setattr(w.cache, "get_value", get_value)
    assert cg.take(AUTHOR, "CH-1", "bot:mfg") is None  # the loser
    monkeypatch.setattr(w.cache, "get_value", real)
    assert cg.take(AUTHOR, "CH-1", "bot:mfg")["canonical"] == "submit wo MFG-WO-2"


def test_a_marker_that_cannot_be_set_gives_nothing_and_drops_the_plan(w, monkeypatch):
    _store()

    def broken(*a, **k):
        raise ConnectionError("redis down")

    monkeypatch.setattr(w.cache, "set", broken)
    assert _cg().take(AUTHOR, "CH-1", "bot:mfg") is None
    assert not [k for k in w.cache.data if k.startswith("raven_chat_pending:")]


def test_the_marker_is_set_nx_with_the_plan_expiry(w, monkeypatch):
    calls = []
    real = w.cache.set

    def spy(name, value, ex=None, nx=False, *a, **k):
        calls.append((name, ex, nx))
        return real(name, value, ex=ex, nx=nx)

    monkeypatch.setattr(w.cache, "set", spy)
    _store()
    _cg().take(AUTHOR, "CH-1", "bot:mfg")
    [(name, ex, nx)] = calls
    assert nx is True and ex == _cg().PENDING_TTL
    assert name.startswith("site|raven_chat_taken:")
