"""TASKS-475e ruling 7 (VM3 n6): one settings row per hour per hook kind.

The Lead (``after_insert``), Opportunity (``on_update``) and Communication
(``after_insert``) hooks ask ``ai_settings.hook_may_run(kind)`` (kinds
``lead``, ``opportunity``, ``communication``). While AI Agent Settings cannot
be read, each kind writes at most ONE Error Log row per hour per site: the
first writer sets the key ``raven_ai_agent:settings_unreadable_row:<kind>``
(site-prefixed by ``frappe.cache.make_key``) with one atomic ``SET NX EX
3600``; the saves in the same hour find it set and write nothing. The hook
still does nothing (no job, no capture) and the save goes on. If the cache
itself fails, the row is written (fail visible).

DB-free (tests/conftest.py mocks frappe); the cache is an in-memory fake with
a clock. No socket is opened, no provider is reached.
"""

import types
from unittest.mock import MagicMock

import pytest

TITLE = "AI Agent Settings could not be read"


class FakeCache:
    """Redis SET NX EX and make_key, on a dict with a settable clock."""

    def __init__(self):
        self.now = 0.0
        self.store = {}
        self.calls = []
        self.fail = None

    def make_key(self, key, user=None, shared=False):
        return f"site-db|{key}".encode()

    def set(self, name, value, ex=None, nx=False, **kw):
        self.calls.append((name, value, ex, nx))
        if self.fail:
            raise self.fail
        live = {k: v for k, v in self.store.items() if v[1] is None or v[1] > self.now}
        self.store = live
        if nx and name in self.store:
            return None
        self.store[name] = (value, self.now + ex if ex else None)
        return True


@pytest.fixture()
def fh(monkeypatch):
    import frappe

    cache = FakeCache()
    state = {"enabled": "raise"}

    def gsv(doctype, field, *a, **kw):
        if state["enabled"] == "raise":
            raise RuntimeError("settings unreadable")
        return state["enabled"]

    monkeypatch.setattr(frappe, "cache", cache, raising=False)
    monkeypatch.setattr(frappe, "log_error", MagicMock(name="log_error"), raising=False)
    monkeypatch.setattr(frappe, "enqueue", MagicMock(name="enqueue"), raising=False)
    monkeypatch.setattr(
        frappe, "logger", MagicMock(return_value=MagicMock()), raising=False
    )
    monkeypatch.setattr(frappe.db, "get_single_value", MagicMock(side_effect=gsv))
    frappe._r7 = {"cache": cache, "state": state}
    return frappe


def _rows(fh):
    return [c.kwargs.get("title") for c in fh.log_error.call_args_list]


def _lead(n=1):
    return types.SimpleNamespace(name=f"LEAD-INVENTED-{n}")


def _opp(n=1):
    return types.SimpleNamespace(name=f"OPP-INVENTED-{n}")


def _comm(n=1):
    return types.SimpleNamespace(
        name=f"COMM-INVENTED-{n}",
        communication_medium="Email",
        sent_or_received="Received",
        flags=types.SimpleNamespace(get=lambda *a, **k: None),
    )


def _save(kind, n):
    from raven_ai_agent.skills.crm_agent.agents import (
        lead_enricher,
        meeting_capturer,
        opportunity_mover,
    )

    hook = {
        "lead": (lead_enricher.on_lead_after_insert, _lead),
        "opportunity": (opportunity_mover.on_opportunity_update, _opp),
        "communication": (meeting_capturer.on_communication_after_insert, _comm),
    }[kind]
    return hook[0](hook[1](n))


KINDS = ["lead", "opportunity", "communication"]


@pytest.mark.parametrize("kind", KINDS)
def test_five_saves_one_row(fh, kind, monkeypatch):
    from raven_ai_agent.skills.crm_agent.agents import (
        meeting_capturer,
        opportunity_mover,
    )

    cap = MagicMock(name="capture")
    ev = MagicMock(name="evaluate")
    monkeypatch.setattr(meeting_capturer.MeetingCapturerAgent, "capture", cap)
    monkeypatch.setattr(opportunity_mover.OpportunityMoverAgent, "_evaluate", ev)
    for n in range(5):
        assert _save(kind, n) is None  # the save goes on
    assert _rows(fh) == [TITLE]
    fh.enqueue.assert_not_called()
    cap.assert_not_called()
    ev.assert_not_called()


@pytest.mark.parametrize("kind", KINDS)
def test_the_key_and_the_ttl(fh, kind):
    _save(kind, 1)
    [(name, value, ex, nx)] = fh._r7["cache"].calls
    assert name == f"site-db|raven_ai_agent:settings_unreadable_row:{kind}".encode()
    assert ex == 3600 and nx is True


def test_each_kind_has_its_own_hour(fh):
    for kind in KINDS:
        for n in range(3):
            _save(kind, n)
    assert _rows(fh) == [TITLE] * 3


@pytest.mark.parametrize("kind", KINDS)
def test_a_new_row_after_the_hour(fh, kind):
    cache = fh._r7["cache"]
    _save(kind, 1)
    cache.now = 3599
    _save(kind, 2)
    assert len(_rows(fh)) == 1
    cache.now = 3601
    _save(kind, 3)
    _save(kind, 4)
    assert len(_rows(fh)) == 2


@pytest.mark.parametrize("kind", KINDS)
def test_a_failing_cache_writes_the_row_every_time(fh, kind):
    fh._r7["cache"].fail = RuntimeError("redis down")
    for n in range(3):
        assert _save(kind, n) is None
    assert _rows(fh) == [TITLE] * 3


def test_no_cache_at_all_writes_the_row(fh, monkeypatch):
    import frappe

    monkeypatch.setattr(frappe, "cache", None, raising=False)
    _save("lead", 1)
    _save("lead", 2)
    assert _rows(fh) == [TITLE] * 2


def test_the_row_carries_a_ref(fh):
    _save("lead", 1)
    msg = fh.log_error.call_args.kwargs["message"]
    assert msg.startswith("ref: ") and "field: enabled" in msg


def test_switched_on_the_hook_runs_and_writes_no_row(fh):
    fh._r7["state"]["enabled"] = 1
    _save("lead", 1)
    fh.enqueue.assert_called_once()
    assert _rows(fh) == []
    assert fh._r7["cache"].calls == []


def test_switched_off_nothing_and_no_cache_touch(fh):
    fh._r7["state"]["enabled"] = 0
    for kind in KINDS:
        _save(kind, 1)
    assert _rows(fh) == []
    assert fh._r7["cache"].calls == []
    fh.enqueue.assert_not_called()


def test_the_scheduled_jobs_keep_job_may_run(fh):
    """Not hooks: the Lead enrichment job and the Opportunity scan still write
    their row per run (unchanged)."""
    from raven_ai_agent.api import ai_settings

    assert ai_settings.job_may_run() is False
    assert ai_settings.job_may_run() is False
    assert _rows(fh) == [TITLE] * 2
