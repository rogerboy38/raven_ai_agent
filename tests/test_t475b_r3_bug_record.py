"""TASKS-475b ruling 3: the reporter's bug record names no user.

``bug_reporter.tasks.publish_bug`` (the queued worker job) runs as
Administrator and restores the previous session user in ``finally``. So
``Raven Agent Bug`` and its ``Raven Agent Bug Occurrence`` rows are written
with owner = modified_by = Administrator, on insert and on the dedup save;
the URL updates, the ticket and GitHub steps and the worker-failure row run
as Administrator too. No field of either DocType carries the session user.

Frappe sets owner and modified_by from the session user at insert and save
(``set_user_and_timestamp``), so the fake documents here do the same: the
only way to get Administrator into them is to run as Administrator.

DB-free (tests/conftest.py mocks frappe); the ticket and GitHub steps are
recorders. No test opens a socket.
"""

import json
import os
import types
from unittest.mock import MagicMock

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DOCTYPES = os.path.join(ROOT, "raven_ai_agent", "raven_ai_agent", "doctype")
USER = "reporter-user@x.invalid"
ADMIN = "Administrator"
PAYLOAD = {
    "fp": "fp-r3",
    "env": "test",
    "app": "raven_ai_agent",
    "bot": "sales_order_bot",
    "intent": "agent_v2_llm",
    "failure_class": "provider_error",
    "severity": "Medium",
    "ref": "ref-r3",
    "provider": "minimax",
    "model": "MiniMax-M3",
    "status": "HTTP 500",
    "exception": {"type": "RuntimeError"},
    # an older payload may still carry these; they must not be written
    "user": USER,
    "query": f"a query from {USER}",
}


class BugDoc:
    """Raven Agent Bug as Frappe's Document treats owner and modified_by."""

    def __init__(self, site, data):
        self._site = site
        self.data = dict(data)
        self.data.setdefault("occurrences", [])
        self.name = data.get("name") or "BUG-0001"
        self.events = []

    def get(self, key, default=None):
        return self.data.get(key, default)

    def __getattr__(self, key):
        if key.startswith("_") or key in ("data", "name", "events"):
            raise AttributeError(key)
        return self.data.get(key)

    def __setattr__(self, key, value):
        if key.startswith("_") or key in ("data", "name", "events"):
            object.__setattr__(self, key, value)
        else:
            self.data[key] = value

    def append(self, table, row):
        self.data.setdefault(table, []).append(dict(row))

    def _stamp(self, insert):
        user = self._site.session.user
        if insert:
            self.data["owner"] = user
        self.data["modified_by"] = user
        for row in self.data["occurrences"]:
            row.setdefault("owner", self.data["owner"])
            row["modified_by"] = user

    def insert(self, ignore_permissions=False):
        self._stamp(insert=True)
        self.events.append(("insert", self._site.session.user))
        self._site.docs.append(self)
        return self

    def save(self, ignore_permissions=False):
        self._stamp(insert=False)
        self.events.append(("save", self._site.session.user))
        return self

    def db_set(self, field, value, update_modified=True):
        self.events.append(("db_set", field, self._site.session.user))
        self.data[field] = value


@pytest.fixture()
def site(monkeypatch):
    import frappe
    from raven_ai_agent.bug_reporter import tasks

    st = types.SimpleNamespace(
        session=types.SimpleNamespace(user=USER),
        set_user_calls=[],
        docs=[],
        existing=None,
        destinations=[],
        rows=[],
    )

    def set_user(user):
        st.set_user_calls.append(user)
        st.session.user = user

    def exists(doctype, filters=None, *a, **kw):
        if doctype == "DocType":
            return filters
        if doctype == "Raven Agent Bug" and st.existing is not None:
            return st.existing.name
        return None

    def get_doc(arg, *a, **kw):
        if isinstance(arg, dict):
            return BugDoc(st, arg)
        assert arg == "Raven Agent Bug" and st.existing is not None
        return st.existing

    def dest(name):
        def _f(payload, cross_link_url=None):
            st.destinations.append((name, st.session.user))
            return None

        return _f

    def row(**kw):
        st.rows.append((kw, st.session.user))

    monkeypatch.setattr(frappe, "session", st.session, raising=False)
    monkeypatch.setattr(frappe, "set_user", set_user, raising=False)
    monkeypatch.setattr(frappe, "get_doc", get_doc, raising=False)
    monkeypatch.setattr(
        frappe, "logger", MagicMock(return_value=MagicMock()), raising=False
    )
    monkeypatch.setattr(frappe, "conf", {}, raising=False)
    monkeypatch.setattr(
        frappe,
        "utils",
        types.SimpleNamespace(
            now=lambda: "2026-12-07 00:00:00",
            get_datetime=lambda v: __import__("datetime").datetime(2026, 12, 7),
        ),
        raising=False,
    )
    monkeypatch.setattr(frappe.db, "exists", MagicMock(side_effect=exists))
    monkeypatch.setattr(frappe.db, "get_single_value", MagicMock(return_value=None))
    monkeypatch.setattr(frappe.db, "commit", MagicMock(name="commit"))
    monkeypatch.setattr(tasks, "publish_github", dest("github"))
    monkeypatch.setattr(tasks, "publish_helpdesk", dest("helpdesk"))
    monkeypatch.setattr(tasks.error_rows, "log_error", row)
    return st


def _no_user_anywhere(doc):
    text = json.dumps(doc.data, default=str)
    assert USER not in text and "reporter-user" not in text


class TestTheRecordIsWrittenAsAdministrator:
    def test_a_new_record_and_its_row(self, site):
        from raven_ai_agent.bug_reporter import tasks

        tasks.publish_bug(dict(PAYLOAD))
        assert len(site.docs) == 1
        doc = site.docs[0]
        assert doc.events[0] == ("insert", ADMIN)
        assert doc.data["owner"] == doc.data["modified_by"] == ADMIN
        (occ,) = doc.data["occurrences"]
        assert occ["owner"] == occ["modified_by"] == ADMIN
        assert occ["user"] == "" and occ["query_excerpt"] == ""
        _no_user_anywhere(doc)

    def test_the_url_updates_and_destinations_run_as_administrator(self, site):
        from raven_ai_agent.bug_reporter import tasks

        tasks.publish_bug(dict(PAYLOAD))
        doc = site.docs[0]
        db_sets = [e for e in doc.events if e[0] == "db_set"]
        assert db_sets and all(e[2] == ADMIN for e in db_sets)
        assert site.destinations == [("github", ADMIN), ("helpdesk", ADMIN)]

    def test_a_repeat_is_saved_as_administrator(self, site):
        from raven_ai_agent.bug_reporter import tasks

        old = BugDoc(
            site,
            {
                "name": "BUG-0009",
                "fingerprint": "fp-r3",
                "severity": "Medium",
                "occurrence_count": 1,
                "last_seen_at": None,
            },
        )
        old.data["owner"] = ADMIN
        site.existing = old
        tasks.publish_bug(dict(PAYLOAD))
        assert ("save", ADMIN) in old.events
        assert old.data["modified_by"] == ADMIN
        assert all(r["modified_by"] == ADMIN for r in old.data["occurrences"])
        _no_user_anywhere(old)

    def test_the_session_user_is_restored(self, site):
        from raven_ai_agent.bug_reporter import tasks

        tasks.publish_bug(dict(PAYLOAD))
        assert site.session.user == USER
        assert site.set_user_calls == [ADMIN, USER]

    def test_restored_and_the_failure_row_as_administrator_when_the_job_fails(
        self, site, monkeypatch
    ):
        from raven_ai_agent.bug_reporter import tasks

        def boom(payload):
            raise RuntimeError("worker broke")

        monkeypatch.setattr(tasks, "_do_publish", boom)
        tasks.publish_bug(dict(PAYLOAD))
        assert site.session.user == USER and site.set_user_calls == [ADMIN, USER]
        assert len(site.rows) == 1 and site.rows[0][1] == ADMIN

    def test_restored_when_even_the_failure_row_fails(self, site, monkeypatch):
        from raven_ai_agent.bug_reporter import tasks

        def boom(payload):
            raise RuntimeError("worker broke")

        def row_boom(**kw):
            raise RuntimeError("no row either")

        monkeypatch.setattr(tasks, "_do_publish", boom)
        monkeypatch.setattr(tasks.error_rows, "log_error", row_boom)
        tasks.publish_bug(dict(PAYLOAD))
        assert site.session.user == USER

    def test_restored_when_something_escapes(self, site, monkeypatch):
        from raven_ai_agent.bug_reporter import tasks

        class Escapes(BaseException):
            pass

        def boom(payload):
            raise Escapes()

        monkeypatch.setattr(tasks, "_do_publish", boom)
        with pytest.raises(Escapes):
            tasks.publish_bug(dict(PAYLOAD))
        assert site.session.user == USER


class TestNoFieldCanNameTheUser:
    """Every field of both DocTypes that could hold a user, checked."""

    @staticmethod
    def _fields(name):
        with open(os.path.join(DOCTYPES, name, f"{name}.json")) as fh:
            return json.load(fh)["fields"]

    def test_no_link_to_user_and_the_only_user_field_is_written_empty(self, site):
        from raven_ai_agent.bug_reporter import tasks

        userish = []
        for name in ("raven_agent_bug", "raven_agent_bug_occurrence"):
            for f in self._fields(name):
                if (
                    f.get("options") == "User"
                    or "user" in f["fieldname"]
                    or f["fieldtype"] in ("Link", "Dynamic Link", "Table MultiSelect")
                ):
                    userish.append((name, f["fieldname"], f["fieldtype"]))
        assert userish == [("raven_agent_bug_occurrence", "user", "Data")]
        tasks.publish_bug(dict(PAYLOAD))
        assert site.docs[0].data["occurrences"][0]["user"] == ""
