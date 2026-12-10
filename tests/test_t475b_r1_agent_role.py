"""TASKS-475b ruling 1: the file-extraction and memory-consolidation APIs
require the ``AI Agent User`` role (or System Manager).

The whitelisted entries are ``po_extractor.extract_po_from_attachment``,
``po_extractor.manual_extract`` and ``consolidation_agent.
consolidate_all_users``. The rule:

- the role is checked FIRST: before the ``enabled`` switch, before any
  settings or secret read, before any enqueue or document read;
- a caller holding neither role gets ``frappe.PermissionError`` (HTTP 403)
  with a sentence in English and Spanish, and no Error Log row, no settings
  read, no job, no provider call;
- roles that cannot be read count as not held;
- consolidation covers only the caller's own memory notes (AI Memory
  ``user`` = caller) unless the caller is a System Manager; naming another
  user is refused (403); the run carries the scope and cannot widen it;
- the role is shipped as a fixture (``fixtures/role.json`` and the
  ``fixtures`` hook, filtered to that one name); ``IoT Ollama Settings``
  stays in the hook;
- the File hook and the job body check no role (the ruling keeps them as
  they are this round).

DB-free (tests/conftest.py mocks frappe). The provider is a stub served by
``providers.get_provider``; the OpenAI SDK client, ``requests`` and
``httpx`` are recorders that fail the test if used. No test opens a socket.
"""

import ast
import json
import os
import types
from unittest.mock import MagicMock

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PKG = os.path.join(ROOT, "raven_ai_agent")
ROLE = "AI Agent User"
SM = "System Manager"
ME = "me@x.invalid"
OTHER = "other@x.invalid"
SET_KEY = "sk-minimax-TEST-R1-0815"
OFF_ERROR = "AI_AGENT_DISABLED"


class SettingsDoc:
    def __init__(self):
        self.values = {
            "enabled": 1,
            "default_provider": "minimax",
            "fallback_provider": "",
            "minimax_api_key": "*" * 8,
            "max_tokens": 900,
        }
        self.gets = []
        self.password_reads = []

    def get(self, field, default=None):
        self.gets.append(field)
        return self.values.get(field, default)

    def get_password(self, field, raise_exception=True):
        self.password_reads.append(field)
        return SET_KEY

    def __getattr__(self, field):
        if field.startswith("__"):
            raise AttributeError(field)
        return self.get(field)


class StubProvider:
    default_model = "stub-model"

    def __init__(self):
        self.answers = []
        self.calls = []

    def chat(
        self, messages, model=None, temperature=0.3, max_tokens=2000, stream=False
    ):
        self.calls.append(messages)
        return self.answers.pop(0) if self.answers else "{}"


@pytest.fixture()
def fm(monkeypatch):
    """Frappe as these APIs see it, every read recorded; the caller holds
    the roles in ``fm._r1.roles`` (a list, or an exception to raise)."""
    import frappe

    state = types.SimpleNamespace(
        roles=[ROLE], enabled=1, switch_raises=False, single_value_reads=[]
    )
    doc = SettingsDoc()

    def get_roles(username=None):
        if isinstance(state.roles, BaseException):
            raise state.roles
        return state.roles

    def gsv(doctype, field, *a, **kw):
        state.single_value_reads.append((doctype, field))
        if state.switch_raises:
            raise RuntimeError("db gone")
        return {"enabled": state.enabled}.get(field)

    saved = []

    class MemoryDoc:
        def __init__(self, name):
            self.name = name

        def save(self, **kw):
            saved.append(self.name)

    def get_doc(dt, *a, **kw):
        if dt == "AI Agent Settings":
            return doc
        if dt == "AI Memory" and a:
            return MemoryDoc(a[0])
        return MagicMock(name=f"doc {dt}")

    monkeypatch.setattr(
        frappe, "get_roles", MagicMock(side_effect=get_roles), raising=False
    )
    monkeypatch.setattr(
        frappe, "session", types.SimpleNamespace(user=ME), raising=False
    )
    monkeypatch.setattr(
        frappe, "logger", MagicMock(return_value=MagicMock()), raising=False
    )
    monkeypatch.setattr(frappe, "log_error", MagicMock(name="log_error"), raising=False)
    monkeypatch.setattr(frappe, "enqueue", MagicMock(name="enqueue"), raising=False)
    monkeypatch.setattr(frappe, "msgprint", MagicMock(name="msgprint"), raising=False)
    monkeypatch.setattr(
        frappe, "get_list", MagicMock(name="get_list", return_value=[]), raising=False
    )
    monkeypatch.setattr(
        frappe, "get_all", MagicMock(name="get_all", return_value=[]), raising=False
    )
    monkeypatch.setattr(
        frappe, "get_single", MagicMock(return_value=doc), raising=False
    )
    monkeypatch.setattr(
        frappe, "get_doc", MagicMock(side_effect=get_doc), raising=False
    )
    monkeypatch.setattr(frappe.db, "get_single_value", MagicMock(side_effect=gsv))
    monkeypatch.setattr(frappe.db, "commit", MagicMock(name="commit"))
    monkeypatch.setattr(frappe, "conf", {"api_key": "sk-conf-TEST"}, raising=False)
    # TASKS-475c ruling 2: the caller may read the File and the Sales Order
    # (the read-permission rules are in test_t475c_r12_extraction.py).
    monkeypatch.setattr(
        frappe, "has_permission", MagicMock(return_value=True), raising=False
    )
    # TASKS-475d ruling 2: and the File is attached to that Sales Order (the
    # attachment rules are in test_t475d_r2_extraction_write.py).
    from raven_ai_agent.api import agent_role

    monkeypatch.setattr(agent_role, "is_attached_to", lambda *a: True)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-env-TEST-R1")
    frappe._r1 = types.SimpleNamespace(state=state, doc=doc, saved=saved)
    return frappe


@pytest.fixture()
def no_sdk(monkeypatch):
    import httpx
    import openai
    import requests

    used = []

    class Refused:
        def __init__(self, *a, **kw):
            used.append("openai.OpenAI")
            raise AssertionError("an OpenAI SDK client was built")

    def refused(name):
        def _f(*a, **kw):
            used.append(name)
            raise AssertionError(f"{name} was called")

        return _f

    monkeypatch.setattr(openai, "OpenAI", Refused)
    monkeypatch.setattr(requests, "get", refused("requests.get"))
    monkeypatch.setattr(requests, "post", refused("requests.post"))
    monkeypatch.setattr(httpx.Client, "send", refused("httpx.Client.send"))
    return used


@pytest.fixture()
def provider(monkeypatch):
    import raven_ai_agent.providers as providers

    stub = StubProvider()
    stub.built = []

    def get_provider(name, settings):
        stub.built.append(name)
        return stub

    monkeypatch.setattr(providers, "get_provider", get_provider)
    return stub


def _extract(fm):
    from raven_ai_agent.api import po_extractor

    return po_extractor.extract_po_from_attachment("FILE-1", "SO-1")


def _manual(fm):
    from raven_ai_agent.api import po_extractor

    return po_extractor.manual_extract("SO-1")


def _consolidate(fm, **kw):
    from raven_ai_agent.api import consolidation_agent

    return consolidation_agent.consolidate_all_users(**kw)


APIS = {"extract": _extract, "manual": _manual, "consolidate": _consolidate}


def _nothing_happened(fm, no_sdk, provider=None):
    assert fm._r1.state.single_value_reads == [], "the switch was read"
    assert not fm.get_single.called, "AI Agent Settings was read"
    assert not fm._r1.doc.password_reads and not fm._r1.doc.gets
    assert not fm.get_doc.called and not fm.get_list.called and not fm.get_all.called
    assert not fm.enqueue.called, "a job was queued"
    assert not fm.log_error.called, "an Error Log row was written"
    assert not no_sdk
    if provider is not None:
        assert not provider.calls and not provider.built


def _assert_403(exc_info):
    import frappe

    assert exc_info.type is frappe.PermissionError
    assert getattr(exc_info.value, "http_status_code", None) == 403
    text = str(exc_info.value)
    assert "AI Agent User" in text
    assert "You need" in text and "Necesita" in text  # English and Spanish


# ------------------------------------------------------------ the role ----
class TestRefusedWithoutTheRole:
    @pytest.mark.parametrize("api", sorted(APIS))
    @pytest.mark.parametrize(
        "roles",
        [[], ["Guest"], ["All", "Guest"], ["Sales User", "Stock User", "All"]],
        ids=["none", "guest", "all-guest", "other-roles"],
    )
    def test_403_and_nothing_read(self, fm, no_sdk, provider, api, roles):
        fm._r1.state.roles = roles
        with pytest.raises(Exception) as exc:
            APIS[api](fm)
        _assert_403(exc)
        _nothing_happened(fm, no_sdk, provider)

    @pytest.mark.parametrize("api", sorted(APIS))
    @pytest.mark.parametrize(
        "roles",
        [
            RuntimeError("no session"),
            None,
            "AI Agent User",
            {"AI Agent User": 1},
            MagicMock(),
        ],
        ids=["raises", "none", "a-string", "a-dict", "a-mock"],
    )
    def test_roles_that_cannot_be_read_count_as_not_held(
        self, fm, no_sdk, provider, api, roles
    ):
        fm._r1.state.roles = roles
        with pytest.raises(Exception) as exc:
            APIS[api](fm)
        _assert_403(exc)
        _nothing_happened(fm, no_sdk, provider)

    @pytest.mark.parametrize("api", sorted(APIS))
    def test_a_role_list_entry_that_is_not_a_name_is_not_a_role(
        self, fm, no_sdk, provider, api
    ):
        """An entry that is not a string (here one equal to anything) is
        not read as a role name."""

        class EqualsAnything:
            def __eq__(self, other):
                return True

            def __hash__(self):
                return hash("AI Agent User")

        fm._r1.state.roles = [EqualsAnything()]
        with pytest.raises(Exception) as exc:
            APIS[api](fm)
        _assert_403(exc)
        _nothing_happened(fm, no_sdk, provider)

    @pytest.mark.parametrize("api", sorted(APIS))
    def test_the_role_is_checked_before_the_switch(self, fm, no_sdk, provider, api):
        """A switch that cannot be read would write a row: none is written,
        so the refusal came first."""
        fm._r1.state.roles = []
        fm._r1.state.switch_raises = True
        with pytest.raises(Exception) as exc:
            APIS[api](fm)
        _assert_403(exc)
        _nothing_happened(fm, no_sdk, provider)

    @pytest.mark.parametrize("api", sorted(APIS))
    def test_the_refusal_is_shown_in_both_languages(self, fm, no_sdk, api):
        fm._r1.state.roles = []
        with pytest.raises(Exception):
            APIS[api](fm)
        assert fm.msgprint.call_count == 1
        shown = fm.msgprint.call_args.args[0]
        assert "You need" in shown and "Necesita" in shown

    def test_a_refusal_whose_message_cannot_be_shown_is_still_403(self, fm, no_sdk):
        fm._r1.state.roles = []
        fm.msgprint.side_effect = RuntimeError("no message log")
        with pytest.raises(Exception) as exc:
            _manual(fm)
        _assert_403(exc)


class TestPassesWithTheRole:
    @pytest.mark.parametrize("api", sorted(APIS))
    @pytest.mark.parametrize(
        "roles",
        [[ROLE], [SM], ["All", ROLE, "Sales User"], [SM, ROLE]],
        ids=["agent-user", "system-manager", "agent-among-others", "both"],
    )
    def test_the_switch_is_reached(self, fm, no_sdk, provider, api, roles):
        """With the role the call goes on to the switch, which is off here."""
        fm._r1.state.roles = roles
        fm._r1.state.enabled = 0
        out = APIS[api](fm)
        assert out["error"] == OFF_ERROR and out["success"] is False
        assert fm._r1.state.single_value_reads == [("AI Agent Settings", "enabled")]
        assert not fm.enqueue.called and not provider.calls and not no_sdk

    def test_manual_extract_queues_the_job_body(self, fm, no_sdk):
        fm.get_list.return_value = [
            types.SimpleNamespace(name="FILE-1", file_url="/f.pdf")
        ]
        out = _manual(fm)
        assert out["status"] == "queued"
        assert fm.enqueue.call_count == 1
        assert (
            fm.enqueue.call_args.args[0]
            == "raven_ai_agent.api.po_extractor.run_po_extraction"
        )

    def test_extract_runs_the_job_body(self, fm, no_sdk, monkeypatch):
        from raven_ai_agent.api import po_extractor

        body = MagicMock(return_value={"status": "x"})
        monkeypatch.setattr(po_extractor, "run_po_extraction", body)
        assert _extract(fm) == {"status": "x"}
        body.assert_called_once_with("FILE-1", "SO-1")

    def test_extract_without_the_role_never_reaches_the_job_body(
        self, fm, no_sdk, monkeypatch
    ):
        from raven_ai_agent.api import po_extractor

        body = MagicMock(return_value={"status": "x"})
        monkeypatch.setattr(po_extractor, "run_po_extraction", body)
        fm._r1.state.roles = ["Sales User"]
        with pytest.raises(Exception) as exc:
            _extract(fm)
        _assert_403(exc)
        assert not body.called


# ---------------------------------------------------- consolidation scope ----
def _mem(name, user, i=0):
    return {
        "name": name,
        "user": user,
        "content": f"note {name}",
        "importance_score": 0.5,
        "entities": "e",
        "topics": "t",
    }


def _mine_and_others():
    return [
        _mem("MEM-A1", ME),
        _mem("MEM-B1", OTHER),
        _mem("MEM-A2", ME),
        _mem("MEM-B2", OTHER),
        _mem("MEM-A3", ME),
        _mem("MEM-B3", OTHER),
    ]


def _filters(fm):
    assert fm.get_list.call_count == 1
    call = fm.get_list.call_args
    assert call.args[0] == "AI Memory"
    return call.kwargs["filters"]


class TestConsolidationScope:
    def test_a_role_holder_gets_only_own_notes_in_the_query(self, fm, no_sdk, provider):
        _consolidate(fm)
        assert _filters(fm) == {"consolidated": 0, "user": ME}

    def test_a_role_holder_naming_self_is_the_same(self, fm, no_sdk, provider):
        _consolidate(fm, user=ME)
        assert _filters(fm) == {"consolidated": 0, "user": ME}

    @pytest.mark.parametrize("roles", [[ROLE], ["All", ROLE]])
    def test_a_role_holder_naming_another_user_is_refused(
        self, fm, no_sdk, provider, roles
    ):
        fm._r1.state.roles = roles
        with pytest.raises(Exception) as exc:
            _consolidate(fm, user=OTHER)
        assert exc.type is fm.PermissionError
        assert exc.value.http_status_code == 403
        text = str(exc.value)
        assert "Only a System Manager" in text and "Solo un System Manager" in text
        _nothing_happened(fm, no_sdk, provider)

    def test_a_session_without_a_user_is_refused(self, fm, no_sdk, provider):
        fm.session = types.SimpleNamespace(user=None)
        with pytest.raises(Exception) as exc:
            _consolidate(fm)
        _assert_403(exc)
        _nothing_happened(fm, no_sdk, provider)

    def test_rows_of_other_users_never_reach_the_run(self, fm, no_sdk, provider):
        """get_list hands back other users' rows anyway (a query that
        ignored its filter): none is read, sent or marked."""
        fm.get_list.return_value = _mine_and_others()
        provider.answers = [json.dumps({"insights": []})]
        out = _consolidate(fm)
        assert out["status"] == "completed"
        assert out["users_processed"] == 1 and out["memories_processed"] == 3
        assert sorted(fm._r1.saved) == ["MEM-A1", "MEM-A2", "MEM-A3"]
        assert len(provider.calls) == 1
        prompt = json.dumps(provider.calls[0])
        assert "note MEM-A1" in prompt and "MEM-B" not in prompt

    def test_only_other_users_rows_coming_back_does_nothing(self, fm, no_sdk, provider):
        fm.get_list.return_value = [_mem("MEM-B1", OTHER), _mem("MEM-B2", OTHER)]
        out = _consolidate(fm)
        assert out == {"status": "no_memories", "processed": 0}
        assert fm._r1.saved == [] and not provider.calls

    def test_the_insight_is_stored_for_the_caller(self, fm, no_sdk, provider):
        fm.get_list.return_value = _mine_and_others()
        provider.answers = [
            json.dumps(
                {"insights": [{"title": "T", "description": "D", "confidence": 0.9}]}
            )
        ]
        stored = []
        real = fm.get_doc.side_effect

        def get_doc(dt, *a, **kw):
            if isinstance(dt, dict):
                stored.append(dt)
                return MagicMock()
            return real(dt, *a, **kw)

        fm.get_doc.side_effect = get_doc
        _consolidate(fm)
        assert [d["user"] for d in stored] == [ME]

    def test_a_system_manager_covers_every_user(self, fm, no_sdk, provider):
        fm._r1.state.roles = [SM]
        fm.get_list.return_value = _mine_and_others()
        provider.answers = [json.dumps({"insights": []}), json.dumps({"insights": []})]
        out = _consolidate(fm)
        assert _filters(fm) == {"consolidated": 0}
        assert out["users_processed"] == 2 and out["memories_processed"] == 6
        assert len(fm._r1.saved) == 6

    def test_a_system_manager_may_name_any_user(self, fm, no_sdk, provider):
        fm._r1.state.roles = [SM]
        fm.get_list.return_value = _mine_and_others()
        provider.answers = [json.dumps({"insights": []})]
        out = _consolidate(fm, user=OTHER)
        assert _filters(fm) == {"consolidated": 0, "user": OTHER}
        assert sorted(fm._r1.saved) == ["MEM-B1", "MEM-B2", "MEM-B3"]
        assert out["users_processed"] == 1

    def test_the_scheduled_job_still_covers_every_user(self, fm, no_sdk, provider):
        """The background job is not a whitelisted API: no role, all users."""
        from raven_ai_agent.api import consolidation_agent

        fm._r1.state.roles = []
        fm.get_list.return_value = _mine_and_others()
        out = consolidation_agent.run_consolidation_job()
        assert _filters(fm) == {"consolidated": 0}
        assert out["users_processed"] == 2

    def test_a_scoped_run_drops_other_users_rows_itself(self, fm, no_sdk, provider):
        """The run carries the scope: ConsolidationAgent.run_consolidation
        given a user touches only that user's rows."""
        from raven_ai_agent.api.consolidation_agent import ConsolidationAgent

        fm.get_list.return_value = _mine_and_others()
        out = ConsolidationAgent(user=ME).run_consolidation(user=ME)
        assert _filters(fm) == {"consolidated": 0, "user": ME}
        assert sorted(fm._r1.saved) == ["MEM-A1", "MEM-A2", "MEM-A3"]
        assert out["users_processed"] == 1


# ------------------------------------------------- hook and job unchanged ----
class TestHookAndJobCheckNoRole:
    """Not whitelisted APIs. TASKS-475c ruling 1 then gave the File hook a
    role check (test_t475c_r12_extraction.py); the job body still has none."""

    def test_the_file_hook_queues_nothing_for_a_user_without_the_role(self, fm, no_sdk):
        from raven_ai_agent.api import po_extractor

        fm._r1.state.roles = []
        f = types.SimpleNamespace(
            name="FILE-1",
            file_url="/private/files/po-1.pdf",
            attached_to_doctype="Sales Order",
            attached_to_name="SO-1",
        )
        po_extractor.on_file_added(f, "after_insert")
        # TASKS-475c ruling 1: the uploader without the role queues nothing
        assert fm.enqueue.call_count == 0
        assert fm.get_roles.called

    def test_the_job_body_checks_no_role(self, fm, no_sdk):
        from raven_ai_agent.api import po_extractor

        fm._r1.state.roles = []
        fm._r1.state.enabled = 0
        out = po_extractor.run_po_extraction("FILE-1", "SO-1")
        assert out["error"] == OFF_ERROR
        assert not fm.get_roles.called

    def test_the_job_body_is_not_whitelisted(self):
        tree = ast.parse(open(os.path.join(PKG, "api", "po_extractor.py")).read())
        decorated = {
            n.name: [ast.unparse(d) for d in n.decorator_list]
            for n in tree.body
            if isinstance(n, ast.FunctionDef)
        }
        assert decorated["run_po_extraction"] == []
        # TASKS-490 review 4: one retry episode per request, under the whitelist
        assert decorated["extract_po_from_attachment"] == [
            "frappe.whitelist()",
            "retry.one_episode",
        ]
        assert decorated["manual_extract"] == ["frappe.whitelist()"]


# ------------------------------------------------------------- fixture ----
def _hook_fixtures():
    tree = ast.parse(open(os.path.join(PKG, "hooks.py")).read())
    found = [
        n.value
        for n in tree.body
        if isinstance(n, ast.Assign)
        and any(getattr(t, "id", None) == "fixtures" for t in n.targets)
    ]
    assert len(found) == 1, "one fixtures assignment"
    return ast.literal_eval(found[0])


class TestRoleFixture:
    def test_the_file_holds_exactly_the_one_role(self):
        with open(os.path.join(PKG, "fixtures", "role.json")) as fh:
            docs = json.load(fh)
        assert isinstance(docs, list) and len(docs) == 1
        d = docs[0]
        assert d["doctype"] == "Role"
        assert d["name"] == d["role_name"] == ROLE
        assert d["desk_access"] == 1 and d["disabled"] == 0
        assert d["two_factor_auth"] == 0 and d["is_custom"] == 0
        assert not d.get("home_page") and not d.get("restrict_to_domain")
        # no child tables, no permissions on any DocType
        assert not any(isinstance(v, (list, dict)) for v in d.values())

    def test_the_only_fixture_file_besides_is_none(self):
        assert sorted(os.listdir(os.path.join(PKG, "fixtures"))) == ["role.json"]

    def test_the_hook_lists_the_role_filtered_to_its_name(self):
        fixtures = _hook_fixtures()
        roles = [
            f
            for f in fixtures
            if isinstance(f, dict) and f.get("dt", f.get("doctype")) == "Role"
        ]
        assert roles == [{"dt": "Role", "filters": [["name", "in", [ROLE]]]}]
        assert "Role" not in [f for f in fixtures if isinstance(f, str)]

    def test_the_iot_ollama_settings_entry_stays(self):
        assert "IoT Ollama Settings" in _hook_fixtures()

    def test_the_code_names_the_fixture_role(self):
        from raven_ai_agent.api import agent_role

        assert agent_role.AGENT_ROLE == ROLE and agent_role.SYSTEM_MANAGER == SM
