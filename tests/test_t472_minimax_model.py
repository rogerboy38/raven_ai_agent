"""TASKS-472 E.3: the MiniMax model comes from AI Agent Settings.minimax_model.

It is used when it is in MiniMaxProvider.MODELS, else MiniMax-M3; the key prefix
no longer chooses. DB-free; httpx.Client is replaced by a recorder, so no
request leaves the process.
"""

from unittest.mock import MagicMock

import pytest

KEY_ENV = (
    "RAVEN_MINIMAX_CP_KEY",
    "MINIMAX_CP_KEY",
    "RAVEN_MINIMAX_API_KEY",
    "MINIMAX_API_KEY",
)


@pytest.fixture()
def mm(monkeypatch):
    import frappe

    frappe.logger = MagicMock(return_value=MagicMock())
    frappe.conf = {}
    for k in KEY_ENV:
        monkeypatch.delenv(k, raising=False)
    from raven_ai_agent.providers.minimax import MiniMaxProvider

    def make(key="sk-cp-test", model=None):
        return MiniMaxProvider(
            {"minimax_api_key": key, "minimax_group_id": "1", "minimax_model": model}
        )

    return make


class _Recorder:
    """Stands in for httpx.Client: records the request, answers 200."""

    sent = []

    def __init__(self, *a, **kw):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def post(self, url, headers=None, json=None):
        _Recorder.sent.append({"url": url, "json": json})
        r = MagicMock()
        r.status_code = 200
        r.json.return_value = {"choices": [{"message": {"content": "stub answer"}}]}
        return r


@pytest.mark.parametrize("configured", ["MiniMax-M3", "MiniMax-M3.1-Flash"])
def test_a_listed_model_is_used(mm, configured):
    assert mm(model=configured).default_model == configured


@pytest.mark.parametrize(
    "configured", ["MiniMax-M2.1", "MiniMax-M2", "abab6.5-chat", "gpt-4o-mini", "typo"]
)
def test_a_model_not_in_the_list_gives_m3(mm, configured):
    assert mm(model=configured).default_model == "MiniMax-M3"


@pytest.mark.parametrize("configured", [None, ""])
def test_no_model_gives_m3(mm, configured):
    assert mm(model=configured).default_model == "MiniMax-M3"


@pytest.mark.parametrize("configured", [None, "MiniMax-M3.1-Flash", "MiniMax-M2.1"])
def test_the_key_prefix_does_not_choose(mm, configured):
    assert (
        mm(key="sk-cp-abc", model=configured).default_model
        == mm(key="plainkey", model=configured).default_model
    )


def test_m3_is_in_the_list_and_is_the_default():
    from raven_ai_agent.providers.minimax import MiniMaxProvider

    assert MiniMaxProvider.DEFAULT_MODEL == "MiniMax-M3"
    assert set(MiniMaxProvider.MODELS) == {"MiniMax-M3", "MiniMax-M3.1-Flash"}


@pytest.mark.parametrize(
    "configured,expected",
    [("MiniMax-M3.1-Flash", "MiniMax-M3.1-Flash"), ("MiniMax-M2.1", "MiniMax-M3")],
)
def test_the_request_carries_the_resolved_model(mm, monkeypatch, configured, expected):
    from raven_ai_agent.providers import minimax

    _Recorder.sent = []
    monkeypatch.setattr(minimax.httpx, "Client", _Recorder)
    p = mm(key="sk-cp-abc", model=configured)
    # the agent passes model=None for every provider but OpenAI (edc23f9)
    assert (
        p.chat(messages=[{"role": "user", "content": "hi"}], model=None)
        == "stub answer"
    )
    assert _Recorder.sent[0]["json"]["model"] == expected
