"""TASKS-493 A10 (REPLY-490 point 7): small defects.

- ``batch_sync``: both functions imported ``TaskValidatorMixin``, a class
  v11.0.0 merged into ``TaskValidator``; fixed (they now reach
  ``TaskValidator._sync_so_from_quotation`` after their checks);
- the CRM agents called ``provider.complete``, a method no provider has;
  fixed: ``CRMAgentBase.llm`` asks through ``llm_call.call_llm``;
- ``find_or_create_contact`` returns a Contact it found only after the
  caller's read check;
- a refusal with no DocType no longer reads "this None";
- urllib3's ``NewConnectionError`` with no OS cause reads ``other``, not
  ``timeout`` (it is still retried).

Fake frappe (tests/conftest.py); every provider a stub. No socket.
"""

import errno
import json
from unittest.mock import MagicMock

import pytest
import requests
import urllib3


@pytest.fixture()
def roles(monkeypatch):
    from raven_ai_agent.api import agent_role

    monkeypatch.setattr(agent_role, "require_agent_role", lambda *a, **k: None)
    allowed = set()

    def may(doctype, name, ptype):
        return (doctype, name, ptype) in allowed

    monkeypatch.setattr(agent_role, "may", may)
    return allowed


class TestBatchSync:
    @pytest.fixture()
    def synced(self, monkeypatch, roles):
        import frappe

        from raven_ai_agent.agents import task_validator

        seen = []

        def sync(self, so_name, confirm=False):
            seen.append((type(self).__name__, so_name, confirm))
            return {"success": True, "message": "**2** change(s) applied"}

        monkeypatch.setattr(task_validator.TaskValidator, "_sync_so_from_quotation", sync)
        monkeypatch.setattr(frappe.db, "commit", MagicMock(), raising=False)
        roles.update({("Sales Order", "SO-1", "write"), ("Sales Order", "SO-2", "write")})
        return seen

    def test_single_sync_reaches_the_validator(self, synced):
        from raven_ai_agent.api import batch_sync

        out = batch_sync.single_sync_so("SO-1", confirm="1")
        assert out["success"] is True
        assert synced == [("TaskValidator", "SO-1", True)]

    def test_batch_sync_reaches_the_validator(self, synced):
        from raven_ai_agent.api import batch_sync

        out = batch_sync.batch_sync_so(json.dumps(["SO-1", "SO-2"]))
        assert out["success_count"] == 2 and out["fail_count"] == 0
        assert [s[1] for s in synced] == ["SO-1", "SO-2"]

    def test_the_merged_class_is_not_imported(self):
        import inspect

        from raven_ai_agent.api import batch_sync

        assert "import TaskValidatorMixin" not in inspect.getsource(batch_sync)


class TestCRMLlm:
    @pytest.fixture()
    def agent(self, monkeypatch):
        from raven_ai_agent.api import ai_settings, llm_call
        from raven_ai_agent.skills.crm_agent.agents import base

        a = base.CRMAgentBase.__new__(base.CRMAgentBase)
        a.agent_name = "lead_enricher"
        state = {"on": True, "calls": []}
        monkeypatch.setattr(ai_settings, "is_enabled", lambda: state["on"])
        monkeypatch.setattr(ai_settings, "load_settings", lambda: {"default_provider": "openai"})

        def call_llm(settings, messages, **kw):
            state["calls"].append((settings, messages, kw))
            if "fail" in state:
                raise llm_call.ProviderCallFailed("r", ["timeout"])
            return "the model text", "openai"

        monkeypatch.setattr(llm_call, "call_llm", call_llm)
        return a, state

    def test_asks_through_call_llm(self, agent):
        a, state = agent
        assert a.llm(system="sys", user="usr", temperature=0.1) == "the model text"
        [(settings, messages, kw)] = state["calls"]
        assert settings == {"default_provider": "openai"}
        assert messages == [{"role": "system", "content": "sys"}, {"role": "user", "content": "usr"}]
        assert kw["temperature"] == 0.1

    def test_off_asks_nothing(self, agent):
        a, state = agent
        state["on"] = False
        assert a.llm(system="s", user="u") == ""
        assert state["calls"] == []

    def test_a_failed_call_is_empty(self, agent):
        a, state = agent
        state["fail"] = True
        assert a.llm(system="s", user="u") == ""

    def test_unreadable_settings_one_row(self, agent, monkeypatch):
        from raven_ai_agent.api import ai_settings

        a, state = agent
        exc = ai_settings.AISettingsUnavailable("enabled", "x")
        monkeypatch.setattr(ai_settings, "is_enabled", MagicMock(side_effect=exc))
        reported = []
        monkeypatch.setattr(ai_settings, "report_settings_failure", lambda e: reported.append(e) or "ref")
        assert a.llm(system="s", user="u") == ""
        assert reported == [exc] and state["calls"] == []

    def test_no_provider_is_built_outside_the_helper(self):
        from raven_ai_agent.skills.crm_agent.agents import base

        assert not hasattr(base.CRMAgentBase, "_get_provider")


class TestFindOrCreateContact:
    @pytest.fixture()
    def fc(self, monkeypatch, roles):
        import frappe

        found = {"Contact Email": "CONT-1", "Contact Phone": "CONT-2"}

        def get_value(doctype, filters, field, *a, **k):
            return found.get(doctype)

        monkeypatch.setattr(frappe.db, "get_value", get_value, raising=False)
        created = []

        def get_doc(d, *a, **k):
            created.append(d)
            doc = MagicMock()
            doc.name = "CONT-NEW"
            return doc

        monkeypatch.setattr(frappe, "get_doc", get_doc, raising=False)
        return roles, created

    def test_a_readable_contact_is_returned(self, fc):
        from raven_ai_agent.skills.crm_agent.tools import contacts

        roles, created = fc
        roles.add(("Contact", "CONT-1", "read"))
        assert contacts.find_or_create_contact(email="contact-493-invented") == {
            "ok": True,
            "name": "CONT-1",
            "created": False,
        }
        assert created == []

    @pytest.mark.parametrize("kw", [{"email": "contact-493-invented"}, {"phone": "000"}])
    def test_an_unreadable_contact_is_refused_and_nothing_created(self, fc, kw):
        from raven_ai_agent.api import agent_role
        from raven_ai_agent.skills.crm_agent.tools import contacts

        roles, created = fc
        out = contacts.find_or_create_contact(**kw)
        assert out == {"ok": False, "error": agent_role.READ_REFUSAL.format(doctype="Contact")}
        assert "CONT" not in json.dumps(out)
        assert created == []


@pytest.mark.parametrize("doctype", [None, "", "  "])
@pytest.mark.parametrize("ptype", ["read", "write", "submit"])
def test_a_refusal_without_a_doctype(roles, doctype, ptype):
    from raven_ai_agent.api import agent_role

    text = agent_role.refusal(doctype, "REF-1", ptype)
    assert "None" not in text and "this document" in text and "este documento" in text
    assert " / " in text


def test_a_refusal_with_a_doctype_is_unchanged(roles):
    from raven_ai_agent.api import agent_role

    assert agent_role.refusal("Lead", "REF-1", "read") == agent_role.READ_REFUSAL.format(doctype="Lead")


def _new_connection(cause=None):
    try:
        try:
            if cause is not None:
                raise cause
            raise urllib3.exceptions.NewConnectionError(None, "x")
        except OSError as o:
            raise urllib3.exceptions.NewConnectionError(None, "x") from o
    except urllib3.exceptions.NewConnectionError as e:
        return e


@pytest.mark.parametrize(
    "make,word",
    [
        (lambda: _new_connection(), "other"),
        (
            lambda: requests.exceptions.ConnectionError(
                urllib3.exceptions.MaxRetryError(None, "/", reason=_new_connection())
            ),
            "other",
        ),
        (lambda: _new_connection(OSError(errno.ETIMEDOUT, "t")), "timeout"),
        (lambda: _new_connection(ConnectionRefusedError(errno.ECONNREFUSED, "r")), "refused"),
        (lambda: urllib3.exceptions.ConnectTimeoutError(), "timeout"),
        (lambda: requests.exceptions.ConnectTimeout(), "timeout"),
        (lambda: urllib3.exceptions.NameResolutionError("h", None, "r"), "dns"),
    ],
    ids=["bare", "under-requests", "etimedout", "refused", "connect-timeout", "requests-connect-timeout", "dns"],
)
def test_the_cause_word(make, word):
    from raven_ai_agent.api import retry

    exc = make()
    assert retry.classify_cause(exc) == word
    assert retry.is_retryable(exc) is True
