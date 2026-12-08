"""TASKS-475d ruling 2: extraction needs the caller's WRITE permission on the
Sales Order, and the File must be attached to that Sales Order; otherwise
403, nothing written.

``extract_po_from_attachment(file, so)``, after the role:
  1. write permission on that Sales Order (``has_permission("Sales Order",
     "write", doc=so)``; read alone is refused);
  2. read permission on that File (kept from 475c);
  3. that File's ``attached_to_doctype == "Sales Order"`` and
     ``attached_to_name == so`` (read with ``frappe.db.get_value`` only
     after 1 and 2).
``manual_extract(so)``: write permission on that Sales Order; its File list
is Frappe's permission-checked ``get_list`` of that Sales Order's
attachments. ``validate_po_against_so`` only reads and keeps read.

Every refusal is ``agent_role.EXTRACTION_REFUSAL`` (HTTP 403, English and
Spanish), comes before the switch, and nothing is read beyond the checks,
written, queued or logged. With ruling 3, a missing File, a File attached
elsewhere, an unreadable File, and a missing or read-only Sales Order give
the same body.

DB-free (tests/conftest.py mocks frappe); the job body is a recorder, so no
provider, SDK client or request is reachable.
"""

import json
import types
from unittest.mock import MagicMock

import pytest

ROLE = "AI Agent User"


@pytest.fixture()
def fx(monkeypatch):
    import frappe

    st = types.SimpleNamespace(
        roles=[ROLE],
        readable={("Sales Order", "SO-1"), ("File", "FILE-1"), ("File", "FILE-2")},
        writable={("Sales Order", "SO-1")},
        files={
            "FILE-1": ("Sales Order", "SO-1"),
            "FILE-2": ("Sales Order", "SO-2"),
        },
        order=[],
        perm_calls=[],
        enabled=1,
        get_value_message=False,
    )
    local = types.SimpleNamespace(message_log=[])
    monkeypatch.setattr(frappe, "local", local, raising=False)

    def msgprint(msg, title=None, indicator=None, **kw):
        local.message_log.append(json.dumps({"message": msg, "title": title}))

    def has_permission(doctype=None, ptype="read", doc=None, user=None, **kw):
        st.perm_calls.append((doctype, ptype, doc))
        st.order.append(("perm", doctype, ptype))
        exists = (doctype == "File" and doc in st.files) or (
            doctype == "Sales Order" and doc in ("SO-1", "SO-2", "SO-RO")
        )
        if not exists:
            msgprint(f"{doctype} {doc} not found")
            raise frappe.DoesNotExistError(f"{doctype} {doc} not found")
        pool = st.writable if ptype == "write" else st.readable
        return (doctype, doc) in pool

    def get_value(doctype, name, fields=None, *a, **kw):
        st.order.append(("get_value", doctype, name))
        if st.get_value_message:
            msgprint(f"{doctype} {name} looked up")
        if doctype != "File" or name not in st.files:
            return None
        dt, dn = st.files[name]
        return {"attached_to_doctype": dt, "attached_to_name": dn}

    def gsv(doctype, field, *a, **kw):
        st.order.append(("switch", field))
        return {"enabled": st.enabled}.get(field)

    monkeypatch.setattr(
        frappe, "get_roles", MagicMock(side_effect=lambda *a: st.roles), raising=False
    )
    monkeypatch.setattr(
        frappe, "msgprint", MagicMock(side_effect=msgprint), raising=False
    )
    monkeypatch.setattr(
        frappe, "has_permission", MagicMock(side_effect=has_permission), raising=False
    )
    monkeypatch.setattr(frappe.db, "get_value", MagicMock(side_effect=get_value))
    monkeypatch.setattr(frappe.db, "get_single_value", MagicMock(side_effect=gsv))
    monkeypatch.setattr(frappe.db, "set_value", MagicMock(name="set_value"))
    monkeypatch.setattr(frappe.db, "commit", MagicMock(name="commit"))

    def get_list(dt, *a, **kw):
        st.order.append(("get_list", dt))
        return [types.SimpleNamespace(name="FILE-1", file_url="/private/files/po.pdf")]

    monkeypatch.setattr(
        frappe, "get_list", MagicMock(side_effect=get_list), raising=False
    )
    for name in ("get_doc", "get_all", "enqueue", "log_error", "get_single"):
        monkeypatch.setattr(frappe, name, MagicMock(name=name), raising=False)
    frappe._r2 = st
    return frappe


@pytest.fixture()
def job(monkeypatch, fx):
    from raven_ai_agent.api import po_extractor

    calls = []

    def run(file_docname, sales_order_name):
        calls.append((file_docname, sales_order_name))
        return {"status": "ran"}

    monkeypatch.setattr(po_extractor, "run_po_extraction", run)
    return calls


def _refusal():
    from raven_ai_agent.api import agent_role

    return agent_role.EXTRACTION_REFUSAL


def _nothing_done(fx, job):
    assert job == []
    assert not fx.enqueue.called and not fx.get_doc.called
    assert not fx.log_error.called and not fx.get_single.called
    assert not fx.db.set_value.called and not fx.db.commit.called
    assert not any(s[0] == "switch" for s in fx._r2.order)


def _body(fx, fn, *args):
    fx.local.message_log = []
    with pytest.raises(Exception) as info:
        fn(*args)
    exc = info.value
    return {
        "status": getattr(exc, "http_status_code", 500),
        "exc_type": type(exc).__name__,
        "exception": str(exc),
        "_server_messages": json.dumps(list(fx.local.message_log)),
    }


class TestExtractFromAttachment:
    def test_write_on_the_sales_order_and_its_own_file_runs(self, fx, job):
        from raven_ai_agent.api import po_extractor

        assert po_extractor.extract_po_from_attachment("FILE-1", "SO-1") == {
            "status": "ran"
        }
        assert job == [("FILE-1", "SO-1")]
        assert fx._r2.perm_calls == [
            ("Sales Order", "write", "SO-1"),
            ("File", "read", "FILE-1"),
        ]
        # the attachment fields are read last, after both checks
        assert fx._r2.order[-1] == ("get_value", "File", "FILE-1")
        assert fx.db.get_value.call_args.args[2] == [
            "attached_to_doctype",
            "attached_to_name",
        ]

    def test_read_only_on_the_sales_order_is_refused(self, fx, job):
        from raven_ai_agent.api import po_extractor

        fx._r2.writable = set()  # SO-1 still readable
        with pytest.raises(fx.PermissionError) as exc:
            po_extractor.extract_po_from_attachment("FILE-1", "SO-1")
        assert str(exc.value) == _refusal()
        assert exc.value.http_status_code == 403
        # nothing about the File was asked or read
        assert fx._r2.perm_calls == [("Sales Order", "write", "SO-1")]
        assert not fx.db.get_value.called
        _nothing_done(fx, job)

    @pytest.mark.parametrize(
        "attached",
        [
            ("Sales Order", "SO-2"),  # another Sales Order
            ("Quotation", "SO-1"),  # the same name on another DocType
            ("Sales Order", "SO-10"),  # a name that only starts the same
            ("Sales Order", "so-1"),  # case differs
            ("Sales Order", None),
            (None, "SO-1"),
            (None, None),  # not attached
        ],
    )
    def test_a_file_not_attached_to_that_sales_order_is_refused(
        self, fx, job, attached
    ):
        from raven_ai_agent.api import po_extractor

        fx._r2.files["FILE-1"] = attached
        with pytest.raises(fx.PermissionError) as exc:
            po_extractor.extract_po_from_attachment("FILE-1", "SO-1")
        assert str(exc.value) == _refusal()
        _nothing_done(fx, job)

    def test_a_readable_file_of_another_sales_order_is_refused(self, fx, job):
        """The caller may write SO-1 and read FILE-2 (attached to SO-2)."""
        from raven_ai_agent.api import po_extractor

        with pytest.raises(fx.PermissionError):
            po_extractor.extract_po_from_attachment("FILE-2", "SO-1")
        _nothing_done(fx, job)

    def test_an_unreadable_file_is_refused_before_its_fields_are_read(self, fx, job):
        from raven_ai_agent.api import po_extractor

        fx._r2.readable.discard(("File", "FILE-1"))
        with pytest.raises(fx.PermissionError) as exc:
            po_extractor.extract_po_from_attachment("FILE-1", "SO-1")
        assert str(exc.value) == _refusal()
        assert not fx.db.get_value.called
        _nothing_done(fx, job)

    @pytest.mark.parametrize("row", [None, {}, RuntimeError("db gone")])
    def test_attachment_fields_that_cannot_be_read_refuse(self, fx, job, row):
        """The File passes the read check but its row comes back empty (or
        the read fails): refused, not taken as attached."""
        from raven_ai_agent.api import po_extractor

        fx.db.get_value.side_effect = (
            row if isinstance(row, Exception) else (lambda *a, **k: row)
        )
        with pytest.raises(fx.PermissionError) as exc:
            po_extractor.extract_po_from_attachment("FILE-1", "SO-1")
        assert str(exc.value) == _refusal()
        _nothing_done(fx, job)

    @pytest.mark.parametrize(
        "args",
        [
            ("", "Sales Order", "SO-1"),
            ("FILE-1", "Sales Order", ""),
            (None, "Sales Order", "SO-1"),
            ("FILE-1", "Sales Order", ["SO-1"]),
        ],
    )
    def test_is_attached_to_refuses_odd_names_without_reading(self, fx, args):
        from raven_ai_agent.api import agent_role

        assert agent_role.is_attached_to(*args) is False
        assert not fx.db.get_value.called

    def test_a_missing_file_is_refused(self, fx, job):
        from raven_ai_agent.api import po_extractor

        with pytest.raises(fx.PermissionError):
            po_extractor.extract_po_from_attachment("FILE-404", "SO-1")
        _nothing_done(fx, job)

    def test_the_role_comes_first(self, fx, job):
        from raven_ai_agent.api import agent_role, po_extractor

        fx._r2.roles = ["Sales User"]
        with pytest.raises(fx.PermissionError) as exc:
            po_extractor.extract_po_from_attachment("FILE-1", "SO-1")
        assert str(exc.value) == agent_role.ROLE_REFUSAL
        assert fx._r2.perm_calls == [] and not fx.db.get_value.called

    def test_the_checks_come_before_the_switch(self, fx, monkeypatch):
        """The real job body: refused callers never reach its switch."""
        from raven_ai_agent.api import po_extractor

        fx._r2.writable = set()
        with pytest.raises(fx.PermissionError):
            po_extractor.extract_po_from_attachment("FILE-1", "SO-1")
        assert not any(s[0] == "switch" for s in fx._r2.order)
        assert not fx.get_doc.called

    def test_an_allowed_call_reaches_the_switch_after_the_checks(self, fx):
        from raven_ai_agent.api import po_extractor

        fx._r2.enabled = 0
        out = po_extractor.extract_po_from_attachment("FILE-1", "SO-1")
        assert out["error"] == "AI_AGENT_DISABLED"
        kinds = [s[0] for s in fx._r2.order]
        assert kinds.index("switch") > kinds.index("get_value")
        assert not fx.get_doc.called


class TestOneAnswerForEveryRefusal:
    """Ruling 3 on ruling 2: the bodies are identical."""

    CASES = {
        "sales order read only": ("FILE-1", "SO-RO"),
        "sales order missing": ("FILE-1", "SO-404"),
        "file missing": ("FILE-404", "SO-1"),
        "file attached elsewhere": ("FILE-2", "SO-1"),
        "file unreadable": ("FILE-3", "SO-1"),
    }

    def test_identical_bodies(self, fx, job):
        from raven_ai_agent.api import po_extractor

        fx._r2.readable.add(("Sales Order", "SO-RO"))
        fx._r2.files["FILE-3"] = ("Sales Order", "SO-1")  # exists, not readable
        bodies = {
            k: _body(fx, po_extractor.extract_po_from_attachment, *v)
            for k, v in self.CASES.items()
        }
        first = bodies["file attached elsewhere"]
        for k, b in bodies.items():
            assert b == first, k
        assert first["status"] == 403 and first["exc_type"] == "PermissionError"
        assert json.loads(first["_server_messages"]) == [
            json.dumps({"message": _refusal(), "title": "Not permitted / No permitido"})
        ]
        _nothing_done(fx, job)

    def test_a_message_queued_by_the_attachment_read_is_taken_out(self, fx, job):
        from raven_ai_agent.api import po_extractor

        fx._r2.get_value_message = True
        a = _body(fx, po_extractor.extract_po_from_attachment, "FILE-2", "SO-1")
        fx._r2.get_value_message = False
        b = _body(fx, po_extractor.extract_po_from_attachment, "FILE-2", "SO-1")
        assert a == b

    def test_manual_extract_read_only_and_missing_alike(self, fx):
        from raven_ai_agent.api import po_extractor

        fx._r2.readable.add(("Sales Order", "SO-RO"))
        a = _body(fx, po_extractor.manual_extract, "SO-RO")
        b = _body(fx, po_extractor.manual_extract, "SO-404")
        assert a == b and a["exception"] == _refusal()

    def test_the_refusal_is_bilingual(self):
        en, es = _refusal().split(" / ")
        assert en.startswith("You may not") and es.startswith("No puede")


class TestManualExtract:
    def test_write_reaches_the_switch_and_lists_that_orders_files(self, fx):
        from raven_ai_agent.api import po_extractor

        out = po_extractor.manual_extract("SO-1")
        assert out["status"] == "queued"
        assert fx._r2.perm_calls == [("Sales Order", "write", "SO-1")]
        kinds = [s[0] for s in fx._r2.order]
        assert kinds[:2] == ["perm", "switch"]
        filters = fx.get_list.call_args.kwargs["filters"]
        assert filters["attached_to_doctype"] == "Sales Order"
        assert filters["attached_to_name"] == "SO-1"
        assert "ignore_permissions" not in fx.get_list.call_args.kwargs
        assert fx.enqueue.call_args.kwargs["sales_order_name"] == "SO-1"

    def test_read_only_is_refused_before_the_switch(self, fx):
        from raven_ai_agent.api import po_extractor

        fx._r2.writable = set()
        with pytest.raises(fx.PermissionError) as exc:
            po_extractor.manual_extract("SO-1")
        assert str(exc.value) == _refusal()
        assert not any(s[0] == "switch" for s in fx._r2.order)
        assert not fx.get_list.called and not fx.enqueue.called


class TestValidateKeepsRead:
    def test_a_read_only_caller_may_compare(self, fx):
        from raven_ai_agent.api import po_extractor

        fx._r2.writable = set()
        so = MagicMock(po_extraction_data=None)
        fx.get_doc.return_value = so
        assert po_extractor.validate_po_against_so("SO-1") == {
            "error": "No extraction data found"
        }
        assert fx._r2.perm_calls == [("Sales Order", "read", "SO-1")]
        assert not so.save.called and not fx.db.commit.called
