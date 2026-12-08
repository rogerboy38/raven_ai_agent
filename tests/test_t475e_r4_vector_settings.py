"""TASKS-475e ruling 4 (VM3 m1): vector search lets a settings failure through.

The vector search path that swallowed it: ``api/enhanced_search.py``
``EnhancedSearch.semantic_search`` (behind the whitelisted
``semantic_search_api``) built ``VectorStore()``, which loads AI Agent
Settings strictly; an ``AISettingsUnavailable`` there was caught by
``except (ImportError, Exception)`` and answered from keyword search
(``search_with_scoring``), with no row and no word to the caller.

Now: ``semantic_search`` re-raises ``AISettingsUnavailable``;
``semantic_search_api`` answers it as the app's other APIs do
(``ai_settings.unreadable_api_response``): ONE Error Log row through the
app's writer (title, field, exception class, ref) and the bilingual answer
with that ref. No keyword search, no embedding request, no SDK client.

Unchanged (not a settings failure): OpenAI not a provider in use
(``VectorStoreUnavailable``) still answers from keyword search, as before.

DB-free (tests/conftest.py mocks frappe); the OpenAI SDK client is a stub and
no test opens a socket.
"""

from unittest.mock import MagicMock

import pytest

TITLE = "AI Agent Settings could not be read"


class _SettingsDoc:
    def __init__(self, fields):
        self.fields = fields

    def get(self, fieldname, default=None):
        return self.fields.get(fieldname, default)

    def get_password(self, fieldname, raise_exception=True):
        raise AssertionError("no secret is read in this test")


@pytest.fixture()
def fs(monkeypatch):
    import frappe

    from raven_ai_agent.utils import vector_store

    state = {"settings": RuntimeError("settings unreadable")}

    def get_single(doctype):
        s = state["settings"]
        if isinstance(s, Exception):
            raise s
        return s

    sdk = MagicMock(name="OpenAI")
    monkeypatch.setattr(vector_store, "OpenAI", sdk)
    monkeypatch.setattr(
        frappe, "get_single", MagicMock(side_effect=get_single), raising=False
    )
    monkeypatch.setattr(
        frappe, "get_list", MagicMock(name="get_list", return_value=[]), raising=False
    )
    monkeypatch.setattr(
        frappe, "get_all", MagicMock(name="get_all", return_value=[]), raising=False
    )
    monkeypatch.setattr(frappe, "log_error", MagicMock(name="log_error"), raising=False)
    monkeypatch.setattr(
        frappe, "logger", MagicMock(return_value=MagicMock()), raising=False
    )
    monkeypatch.setattr(
        frappe, "get_roles", lambda *a, **k: ["AI Agent User"], raising=False
    )
    monkeypatch.setattr(frappe.db, "get_single_value", MagicMock(return_value=1))
    frappe._r4 = {"state": state, "sdk": sdk}
    return frappe


def _api():
    from raven_ai_agent.api import enhanced_search

    return enhanced_search.semantic_search_api("user-one", "what did I say", 5)


def _rows(fs):
    return [c.kwargs.get("title") for c in fs.log_error.call_args_list]


@pytest.mark.parametrize(
    "settings",
    [
        RuntimeError("settings unreadable"),
        _SettingsDoc({}),  # default_provider not set
        _SettingsDoc({"default_provider": "nobody"}),  # unknown provider
    ],
)
def test_settings_failure_is_one_row_and_the_bilingual_answer(fs, settings):
    fs._r4["state"]["settings"] = settings
    out = _api()
    assert isinstance(out, dict)
    assert out["success"] is False
    assert out["error"] == "AI_SETTINGS_UNREADABLE"
    ref = out["error_ref"]
    assert ref and f"`{ref}`" in out["response"]
    assert "could not be read" in out["response"]
    assert "No se pudo leer" in out["response"]
    assert _rows(fs) == [TITLE]
    assert f"ref: {ref}" in fs.log_error.call_args.kwargs["message"]


def test_no_keyword_search_and_no_client_on_a_settings_failure(fs):
    _api()
    fs.get_list.assert_not_called()
    fs.get_all.assert_not_called()
    fs._r4["sdk"].assert_not_called()


def test_the_method_lets_the_settings_failure_through(fs):
    from raven_ai_agent.api import ai_settings
    from raven_ai_agent.api.enhanced_search import EnhancedSearch

    with pytest.raises(ai_settings.AISettingsUnavailable):
        EnhancedSearch(user="user-one").semantic_search("what did I say", 5)
    fs.get_list.assert_not_called()
    assert _rows(fs) == []  # the API writes the row, once


def test_openai_not_in_use_still_answers_from_keyword_search(fs):
    """Not a settings failure: unchanged."""
    fs._r4["state"]["settings"] = _SettingsDoc({"default_provider": "ollama"})
    assert _api() == []
    fs.get_list.assert_called_once()
    assert fs.get_list.call_args.args[0] == "AI Memory"
    fs._r4["sdk"].assert_not_called()
    assert _rows(fs) == []


def test_switch_off_answers_before_any_settings_load(fs):
    fs.db.get_single_value.return_value = 0
    out = _api()
    assert out["error"] == "AI_AGENT_DISABLED"
    fs.get_single.assert_not_called()
    assert _rows(fs) == []
