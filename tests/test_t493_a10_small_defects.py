"""TASKS-493 A10 (REPLY-490 point 7): small defects.

- ``batch_sync``: both functions imported ``TaskValidatorMixin``, a class
  v11.0.0 merged into ``TaskValidator``; fixed (they now reach
  ``TaskValidator._sync_so_from_quotation`` after their checks);
- the CRM agents called ``provider.complete``, a method no provider has;
  that path is removed and (TASKS-493 R1) ``CRMAgentBase.llm`` asks no
  provider at all: the agents read documents with no permission check;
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
    """TASKS-493 R1: the CRM sub-agents read documents with no permission
    check, so ``llm()`` asks no provider at all, switch on or off."""

    @pytest.fixture()
    def agent(self, monkeypatch):
        import raven_ai_agent.providers as providers
        from raven_ai_agent.api import ai_settings, llm_call
        from raven_ai_agent.skills.crm_agent.agents import base

        a = base.CRMAgentBase.__new__(base.CRMAgentBase)
        a.agent_name = "lead_enricher"
        state = {"on": True, "asked": []}
        monkeypatch.setattr(ai_settings, "is_enabled", lambda: state["on"])
        monkeypatch.setattr(ai_settings, "load_settings", lambda: {"default_provider": "openai"})

        def spy(what):
            def asked(*a, **k):
                state["asked"].append(what)
                return "the model text", "openai"

            return asked

        monkeypatch.setattr(llm_call, "call_llm", spy("call_llm"))
        monkeypatch.setattr(providers, "get_provider", spy("get_provider"))
        monkeypatch.setattr(requests.Session, "request", spy("requests"))
        return a, state

    @pytest.mark.parametrize("on", [True, False])
    def test_no_provider_is_asked(self, agent, on):
        a, state = agent
        state["on"] = on
        assert a.llm(system="sys", user="usr", temperature=0.1) == ""
        assert state["asked"] == []

    @pytest.mark.parametrize("on", [True, False])
    def test_no_settings_are_read(self, agent, monkeypatch, on):
        from raven_ai_agent.api import ai_settings

        a, state = agent
        state["on"] = on
        boom = MagicMock(side_effect=AssertionError("settings read"))
        monkeypatch.setattr(ai_settings, "load_settings", boom)
        assert a.llm(system="s", user="u") == ""
        assert boom.call_count == 0

    @pytest.mark.parametrize("mod", ["deal_coach", "follow_up_writer", "lead_enricher"])
    def test_the_sub_agents_use_the_base_llm(self, mod):
        import importlib
        import inspect

        from raven_ai_agent.skills.crm_agent.agents import base

        m = importlib.import_module(f"raven_ai_agent.skills.crm_agent.agents.{mod}")
        subs = [
            c for _, c in inspect.getmembers(m, inspect.isclass)
            if issubclass(c, base.CRMAgentBase) and c is not base.CRMAgentBase
        ]
        assert subs
        for c in subs:
            assert c.llm is base.CRMAgentBase.llm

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
        from raven_ai_agent.api import ai_settings

        # TASKS-501 A3: the CRM switches on
        monkeypatch.setattr(ai_settings, "crm_switched_off", lambda: None)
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
