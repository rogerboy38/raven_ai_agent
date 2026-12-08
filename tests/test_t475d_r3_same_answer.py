"""TASKS-475d ruling 3: a missing document and a refused one give the same
answer.

Frappe's ``has_permission(doctype, ptype, doc=name)`` loads the document;
for a missing one, ``Document.load_from_db`` calls ``frappe.throw(
"<DocType> <name> not found", DoesNotExistError)``, and the throw first
queues that sentence in ``frappe.local.message_log``, which reaches the
caller as ``_server_messages``. The helpers take it out again
(``agent_role.may``), so the 403 a caller gets for a missing document is
byte-for-byte the 403 for a document they may not see: same HTTP status,
same sentence, same ``exc_type``, same ``exception`` line, same
``_server_messages``.

The fake below does what Frappe does on those two paths (throw = queue the
message, then raise) and builds the response body as
``frappe.utils.response.report_error`` does for API v1 (``exc_type``,
``exception``, ``_server_messages``). DB-free; nothing reaches a network.
"""

import json
import types
from unittest.mock import MagicMock

import pytest

EXISTING = {
    ("Sales Order", "SO-1"),
    ("Sales Order", "SO-HIDDEN"),
    ("File", "FILE-1"),
    ("File", "FILE-HIDDEN"),
}
ALLOWED = {("Sales Order", "SO-1"), ("File", "FILE-1")}


@pytest.fixture()
def fl(monkeypatch):
    """Frappe's throw / msgprint / has_permission, faithfully enough."""
    import frappe

    local = types.SimpleNamespace(message_log=[])
    monkeypatch.setattr(frappe, "local", local, raising=False)

    def msgprint(msg, title=None, indicator=None, **kw):
        local.message_log.append(
            json.dumps({"message": msg, "title": title, "indicator": indicator})
        )

    def throw(msg, exc=Exception, **kw):
        msgprint(msg, indicator="red")
        raise exc(msg) if isinstance(exc, type) else exc

    def has_permission(doctype=None, ptype="read", doc=None, user=None, **kw):
        if (doctype, doc) not in EXISTING:
            # Document.load_from_db on a missing name
            throw(f"{doctype} {doc} not found", frappe.DoesNotExistError)
        return ptype in ("read", "write") and (doctype, doc) in ALLOWED

    monkeypatch.setattr(
        frappe, "msgprint", MagicMock(side_effect=msgprint), raising=False
    )
    monkeypatch.setattr(frappe, "throw", MagicMock(side_effect=throw), raising=False)
    monkeypatch.setattr(
        frappe, "has_permission", MagicMock(side_effect=has_permission), raising=False
    )
    monkeypatch.setattr(
        frappe, "get_roles", MagicMock(return_value=["AI Agent User"]), raising=False
    )
    monkeypatch.setattr(frappe.db, "get_single_value", MagicMock(return_value=1))
    for name in ("get_doc", "get_list", "enqueue", "log_error"):
        monkeypatch.setattr(frappe, name, MagicMock(name=name), raising=False)
    return frappe


def _body(fn, *args):
    """Call ``fn`` as a web request would; the JSON body Frappe would send."""
    import frappe

    with pytest.raises(Exception) as info:
        fn(*args)
    exc = info.value
    return {
        "http_status": getattr(exc, "http_status_code", 500),
        "exc_type": type(exc).__name__,
        "exception": f"frappe.exceptions.{type(exc).__name__}: {exc}",
        "_server_messages": json.dumps(list(frappe.local.message_log)),
    }


def _fresh_body(fl, fn, *args):
    fl.local.message_log = []
    return _body(fn, *args)


class TestTheHelper:
    @pytest.mark.parametrize("doctype", ["Sales Order", "File"])
    def test_missing_and_refused_answer_alike(self, fl, doctype):
        from raven_ai_agent.api import agent_role

        hidden = "SO-HIDDEN" if doctype == "Sales Order" else "FILE-HIDDEN"
        refused = _fresh_body(fl, agent_role.require_read, doctype, hidden)
        missing = _fresh_body(fl, agent_role.require_read, doctype, "NOPE-404")
        assert missing == refused
        assert refused["http_status"] == 403
        assert refused["exc_type"] == "PermissionError"
        assert "not found" not in json.dumps(missing)
        assert "NOPE-404" not in json.dumps(missing)
        # exactly one message: the bilingual refusal
        assert len(json.loads(missing["_server_messages"])) == 1

    def test_earlier_messages_stay(self, fl):
        from raven_ai_agent.api import agent_role

        fl.local.message_log = ['{"message": "earlier"}']
        _body(agent_role.require_read, "Sales Order", "NOPE-404")
        assert fl.local.message_log[0] == '{"message": "earlier"}'
        assert len(fl.local.message_log) == 2

    def test_an_allowed_document_leaves_no_message(self, fl):
        from raven_ai_agent.api import agent_role

        fl.local.message_log = []
        agent_role.require_read("Sales Order", "SO-1")
        assert fl.local.message_log == []

    def test_may_answers_false_for_missing_without_a_message(self, fl):
        from raven_ai_agent.api import agent_role

        fl.local.message_log = []
        assert agent_role.may("Sales Order", "NOPE-404", "read") is False
        assert fl.local.message_log == []

    def test_no_message_log_list_still_refuses(self, fl, monkeypatch):
        from raven_ai_agent.api import agent_role

        monkeypatch.setattr(fl, "local", types.SimpleNamespace(), raising=False)
        with pytest.raises(fl.PermissionError):
            agent_role.require_read("Sales Order", "NOPE-404")


class TestEveryGuardedPlace:
    """Every whitelisted function guarded by the 475c helpers."""

    def test_validate_po_against_so(self, fl):
        from raven_ai_agent.api import po_extractor

        refused = _fresh_body(fl, po_extractor.validate_po_against_so, "SO-HIDDEN")
        missing = _fresh_body(fl, po_extractor.validate_po_against_so, "NOPE-404")
        assert missing == refused and refused["http_status"] == 403
        assert not fl.get_doc.called

    def test_manual_extract(self, fl):
        from raven_ai_agent.api import po_extractor

        refused = _fresh_body(fl, po_extractor.manual_extract, "SO-HIDDEN")
        missing = _fresh_body(fl, po_extractor.manual_extract, "NOPE-404")
        assert missing == refused and refused["http_status"] == 403
        assert not fl.enqueue.called and not fl.get_list.called

    @pytest.mark.parametrize(
        "file_name,so_name",
        [
            ("FILE-1", "SO-HIDDEN"),  # Sales Order refused
            ("FILE-1", "NOPE-404"),  # Sales Order missing
            ("FILE-HIDDEN", "SO-1"),  # File refused
            ("NOPE-404", "SO-1"),  # File missing
        ],
    )
    def test_extract_po_from_attachment(self, fl, file_name, so_name):
        """For each document, missing answers as refused does."""
        from raven_ai_agent.api import po_extractor

        hidden = {"SO-HIDDEN", "NOPE-404"}
        if so_name in hidden:
            ref = _fresh_body(
                fl, po_extractor.extract_po_from_attachment, "FILE-1", "SO-HIDDEN"
            )
        else:
            ref = _fresh_body(
                fl, po_extractor.extract_po_from_attachment, "FILE-HIDDEN", "SO-1"
            )
        got = _fresh_body(
            fl, po_extractor.extract_po_from_attachment, file_name, so_name
        )
        assert got == ref and got["http_status"] == 403
        assert "not found" not in json.dumps(got)
        assert not fl.enqueue.called and not fl.get_doc.called
