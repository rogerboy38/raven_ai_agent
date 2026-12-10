"""TASKS-475b ruling 2: the ghost fields ``minimax_cp_key`` and
``ollama_api_key`` are not read anywhere.

Neither field is in the AI Agent Settings DocType. The rule:

- ``ai_settings.load_settings`` reads, for MiniMax, only ``minimax_api_key``;
  for Ollama, no secret at all. A ghost field's value (even a ciphertext
  that would not decrypt) is neither asked for nor carried;
- ``MiniMaxProvider`` takes its key from ``minimax_api_key`` only;
- ``OllamaProvider`` reads no key: the OpenAI SDK client gets a fixed
  placeholder, never a stored value and never the environment's key;
- the reporter's GitHub token keeps its own helper
  (``bug_reporter/_token.py``).

DB-free (tests/conftest.py mocks frappe). The OpenAI SDK client of the
Ollama provider is a recorder, or a real client that is only built (no
request is made). No test opens a socket.
"""

import os
import re
from unittest.mock import ANY, MagicMock

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PKG = os.path.join(ROOT, "raven_ai_agent")
GHOSTS = ("minimax_cp_key", "ollama_api_key")
KEY = "sk-minimax-TEST-R2-1111"
CP_KEY = "sk-cp-PLANTED-R2-2222"
OLLAMA_KEY = "sk-ollama-PLANTED-R2-3333"
ENV_KEY = "sk-env-PLANTED-R2-4444"


class SettingsDoc:
    """AI Agent Settings with both ghost fields planted (a site that added
    them as custom fields), every read recorded."""

    def __init__(self, fields=None, broken=()):
        self.fields = {
            "enabled": 1,
            "default_provider": "MiniMax",
            "fallback_provider": "",
            "ollama_base_url": "http://ollama.invalid/v1",
            "minimax_api_key": "*" * 8,
            "minimax_cp_key": "*" * 8,
            "ollama_api_key": "*" * 8,
        }
        self.fields.update(fields or {})
        self.secrets = {
            "minimax_api_key": KEY,
            "minimax_cp_key": CP_KEY,
            "ollama_api_key": OLLAMA_KEY,
        }
        self.broken = set(broken)
        self.gets = []
        self.password_reads = []

    def get(self, field, default=None):
        self.gets.append(field)
        return self.fields.get(field, default)

    def get_password(self, field, raise_exception=True):
        self.password_reads.append(field)
        if field in self.broken:
            raise RuntimeError("Failed to decrypt key")
        return self.secrets[field]


class Recording(dict):
    """The settings dict a provider receives, recording every key asked."""

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.asked = []

    def get(self, key, default=None):
        self.asked.append(key)
        return super().get(key, default)

    def __getitem__(self, key):
        self.asked.append(key)
        return super().__getitem__(key)


@pytest.fixture()
def fm(monkeypatch):
    import frappe

    monkeypatch.setattr(
        frappe, "logger", MagicMock(return_value=MagicMock()), raising=False
    )
    monkeypatch.setattr(frappe, "log_error", MagicMock(name="log_error"), raising=False)
    monkeypatch.setattr(frappe, "conf", {"minimax_cp_key": CP_KEY}, raising=False)
    monkeypatch.setenv("OPENAI_API_KEY", ENV_KEY)
    return frappe


def _load(fm, doc):
    from raven_ai_agent.api import ai_settings

    fm.get_single = MagicMock(return_value=doc)
    return ai_settings.load_settings()


class TestTheLoaderReadsNoGhostField:
    def test_minimax_reads_only_its_doctype_key(self, fm):
        doc = SettingsDoc()
        out = _load(fm, doc)
        assert doc.password_reads == ["minimax_api_key"]
        assert out["minimax_api_key"] == KEY
        for g in GHOSTS:
            assert g not in doc.gets and g not in out
        assert CP_KEY not in str(out) and OLLAMA_KEY not in str(out)

    def test_ollama_reads_no_secret(self, fm):
        doc = SettingsDoc(fields={"default_provider": "Ollama"})
        out = _load(fm, doc)
        assert doc.password_reads == []
        for g in GHOSTS:
            assert g not in doc.gets and g not in out
        assert out["ollama_base_url"] == "http://ollama.invalid/v1"

    def test_minimax_with_ollama_as_fallback(self, fm):
        doc = SettingsDoc(fields={"fallback_provider": "Ollama"})
        out = _load(fm, doc)
        assert doc.password_reads == ["minimax_api_key"]
        for g in GHOSTS:
            assert g not in doc.gets and g not in out

    @pytest.mark.parametrize(
        "default", ["MiniMax", "Ollama"], ids=["minimax", "ollama"]
    )
    def test_a_broken_ghost_ciphertext_stops_nothing(self, fm, default):
        doc = SettingsDoc(fields={"default_provider": default}, broken=GHOSTS)
        out = _load(fm, doc)
        assert out["default_provider"] == default.lower()
        assert not set(GHOSTS) & set(doc.password_reads)
        assert not fm.log_error.called

    def test_the_secret_field_table_names_no_ghost(self):
        from raven_ai_agent.api import ai_settings

        named = {f for fields in ai_settings.SECRET_FIELDS.values() for f in fields}
        assert not named & set(GHOSTS)
        assert ai_settings.SECRET_FIELDS["minimax"] == ("minimax_api_key",)
        assert ai_settings.SECRET_FIELDS["ollama"] == ()
        assert not set(ai_settings.PLAIN_FIELDS) & set(GHOSTS)


class TestMiniMaxUsesItsDocTypeKeyOnly:
    def test_the_doctype_key_wins_over_a_planted_cp_key(self, fm):
        from raven_ai_agent.providers.minimax import MiniMaxProvider

        s = Recording(minimax_api_key=KEY, minimax_cp_key=CP_KEY)
        assert MiniMaxProvider(s).api_key == KEY
        assert "minimax_cp_key" not in s.asked

    def test_a_cp_key_alone_is_not_configured(self, fm):
        from raven_ai_agent.providers.minimax import MiniMaxProvider

        s = Recording(minimax_cp_key=CP_KEY)
        with pytest.raises(ValueError) as exc:
            MiniMaxProvider(s)
        assert "minimax_api_key" in str(exc.value)
        assert CP_KEY not in str(exc.value)
        assert "minimax_cp_key" not in s.asked

    def test_a_coding_plan_key_in_the_doctype_field_is_used(self, fm):
        from raven_ai_agent.providers.minimax import MiniMaxProvider

        assert (
            MiniMaxProvider({"minimax_api_key": "sk-cp-TEST-R2"}).api_key
            == "sk-cp-TEST-R2"
        )


class TestOllamaSendsNoKey:
    def test_no_key_is_read_and_the_placeholder_is_given(self, fm, monkeypatch):
        from raven_ai_agent.providers import ollama

        built = []
        monkeypatch.setattr(
            ollama, "OpenAI", lambda **kw: built.append(kw) or MagicMock()
        )
        s = Recording(
            ollama_base_url="http://ollama.invalid/v1", ollama_api_key=OLLAMA_KEY
        )
        ollama.OllamaProvider(s)
        assert built == [
            # TASKS-490 A5: max_retries=0 (api/retry.py retries)
            {
                "base_url": "http://ollama.invalid/v1",
                "api_key": ollama.NO_KEY,
                "max_retries": 0,
                "http_client": ANY,  # TASKS-490 A9: the certifi CA context
            }
        ]
        assert ollama.NO_KEY == "ollama"
        assert "ollama_api_key" not in s.asked

    def test_the_real_client_carries_the_placeholder_not_the_env_key(self, fm):
        """Built only, never called: what the SDK would send."""
        from raven_ai_agent.providers import ollama

        p = ollama.OllamaProvider(
            {
                "ollama_base_url": "http://ollama.invalid/v1",
                "ollama_api_key": OLLAMA_KEY,
            }
        )
        assert p.client.api_key == "ollama"
        assert p.client.auth_headers == {"Authorization": "Bearer ollama"}
        assert ENV_KEY not in str(p.client.auth_headers)


class TestNoProductionCodeNamesAGhostField:
    # Files that still name a ghost field without reading it: the reporter's
    # redaction list (it blanks such a key in a dict) and an unused field
    # list for the Desk (config/doctype_fields.py).
    NOT_READS = {
        os.path.join("bug_reporter", "redactor.py"),
        os.path.join("config", "doctype_fields.py"),
    }

    def test_only_the_known_non_reads_name_them(self):
        found = set()
        for dp, dn, fn in os.walk(PKG):
            dn[:] = [d for d in dn if d not in ("tests", "__pycache__")]
            for f in fn:
                if not f.endswith((".py", ".js", ".json")) or f.startswith("test_"):
                    continue
                p = os.path.join(dp, f)
                with open(p, encoding="utf-8", errors="replace") as fh:
                    text = fh.read()
                if re.search("|".join(GHOSTS), text):
                    found.add(os.path.relpath(p, PKG))
        assert found == self.NOT_READS

    def test_the_redaction_list_only_blanks(self):
        from raven_ai_agent.bug_reporter import redactor

        out = redactor.redact_dict({"minimax_cp_key": CP_KEY, "x": 1})
        assert out["minimax_cp_key"] == "<REDACTED>"


class TestTheReporterTokenKeepsItsHelper:
    def test_the_helper_is_there(self):
        from raven_ai_agent.bug_reporter import _token

        assert callable(_token.resolve_github_token)
