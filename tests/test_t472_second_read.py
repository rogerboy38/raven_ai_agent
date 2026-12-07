"""TASKS-472, second read: the findings fixed after the first build.

Stubs only. Nothing here opens a socket: the GitHub token is a fake string,
`requests` is a tripwire and every provider client is a recording stub.
"""

import inspect
import sys
import types
from unittest.mock import MagicMock

import pytest

FAKE_PAT = "ghp_FAKE_TEST_TOKEN_0000"


# ---------------------------------------------------------------------------
# Finding 1: the bug reporter's GitHub token keeps its own sources
# ---------------------------------------------------------------------------


@pytest.fixture()
def clean_token_env(monkeypatch):
    import frappe

    for name in (
        "RAVEN_BUG_REPORTER_GITHUB_TOKEN",
        "GITHUB_TOKEN",
        "OPENAI_API_KEY",
        "RAVEN_OPENAI_API_KEY",
        "MINIMAX_API_KEY",
        "DEEPSEEK_API_KEY",
        "ANTHROPIC_API_KEY",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(frappe, "logger", MagicMock(return_value=MagicMock()), raising=False)
    monkeypatch.setattr(frappe, "conf", {}, raising=False)
    calls = []
    pw = types.ModuleType("frappe.utils.password")

    def get_decrypted_password(doctype, name, fieldname, raise_exception=True):
        calls.append((doctype, name, fieldname, raise_exception))
        return None

    pw.get_decrypted_password = get_decrypted_password
    monkeypatch.setitem(sys.modules, "frappe.utils.password", pw)
    return frappe, pw, calls


def _both():
    from raven_ai_agent.bug_reporter import setup
    from raven_ai_agent.bug_reporter.destinations import github

    return setup._get_token(), github._resolve_token()


class TestBugReporterToken:
    def test_env_github_token_is_returned_by_both(self, clean_token_env, monkeypatch):
        monkeypatch.setenv("GITHUB_TOKEN", FAKE_PAT)
        assert _both() == (FAKE_PAT, FAKE_PAT)

    def test_namespaced_env_wins_over_github_token(self, clean_token_env, monkeypatch):
        monkeypatch.setenv("GITHUB_TOKEN", "ghp_FAKE_generic")
        monkeypatch.setenv("RAVEN_BUG_REPORTER_GITHUB_TOKEN", FAKE_PAT)
        assert _both() == (FAKE_PAT, FAKE_PAT)

    def test_site_config_key_is_a_source(self, clean_token_env, monkeypatch):
        frappe, _, _ = clean_token_env
        monkeypatch.setattr(frappe, "conf", {"bug_reporter_github_token": FAKE_PAT}, raising=False)
        assert _both() == (FAKE_PAT, FAKE_PAT)

    def test_decrypted_field_is_the_last_source_and_never_raises(self, clean_token_env, monkeypatch):
        _, pw, calls = clean_token_env
        monkeypatch.setattr(
            pw,
            "get_decrypted_password",
            lambda d, n, f, raise_exception=True: calls.append((d, n, f, raise_exception)) or FAKE_PAT,
        )
        assert _both() == (FAKE_PAT, FAKE_PAT)
        assert calls == [("AI Agent Settings", "AI Agent Settings", "bug_reporter_github_token", False)] * 2

    def test_masked_stars_and_nothing_set_give_none(self, clean_token_env, monkeypatch):
        monkeypatch.setenv("GITHUB_TOKEN", "********")
        assert _both() == (None, None)

    def test_the_bug_reporter_does_not_use_the_provider_helper(self):
        from raven_ai_agent.bug_reporter import setup
        from raven_ai_agent.bug_reporter.destinations import github

        for fn in (setup._get_token, github._resolve_token):
            assert "providers._secrets" not in inspect.getsource(fn)


class TestProviderSecretsStayStrict:
    """E.4 is untouched: an AI provider secret comes only from the settings dict."""

    def test_resolve_secret_takes_no_env_site_config_or_db_source(self):
        from raven_ai_agent.providers._secrets import resolve_secret

        params = set(inspect.signature(resolve_secret).parameters)
        assert not params & {"env_vars", "site_config_keys", "db_doctype"}

    def test_env_and_site_config_do_not_reach_a_provider(self, clean_token_env, monkeypatch):
        frappe, pw, calls = clean_token_env
        for name in ("GITHUB_TOKEN", "OPENAI_API_KEY", "RAVEN_OPENAI_API_KEY", "MINIMAX_API_KEY"):
            monkeypatch.setenv(name, "sk-from-env")
        monkeypatch.setattr(
            frappe,
            "conf",
            {"openai_api_key": "sk-site-config", "minimax_api_key": "sk-site-config"},
            raising=False,
        )
        from raven_ai_agent.providers._secrets import resolve_secret

        for field in ("openai_api_key", "minimax_api_key", "bug_reporter_github_token"):
            assert resolve_secret({}, db_field=field, required=False) is None
            with pytest.raises(ValueError):
                resolve_secret({field: "********"}, db_field=field)
        assert resolve_secret({"openai_api_key": "sk-set"}, db_field="openai_api_key") == "sk-set"
        assert calls == []  # no quiet database read either

    def test_no_provider_module_imports_the_bug_reporter_token(self):
        import pathlib

        import raven_ai_agent.providers as providers

        for path in pathlib.Path(providers.__file__).parent.glob("*.py"):
            text = path.read_text()
            assert "bug_reporter" not in text and "resolve_github_token" not in text, path.name

