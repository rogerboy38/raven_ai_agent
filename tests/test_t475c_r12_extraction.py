"""TASKS-475c rulings 1 and 2: PO extraction.

(1) The File ``after_insert`` hook (``po_extractor.on_file_added``) queues
    the extraction only when the uploader holds AI Agent User (or System
    Manager). The uploader is the session user at insert (``frappe.
    get_roles()`` without a user name), not ``doc.owner``. Without the role:
    nothing queued, no message, no Error Log row, no settings read. Files
    that are not a PDF on a Sales Order read no role at all.
(2) ``extract_po_from_attachment`` requires, after the role, read permission
    on that File and on that Sales Order (``frappe.has_permission(doctype,
    "read", doc=name)``); ``manual_extract`` and ``validate_po_against_so``
    require read permission on that Sales Order. TASKS-475d ruling 2 turns
    the Sales Order check of the two extraction entries into WRITE (and
    adds the attachment check: ``test_t475d_r2_extraction_write.py``);
    ``validate_po_against_so`` keeps read. A refusal is HTTP 403 with
    a bilingual sentence, before the switch and before any other read. A
    name that is empty or not a string, a document that does not exist or a
    check that fails count as no permission. ``manual_extract``'s File list
    stays Frappe's permission-checked ``get_list``.
The queued job body ``run_po_extraction`` checks neither (the entry did).

DB-free (tests/conftest.py mocks frappe). No provider, SDK client or
request is reachable: the job body is replaced by a recorder where it would
run.
"""

import types
from unittest.mock import MagicMock

import pytest

ROLE = "AI Agent User"
SM = "System Manager"
UPLOADER = "uploader@x.invalid"
OWNER = "owner@x.invalid"


@pytest.fixture()
def fm(monkeypatch):
    """Frappe as the extractor sees it; every read recorded in ``fm._r12``."""
    import frappe

    state = types.SimpleNamespace(
        roles=[ROLE],
        readable={("File", "FILE-1"), ("Sales Order", "SO-1")},
        # TASKS-475d ruling 2: write on the Sales Order; File -> attachment
        writable={("Sales Order", "SO-1")},
        attached={"FILE-1": ("Sales Order", "SO-1")},
        perm_raises=False,
        perm_value=None,
        enabled=1,
        single_value_reads=[],
        perm_calls=[],
        order=[],
    )

    def get_roles(username=None):
        state.order.append(("get_roles", username))
        if isinstance(state.roles, BaseException):
            raise state.roles
        return state.roles

    def has_permission(doctype=None, ptype="read", doc=None, user=None, **kw):
        state.perm_calls.append((doctype, ptype, doc, user))
        state.order.append(("has_permission", doctype))
        if state.perm_raises:
            raise frappe.DoesNotExistError(f"{doctype} {doc} not found")
        if state.perm_value is not None:
            return state.perm_value
        if ptype == "write":
            return (doctype, doc) in state.writable
        return (doctype, doc) in state.readable

    def get_value(doctype, name, fields=None, *a, **kw):
        state.order.append(("get_value", doctype))
        if doctype != "File" or name not in state.attached:
            return None
        dt, dn = state.attached[name]
        return {"attached_to_doctype": dt, "attached_to_name": dn}

    def gsv(doctype, field, *a, **kw):
        state.single_value_reads.append((doctype, field))
        state.order.append(("switch", field))
        return {"enabled": state.enabled}.get(field)

    def get_doc(dt, *a, **kw):
        state.order.append(("get_doc", dt))
        return MagicMock(name=f"doc {dt}")

    def get_list(dt, *a, **kw):
        state.order.append(("get_list", dt))
        return [types.SimpleNamespace(name="FILE-1", file_url="/private/files/po.pdf")]

    monkeypatch.setattr(
        frappe, "get_roles", MagicMock(side_effect=get_roles), raising=False
    )
    monkeypatch.setattr(
        frappe, "has_permission", MagicMock(side_effect=has_permission), raising=False
    )
    monkeypatch.setattr(
        frappe, "session", types.SimpleNamespace(user=UPLOADER), raising=False
    )
    monkeypatch.setattr(frappe.db, "get_single_value", MagicMock(side_effect=gsv))
    monkeypatch.setattr(frappe.db, "get_value", MagicMock(side_effect=get_value))
    monkeypatch.setattr(
        frappe, "get_doc", MagicMock(side_effect=get_doc), raising=False
    )
    monkeypatch.setattr(
        frappe, "get_list", MagicMock(side_effect=get_list), raising=False
    )
    monkeypatch.setattr(frappe, "get_all", MagicMock(name="get_all"), raising=False)
    monkeypatch.setattr(
        frappe, "get_single", MagicMock(name="get_single"), raising=False
    )
    monkeypatch.setattr(frappe, "enqueue", MagicMock(name="enqueue"), raising=False)
    monkeypatch.setattr(frappe, "msgprint", MagicMock(name="msgprint"), raising=False)
    monkeypatch.setattr(frappe, "log_error", MagicMock(name="log_error"), raising=False)
    monkeypatch.setattr(
        frappe, "logger", MagicMock(return_value=MagicMock()), raising=False
    )
    frappe._r12 = state
    return frappe


@pytest.fixture()
def job(monkeypatch, fm):
    """The job body replaced by a recorder (no provider, no document)."""
    from raven_ai_agent.api import po_extractor

    calls = []

    def run(file_docname, sales_order_name):
        calls.append((file_docname, sales_order_name))
        return {"status": "ran"}

    monkeypatch.setattr(po_extractor, "run_po_extraction", run)
    return calls


def _pdf(**kw):
    fields = dict(
        name="FILE-1",
        file_url="/private/files/po-1.pdf",
        attached_to_doctype="Sales Order",
        attached_to_name="SO-1",
        owner=OWNER,
    )
    fields.update(kw)
    return types.SimpleNamespace(**fields)


def _refusals():
    from raven_ai_agent.api import agent_role

    return agent_role


# ------------------------------------------------------------ ruling 1 ----
class TestFileHookNeedsTheUploadersRole:
    @pytest.mark.parametrize("roles", [[ROLE], [SM], ["Employee", ROLE]])
    def test_a_role_holder_queues_the_job_once(self, fm, roles):
        from raven_ai_agent.api import po_extractor

        fm._r12.roles = roles
        po_extractor.on_file_added(_pdf(), "after_insert")
        assert fm.enqueue.call_count == 1
        assert fm.enqueue.call_args.args[0] == (
            "raven_ai_agent.api.po_extractor.run_po_extraction"
        )
        assert fm.enqueue.call_args.kwargs["file_docname"] == "FILE-1"
        assert fm.enqueue.call_args.kwargs["sales_order_name"] == "SO-1"

    @pytest.mark.parametrize(
        "roles",
        [[], ["Employee"], ["Sales User"], RuntimeError("roles gone"), "AI Agent User"],
    )
    def test_without_the_role_nothing_at_all(self, fm, roles):
        from raven_ai_agent.api import po_extractor

        fm._r12.roles = roles
        po_extractor.on_file_added(_pdf(), "after_insert")
        assert not fm.enqueue.called
        assert not fm.msgprint.called
        assert not fm.log_error.called
        assert fm._r12.single_value_reads == []  # not even the switch
        assert not fm.get_single.called and not fm.get_doc.called

    def test_the_role_is_read_before_the_switch(self, fm):
        from raven_ai_agent.api import po_extractor

        po_extractor.on_file_added(_pdf(), "after_insert")
        steps = [s for s, _ in fm._r12.order]
        assert steps.index("get_roles") < steps.index("switch")

    def test_the_uploader_is_the_session_user_not_the_owner(self, fm):
        """``get_roles()`` is asked for the session user (no name passed):
        an owner field naming a role holder does not open the hook."""
        from raven_ai_agent.api import po_extractor

        fm._r12.roles = []
        po_extractor.on_file_added(_pdf(owner="Administrator"), "after_insert")
        assert not fm.enqueue.called
        assert fm._r12.order[0] == ("get_roles", None)

    @pytest.mark.parametrize(
        "kw",
        [
            dict(file_url="/files/photo.png"),
            dict(file_url=""),
            dict(attached_to_doctype="Purchase Order"),
        ],
    )
    def test_other_files_read_no_role(self, fm, kw):
        from raven_ai_agent.api import po_extractor

        po_extractor.on_file_added(_pdf(**kw), "after_insert")
        assert not fm.get_roles.called and not fm.enqueue.called


# ------------------------------------------------------------ ruling 2 ----
class TestExtractNeedsReadOnFileAndSalesOrder:
    def test_both_readable_runs_the_job_body(self, fm, job):
        from raven_ai_agent.api import po_extractor

        assert po_extractor.extract_po_from_attachment("FILE-1", "SO-1") == {
            "status": "ran"
        }
        assert job == [("FILE-1", "SO-1")]
        assert fm._r12.perm_calls == [
            ("Sales Order", "write", "SO-1", None),  # TASKS-475d ruling 2
            ("File", "read", "FILE-1", None),
        ]

    @pytest.mark.parametrize(
        "readable,writable",
        [
            ({("Sales Order", "SO-1")}, {("Sales Order", "SO-1")}),
            ({("File", "FILE-1")}, set()),
            (set(), set()),
        ],
    )
    def test_a_missing_read_is_403_before_the_switch_and_any_read(
        self, fm, job, readable, writable
    ):
        from raven_ai_agent.api import po_extractor

        fm._r12.readable = readable
        fm._r12.writable = writable
        with pytest.raises(fm.PermissionError) as exc:
            po_extractor.extract_po_from_attachment("FILE-1", "SO-1")
        # TASKS-475d rulings 2 and 3: one sentence for every extraction refusal
        assert str(exc.value) == _refusals().EXTRACTION_REFUSAL
        assert job == []
        assert fm._r12.single_value_reads == []
        assert not fm.get_doc.called and not fm.get_single.called
        assert not fm.enqueue.called and not fm.log_error.called

    def test_a_file_readable_but_another_sales_order_is_refused(self, fm, job):
        from raven_ai_agent.api import po_extractor

        with pytest.raises(fm.PermissionError):
            po_extractor.extract_po_from_attachment("FILE-1", "SO-OTHER")
        assert job == []

    @pytest.mark.parametrize(
        "file_name,so_name",
        [("", "SO-1"), ("FILE-1", ""), (None, "SO-1"), (["FILE-1"], "SO-1")],
    )
    def test_an_empty_or_odd_name_is_refused_without_asking(
        self, fm, job, file_name, so_name
    ):
        from raven_ai_agent.api import po_extractor

        fm._r12.perm_value = True  # a doctype-level answer would let it in
        with pytest.raises(fm.PermissionError):
            po_extractor.extract_po_from_attachment(file_name, so_name)
        assert job == []
        for doctype, _, doc, _ in fm._r12.perm_calls:
            assert isinstance(doc, str) and doc

    @pytest.mark.parametrize("value", [1, "yes", MagicMock(), None])
    def test_only_true_counts_as_permission(self, fm, job, value):
        from raven_ai_agent.api import po_extractor

        fm._r12.perm_value = value if value is not None else False
        with pytest.raises(fm.PermissionError):
            po_extractor.extract_po_from_attachment("FILE-1", "SO-1")
        assert job == []

    def test_a_document_that_does_not_exist_is_403(self, fm, job):
        from raven_ai_agent.api import po_extractor

        fm._r12.perm_raises = True
        with pytest.raises(fm.PermissionError):
            po_extractor.extract_po_from_attachment("FILE-X", "SO-1")
        assert job == []

    def test_the_role_comes_before_the_permission(self, fm, job):
        from raven_ai_agent.api import po_extractor

        fm._r12.roles = []
        with pytest.raises(fm.PermissionError) as exc:
            po_extractor.extract_po_from_attachment("FILE-1", "SO-1")
        assert str(exc.value) == _refusals().ROLE_REFUSAL
        assert fm._r12.perm_calls == []

    def test_the_refusal_is_bilingual_403(self, fm):
        msg = _refusals().READ_REFUSAL.format(doctype="File")
        en, es = msg.split(" / ")
        assert en.startswith("You do not have permission") and es.startswith("No tiene")
        assert fm.PermissionError.http_status_code == 403


class TestManualExtractNeedsReadOnTheSalesOrder:
    def test_readable_reaches_the_switch_and_the_checked_file_list(self, fm):
        from raven_ai_agent.api import po_extractor

        out = po_extractor.manual_extract("SO-1")
        assert out["status"] == "queued"
        steps = [s for s, _ in fm._r12.order]
        assert steps[:3] == ["get_roles", "has_permission", "switch"]
        assert fm._r12.perm_calls == [("Sales Order", "write", "SO-1", None)]
        # the File list is Frappe's permission-checked get_list
        assert fm.get_list.call_args.args[0] == "File"
        assert "ignore_permissions" not in fm.get_list.call_args.kwargs
        assert not fm.get_all.called

    def test_not_readable_is_403_before_the_switch(self, fm):
        from raven_ai_agent.api import po_extractor

        fm._r12.readable = {("File", "FILE-1")}
        fm._r12.writable = set()
        with pytest.raises(fm.PermissionError) as exc:
            po_extractor.manual_extract("SO-1")
        assert str(exc.value) == _refusals().EXTRACTION_REFUSAL
        assert fm._r12.single_value_reads == []
        assert not fm.get_list.called and not fm.enqueue.called


class TestValidateNeedsReadOnTheSalesOrder:
    def test_not_readable_is_403_before_the_document_is_read(self, fm):
        from raven_ai_agent.api import po_extractor

        fm._r12.readable = set()
        with pytest.raises(fm.PermissionError) as exc:
            po_extractor.validate_po_against_so("SO-1")
        assert str(exc.value) == _refusals().READ_REFUSAL.format(doctype="Sales Order")
        assert not fm.get_doc.called

    def test_readable_reads_the_sales_order(self, fm):
        from raven_ai_agent.api import po_extractor

        so = MagicMock(po_extraction_data=None)
        fm.get_doc.side_effect = (
            lambda dt, *a, **k: fm._r12.order.append(("get_doc", dt)) or so
        )
        assert po_extractor.validate_po_against_so("SO-1") == {
            "error": "No extraction data found"
        }
        assert ("get_doc", "Sales Order") in fm._r12.order
        assert fm._r12.perm_calls == [("Sales Order", "read", "SO-1", None)]


class TestJobBodyChecksNothing:
    def test_run_po_extraction_asks_no_role_and_no_permission(self, fm):
        from raven_ai_agent.api import po_extractor

        fm._r12.roles = []
        fm._r12.readable = set()
        fm._r12.enabled = 0  # stops at the switch, nothing else read
        out = po_extractor.run_po_extraction("FILE-1", "SO-1")
        assert out["error"] == "AI_AGENT_DISABLED"
        assert not fm.get_roles.called and fm._r12.perm_calls == []
