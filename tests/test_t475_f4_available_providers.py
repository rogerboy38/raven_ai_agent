"""TASKS-475 second read F4: ``get_available_providers`` obeys the switch.

``api/agent_v2.get_available_providers`` is whitelisted (any logged-in
user) and decrypts the OpenAI, DeepSeek, Claude and MiniMax secrets to
answer whether each is configured. It had no ``enabled`` gate, and a stored
secret that would not decrypt made Frappe throw: a 500 and an Error Log row.

The rule:

- the switch is asked first: off, it answers like every whitelisted API
  ("switched off") and reads no settings and no secret; a switch that cannot
  be read is E.4 (one row, the bilingual answer), still with no secret read;
- switched on, a secret that will not decrypt gives no exception: that
  provider is answered as not configured and ``unreadable``, Frappe's
  "Failed to decrypt" message is taken out of the message log, and at most
  one Error Log row is written, through ``api/error_rows`` (E.4), whose ref
  is returned as ``error_ref``;
- only booleans come back: no secret leaves.

DB-free (tests/conftest.py mocks frappe). No provider is built and no
socket is opened: ``requests`` and the provider factory fail the test if
they are called.
"""

import json
from unittest.mock import MagicMock

import pytest

SECRETS = {
    "openai_api_key": "sk-openai-F4-TEST-1111",
    "deepseek_api_key": "sk-deepseek-F4-TEST-2222",
    "claude_api_key": "sk-claude-F4-TEST-3333",
    "minimax_api_key": "sk-minimax-F4-TEST-4444",
}
DECRYPT_TEXT = "Failed to decrypt key AI Agent Settings.{0}"
SETTINGS_ROW = "AI Agent Settings could not be read"


class SettingsDoc:
    """AI Agent Settings as ``frappe.get_single`` returns it, recording every
    secret read; the fields in ``broken`` fail to decrypt as Frappe's do."""

    def __init__(self, stored=tuple(SECRETS), broken=()):
        self.stored = set(stored)
        self.broken = set(broken)
        self.default_provider = "MiniMax"
        self.password_reads = []

    def get(self, fieldname, default=None):
        if fieldname in self.stored:
            return "*" * 8
        return default

    def get_password(self, fieldname, raise_exception=True):
        import frappe

        self.password_reads.append(fieldname)
        if fieldname in self.broken:
            text = DECRYPT_TEXT.format(fieldname)
            frappe.local.message_log.append(
                {"message": text, "indicator": "red", "raise_exception": 1}
            )
            raise frappe.ValidationError(text)
        return SECRETS[fieldname]


@pytest.fixture()
def fm(monkeypatch):
    import frappe
    import requests

    state = {"enabled": 1, "doc": SettingsDoc()}

    def gsv(doctype, field, *a, **kw):
        if field == "enabled":
            value = state["enabled"]
            if isinstance(value, Exception):
                raise value
            return value
        return None

    def get_single(doctype):
        state["get_single"] = state.get("get_single", 0) + 1
        return state["doc"]

    monkeypatch.setattr(
        frappe, "logger", MagicMock(return_value=MagicMock()), raising=False
    )
    monkeypatch.setattr(frappe, "log_error", MagicMock(name="log_error"), raising=False)
    monkeypatch.setattr(frappe, "get_single", get_single, raising=False)
    # TASKS-475c ruling 3: the caller holds the agent role.
    monkeypatch.setattr(
        frappe, "get_roles", MagicMock(return_value=["AI Agent User"]), raising=False
    )
    monkeypatch.setattr(frappe, "flags", MagicMock(), raising=False)
    monkeypatch.setattr(frappe.db, "get_single_value", MagicMock(side_effect=gsv))
    monkeypatch.setattr(
        frappe.local, "message_log", [{"message": "earlier note"}], raising=False
    )

    def no_call(*a, **kw):
        raise AssertionError("a request or a provider was made")

    for verb in ("get", "post", "put", "request"):
        monkeypatch.setattr(requests, verb, no_call)
    frappe._t475_f4 = state
    return frappe


@pytest.fixture()
def v2(fm, monkeypatch):
    from raven_ai_agent.api import agent_v2

    monkeypatch.setattr(agent_v2, "get_provider", MagicMock(side_effect=AssertionError))
    return agent_v2


def _rows(fm):
    return [c.kwargs for c in fm.log_error.call_args_list]


def _no_secret_in(answer):
    text = json.dumps(answer, default=str)
    for secret in SECRETS.values():
        assert secret not in text


# ------------------------------------------------------------ switched off --
class TestOffReadsNothing:
    @pytest.mark.parametrize("value", [0, "0", None])
    def test_off_answers_switched_off_and_decrypts_nothing(self, fm, v2, value):
        fm._t475_f4["enabled"] = value
        out = v2.get_available_providers()
        assert out["success"] is False and out["error"] == "AI_AGENT_DISABLED"
        assert "switched off" in out["response"] and "apagado" in out["response"]
        assert "get_single" not in fm._t475_f4, "settings were read while off"
        assert fm._t475_f4["doc"].password_reads == []
        assert _rows(fm) == []

    def test_an_unreadable_switch_is_e4_and_decrypts_nothing(self, fm, v2):
        fm._t475_f4["enabled"] = RuntimeError("db gone")
        out = v2.get_available_providers()
        assert out["error"] == "AI_SETTINGS_UNREADABLE" and out["error_ref"]
        assert "get_single" not in fm._t475_f4
        assert fm._t475_f4["doc"].password_reads == []
        rows = _rows(fm)
        assert len(rows) == 1 and rows[0]["title"] == SETTINGS_ROW
        assert out["error_ref"] in rows[0]["message"]


# ------------------------------------------------------------- switched on --
class TestOn:
    def test_on_answers_booleans_only(self, fm, v2):
        fm._t475_f4["doc"] = SettingsDoc(stored=("minimax_api_key", "claude_api_key"))
        out = v2.get_available_providers()
        configured = {k: p["configured"] for k, p in out["providers"].items()}
        assert configured == {
            "openai": False,
            "deepseek": False,
            "claude": True,
            "minimax": True,
        }
        assert out["default"] == "MiniMax"
        assert "error_ref" not in out
        assert not any("unreadable" in p for p in out["providers"].values())
        assert sorted(fm._t475_f4["doc"].password_reads) == [
            "claude_api_key",
            "minimax_api_key",
        ]
        _no_secret_in(out)
        assert _rows(fm) == []

    def test_a_secret_that_will_not_decrypt_gives_no_500_and_one_row(
        self, fm, v2, monkeypatch
    ):
        from raven_ai_agent.api import error_rows

        through = MagicMock(wraps=error_rows.log_error)
        monkeypatch.setattr(error_rows, "log_error", through)
        fm._t475_f4["doc"] = SettingsDoc(broken=("openai_api_key", "claude_api_key"))
        out = v2.get_available_providers()  # no exception
        p = out["providers"]
        assert p["openai"]["configured"] is False and p["openai"]["unreadable"]
        assert p["claude"]["configured"] is False and p["claude"]["unreadable"]
        assert p["deepseek"]["configured"] is True and "unreadable" not in p["deepseek"]
        assert p["minimax"]["configured"] is True
        rows = _rows(fm)
        assert len(rows) == 1, rows
        assert through.call_count == 1, "the row did not go through error_rows"
        assert rows[0]["title"] == SETTINGS_ROW
        assert rows[0]["message"] == (
            f"ref: {out['error_ref']}\nfield: openai_api_key\nexception: ValidationError"
        )
        assert "decrypt" not in json.dumps(rows) and "decrypt" not in json.dumps(out)
        assert fm.local.message_log == [{"message": "earlier note"}]
        _no_secret_in(out)
        _no_secret_in(rows)

    def test_settings_that_cannot_be_loaded_give_e4_not_500(self, fm, v2, monkeypatch):
        def broken(doctype):
            raise RuntimeError("cannot load")

        monkeypatch.setattr(fm, "get_single", broken)
        out = v2.get_available_providers()
        assert out["error"] == "AI_SETTINGS_UNREADABLE"
        rows = _rows(fm)
        assert len(rows) == 1 and rows[0]["title"] == SETTINGS_ROW
        assert "cannot load" not in json.dumps(rows)
