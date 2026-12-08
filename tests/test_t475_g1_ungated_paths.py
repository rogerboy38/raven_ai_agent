"""TASKS-475 G.1: the PO extractor and the memory consolidation obey the switch.

VM3 (A1) found two AI paths that did not ask ``AI Agent Settings.enabled``
and read the old ``api_key`` secret (plus ``base_url``) that the DocType no
longer has, so they could call OpenAI with a secret still stored on a site:

- the PO extractor: ``po_extractor.on_file_added`` runs on every File insert
  (hooks.py doc_events) and queues ``extract_po_from_attachment``, which
  builds ``MultimodalIngest``;
- the whitelisted memory consolidation ``consolidation_agent.
  consolidate_all_users`` (and ``run_consolidation_job`` /
  ``ConsolidationAgent.run_consolidation``).

The rule:

- both ask ``enabled`` before any settings or secret read; 0 does nothing;
  a switch that cannot be read writes one Error Log row (E.4) and does
  nothing;
- neither reads the old ``api_key`` secret or ``base_url``, the environment
  or site config; switched on they use the providers as set through
  ``llm_call.call_llm`` (each failure one logged row, E.5).

``EnhancedSearch`` read the same old secret for a client it never used; it
now reads nothing.

DB-free (tests/conftest.py mocks frappe). The provider is a stub served by
``providers.get_provider``; the OpenAI SDK client, ``requests`` and
``httpx`` are replaced by recorders that fail the test if they are built or
called. No test opens a socket.
"""

import json
import os
import re
import types
from unittest.mock import MagicMock

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
API = os.path.join(ROOT, "raven_ai_agent", "api")
SETTINGS_ROW = "AI Agent Settings could not be read"
PROVIDER_ROW = "AI provider error (minimax)"
OLD_SECRET = "sk-OLD-api-key-TEST-4711"
SET_KEY = "sk-minimax-TEST-0815"
OFF_ERROR = "AI_AGENT_DISABLED"


class SettingsDoc:
    """AI Agent Settings as ``frappe.get_single`` returns it, recording reads.

    It still holds the OLD ``api_key`` secret and ``base_url`` a site may
    have kept, so a read of either is seen.
    """

    def __init__(self):
        self.values = {
            "enabled": 1,
            "default_provider": "minimax",
            "fallback_provider": "",
            "minimax_api_key": "*" * 8,
            "api_key": "*" * 8,
            "base_url": "https://old.provider.invalid/v1",
            "max_tokens": 900,
        }
        self.secrets = {"minimax_api_key": SET_KEY, "api_key": OLD_SECRET}
        self.gets = []
        self.password_reads = []

    def get(self, field, default=None):
        self.gets.append(field)
        return self.values.get(field, default)

    def get_password(self, field, raise_exception=True):
        self.password_reads.append(field)
        return self.secrets.get(field)

    def __getattr__(self, field):
        if field.startswith("__"):
            raise AttributeError(field)
        return self.get(field)


class StubProvider:
    default_model = "stub-model"

    def __init__(self, answers):
        self.answers = answers
        self.calls = []

    def chat(
        self, messages, model=None, temperature=0.3, max_tokens=2000, stream=False
    ):
        self.calls.append(
            {"messages": messages, "model": model, "max_tokens": max_tokens}
        )
        answer = self.answers.pop(0) if self.answers else "{}"
        if isinstance(answer, BaseException):
            raise answer
        return answer


class HTTP404(Exception):
    status_code = 404


@pytest.fixture()
def fm(monkeypatch):
    """Frappe as these paths see it, with every read recorded."""
    import frappe

    state = {"enabled": 1, "raise": False}
    single_value_reads = []
    doc = SettingsDoc()

    def gsv(doctype, field, *a, **kw):
        single_value_reads.append((doctype, field))
        if state["raise"]:
            raise RuntimeError("db gone")
        return {"enabled": state["enabled"]}.get(field)

    def get_single(doctype):
        assert doctype == "AI Agent Settings", doctype
        if state.get("load_raise"):
            raise RuntimeError("settings document gone")
        return doc

    monkeypatch.setattr(
        frappe, "logger", MagicMock(return_value=MagicMock()), raising=False
    )
    monkeypatch.setattr(frappe, "log_error", MagicMock(name="log_error"), raising=False)
    monkeypatch.setattr(frappe, "enqueue", MagicMock(name="enqueue"), raising=False)
    monkeypatch.setattr(frappe, "msgprint", MagicMock(name="msgprint"), raising=False)
    monkeypatch.setattr(frappe, "get_list", MagicMock(return_value=[]), raising=False)
    monkeypatch.setattr(
        frappe, "get_single", MagicMock(side_effect=get_single), raising=False
    )
    # get_doc hands back the settings doc too (the old code's read); any
    # other document is a plain mock
    monkeypatch.setattr(
        frappe,
        "get_doc",
        MagicMock(
            name="get_doc",
            side_effect=lambda dt, *a, **k: doc
            if dt == "AI Agent Settings"
            else MagicMock(),
        ),
        raising=False,
    )
    monkeypatch.setattr(frappe.db, "get_single_value", MagicMock(side_effect=gsv))
    monkeypatch.setattr(frappe, "conf", {"api_key": "sk-conf-TEST"}, raising=False)
    # TASKS-475b ruling 1: the caller holds the agent role (the role rules
    # themselves are in test_t475b_r1_agent_role.py).
    monkeypatch.setattr(
        frappe, "get_roles", MagicMock(return_value=["AI Agent User"]), raising=False
    )
    monkeypatch.setattr(
        frappe, "session", types.SimpleNamespace(user="u@x.invalid"), raising=False
    )
    # TASKS-475c ruling 2: the caller may read the File and the Sales Order.
    monkeypatch.setattr(
        frappe, "has_permission", MagicMock(return_value=True), raising=False
    )
    # TASKS-475d ruling 2: and the File is attached to that Sales Order (the
    # attachment rules are in test_t475d_r2_extraction_write.py).
    from raven_ai_agent.api import agent_role

    monkeypatch.setattr(agent_role, "is_attached_to", lambda *a: True)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-env-TEST-1234")
    frappe._t475 = types.SimpleNamespace(
        state=state, doc=doc, single_value_reads=single_value_reads
    )
    return frappe


@pytest.fixture()
def no_sdk(monkeypatch):
    """Every SDK and HTTP client a recorder that fails if it is used."""
    import httpx
    import openai
    import requests

    built = []

    class Refused:
        def __init__(self, *a, **kw):
            built.append(("openai.OpenAI", kw))
            raise AssertionError("an OpenAI SDK client was built")

    def refused(name):
        def _f(*a, **kw):
            built.append((name, a, kw))
            raise AssertionError(f"{name} was called")

        return _f

    monkeypatch.setattr(openai, "OpenAI", Refused)
    monkeypatch.setattr(requests, "get", refused("requests.get"))
    monkeypatch.setattr(requests, "post", refused("requests.post"))
    monkeypatch.setattr(httpx.Client, "send", refused("httpx.Client.send"))
    return built


@pytest.fixture()
def provider(monkeypatch):
    """The provider as set, served to call_llm by providers.get_provider."""
    import raven_ai_agent.providers as providers

    stub = StubProvider([])
    built = []

    def get_provider(name, settings):
        built.append((name, dict(settings)))
        return stub

    monkeypatch.setattr(providers, "get_provider", get_provider)
    stub.built = built
    return stub


def _rows(fm, title=None):
    out = []
    for c in fm.log_error.call_args_list:
        t = c.kwargs.get("title", c.args[0] if c.args else None)
        if title is None or t == title:
            out.append(c)
    return out


def _settings_touched(fm):
    return fm.get_single.called or fm.get_doc.called or fm._t475.doc.password_reads


def _pdf_file(**kw):
    fields = dict(
        name="FILE-9",
        file_url="/private/files/po-9.pdf",
        attached_to_doctype="Sales Order",
        attached_to_name="SO-9",
    )
    fields.update(kw)
    return types.SimpleNamespace(**fields)


# --------------------------------------------------------- PO extractor ----
class TestPOExtractorFileHook:
    @pytest.mark.parametrize("value", [0, "0", None])
    def test_off_queues_nothing_and_reads_only_the_switch(self, fm, no_sdk, value):
        from raven_ai_agent.api import po_extractor

        fm._t475.state["enabled"] = value
        po_extractor.on_file_added(_pdf_file(), "after_insert")
        assert not fm.enqueue.called
        assert not fm.msgprint.called
        assert fm._t475.single_value_reads == [("AI Agent Settings", "enabled")]
        assert not _settings_touched(fm)
        assert not fm.log_error.called and not no_sdk

    def test_on_queues_the_extraction_once(self, fm, no_sdk):
        from raven_ai_agent.api import po_extractor

        po_extractor.on_file_added(_pdf_file(), "after_insert")
        assert fm.enqueue.call_count == 1
        # TASKS-475b ruling 1: the job body, not the whitelisted entry
        assert fm.enqueue.call_args.args[0] == (
            "raven_ai_agent.api.po_extractor.run_po_extraction"
        )
        assert not _settings_touched(fm) and not no_sdk

    def test_unreadable_switch_writes_one_row_and_queues_nothing(self, fm, no_sdk):
        from raven_ai_agent.api import po_extractor

        fm._t475.state["raise"] = True
        po_extractor.on_file_added(_pdf_file(), "after_insert")
        assert not fm.enqueue.called
        assert len(_rows(fm)) == 1 and len(_rows(fm, SETTINGS_ROW)) == 1

    @pytest.mark.parametrize(
        "kw",
        [
            dict(file_url="/files/photo.png"),
            dict(file_url=""),
            dict(attached_to_doctype="Purchase Order"),
            dict(attached_to_doctype=None),
        ],
    )
    def test_other_files_read_no_settings_at_all(self, fm, no_sdk, kw):
        from raven_ai_agent.api import po_extractor

        fm._t475.state["raise"] = True  # a read would write a row
        po_extractor.on_file_added(_pdf_file(**kw), "after_insert")
        assert fm._t475.single_value_reads == []
        assert not fm.enqueue.called and not fm.log_error.called


class TestPOExtractionJob:
    @pytest.mark.parametrize("value", [0, "0"])
    def test_off_reads_nothing_and_touches_no_sales_order(self, fm, no_sdk, value):
        from raven_ai_agent.api import po_extractor

        fm._t475.state["enabled"] = value
        out = po_extractor.extract_po_from_attachment("FILE-9", "SO-9")
        assert out["error"] == OFF_ERROR and out["success"] is False
        assert not _settings_touched(fm)
        assert not fm.log_error.called and not no_sdk

    def test_manual_extract_off_queues_nothing(self, fm, no_sdk):
        from raven_ai_agent.api import po_extractor

        fm._t475.state["enabled"] = 0
        out = po_extractor.manual_extract("SO-9")
        assert out["error"] == OFF_ERROR
        assert not fm.get_list.called and not fm.enqueue.called

    def test_unreadable_switch_in_the_job_writes_one_row(self, fm, no_sdk):
        from raven_ai_agent.api import po_extractor

        fm._t475.state["raise"] = True
        out = po_extractor.extract_po_from_attachment("FILE-9", "SO-9")
        assert out["error"] == "AI_SETTINGS_UNREADABLE"
        assert len(_rows(fm)) == 1 and len(_rows(fm, SETTINGS_ROW)) == 1
        assert not fm.get_doc.called


class TestMultimodalIngest:
    def test_off_reads_no_settings_and_answers_off(self, fm, no_sdk, provider):
        from raven_ai_agent.api import ai_settings
        from raven_ai_agent.api.multimodal_ingest import MultimodalIngest

        fm._t475.state["enabled"] = 0
        ingest = MultimodalIngest(user="u@x.invalid")
        out = ingest.ingest_file("/private/files/po-9.pdf", "application/pdf", "x")
        assert out == {"error": ai_settings.AGENT_DISABLED_REPLY}
        assert ingest._extract_from_text("PO 9", "extract") == out
        assert ingest._process_image("aGk=", "x") == out
        assert not _settings_touched(fm)
        assert not provider.calls and not provider.built and not no_sdk
        assert not fm.log_error.called

    def test_on_uses_the_provider_as_set_through_call_llm(self, fm, no_sdk, provider):
        from raven_ai_agent.api.multimodal_ingest import MultimodalIngest

        provider.answers = [json.dumps({"po_number": "PO-9", "total": 12})]
        ingest = MultimodalIngest(user="u@x.invalid")
        out = ingest._extract_from_text("PO 9 total 12", "extract the PO")
        assert out == {"po_number": "PO-9", "total": 12}
        assert len(provider.calls) == 1
        assert [b[0] for b in provider.built] == ["minimax"]
        assert provider.built[0][1]["minimax_api_key"] == SET_KEY
        # the old secret, base_url, env and site config are never read
        assert "api_key" not in fm._t475.doc.password_reads
        assert "base_url" not in fm._t475.doc.gets
        assert all(OLD_SECRET not in str(v) for v in provider.built[0][1].values())
        assert not no_sdk and not fm.log_error.called

    def test_the_image_path_goes_through_call_llm_too(self, fm, no_sdk, provider):
        from raven_ai_agent.api.multimodal_ingest import MultimodalIngest

        provider.answers = [json.dumps({"summary": "a page"})]
        out = MultimodalIngest(user="u")._process_image("aGk=", "ctx")
        assert out == {"summary": "a page"}
        assert len(provider.calls) == 1 and not no_sdk

    def test_a_provider_failure_is_one_row_and_a_bilingual_answer(
        self, fm, no_sdk, provider
    ):
        from raven_ai_agent.api.multimodal_ingest import MultimodalIngest

        provider.answers = [HTTP404("the provider's own words 9931")]
        out = MultimodalIngest(user="u")._extract_from_text("t", "p")
        rows = _rows(fm, PROVIDER_ROW)
        assert len(rows) == 1 and len(_rows(fm)) == 1
        assert out["error_ref"] in rows[0].kwargs["message"]
        assert "HTTP 404" in rows[0].kwargs["message"]
        assert "9931" not in out["error"] and "9931" not in str(rows[0])
        assert "El proveedor" in out["error"]

    def test_unreadable_settings_write_one_row(self, fm, no_sdk, provider):
        from raven_ai_agent.api.multimodal_ingest import MultimodalIngest

        fm._t475.state["raise"] = True
        ingest = MultimodalIngest(user="u")
        out = ingest.ingest_file("x", "application/pdf")
        assert out["error_ref"] == ingest.error_ref
        assert len(_rows(fm)) == 1 and len(_rows(fm, SETTINGS_ROW)) == 1
        assert not provider.calls and not no_sdk

    def test_settings_that_cannot_load_after_the_switch_write_one_row(
        self, fm, no_sdk, provider
    ):
        from raven_ai_agent.api.multimodal_ingest import MultimodalIngest

        fm._t475.state["load_raise"] = True
        ingest = MultimodalIngest(user="u")
        out = ingest._extract_from_text("t", "p")
        rows = _rows(fm, SETTINGS_ROW)
        assert len(rows) == 1 and len(_rows(fm)) == 1
        assert out["error_ref"] == ingest.error_ref
        assert ingest.error_ref in rows[0].kwargs["message"]
        assert not provider.calls and not no_sdk

    def test_the_job_on_extracts_through_the_provider(
        self, fm, no_sdk, provider, monkeypatch
    ):
        from raven_ai_agent.api import po_extractor
        from raven_ai_agent.api.multimodal_ingest import MultimodalIngest

        provider.answers = [json.dumps({"po_number": "PO-9", "items": []})]
        so = MagicMock(name="so", owner="u@x.invalid")
        so.name = "SO-9"
        file_doc = types.SimpleNamespace(
            file_url="/private/files/po-9.pdf", file_name="po-9.pdf"
        )
        docs = {"File": file_doc, "Sales Order": so}
        fm.get_doc.side_effect = lambda dt, *a, **k: docs.get(dt, fm._t475.doc)
        monkeypatch.setattr(
            MultimodalIngest,
            "_process_pdf_frappe",
            lambda self, url: self._extract_from_text("PO 9", "extract"),
        )
        monkeypatch.setattr(po_extractor, "notify_user", MagicMock())
        monkeypatch.setattr(
            po_extractor.frappe.utils, "now", lambda: "2026-12-07", raising=False
        )
        out = po_extractor.extract_po_from_attachment("FILE-9", "SO-9")
        assert out.get("status") == "success", out
        assert out["data"]["po_number"] == "PO-9"
        assert len(provider.calls) == 1 and not no_sdk
        assert "api_key" not in fm._t475.doc.password_reads


# --------------------------------------------------- memory consolidation ----
def _memories(n=3):
    return [
        {
            "name": f"MEM-{i}",
            "user": "u@x.invalid",
            "content": f"memory {i}",
            "importance_score": 0.5,
            "entities": "e",
            "topics": "t",
        }
        for i in range(n)
    ]


class TestConsolidation:
    def test_building_the_agent_reads_nothing(self, fm, no_sdk):
        from raven_ai_agent.api.consolidation_agent import ConsolidationAgent

        agent = ConsolidationAgent()
        assert agent.client is None
        assert fm._t475.single_value_reads == [] and not _settings_touched(fm)
        assert not no_sdk

    @pytest.mark.parametrize("value", [0, "0", None])
    def test_the_whitelisted_call_off_does_nothing(self, fm, no_sdk, provider, value):
        from raven_ai_agent.api import consolidation_agent

        fm._t475.state["enabled"] = value
        out = consolidation_agent.consolidate_all_users()
        assert out["error"] == OFF_ERROR and out["success"] is False
        assert not fm.get_list.called
        assert not _settings_touched(fm)
        assert not provider.calls and not no_sdk and not fm.log_error.called

    @pytest.mark.parametrize("value", [0, "0"])
    def test_the_job_off_does_nothing(self, fm, no_sdk, provider, value):
        from raven_ai_agent.api import consolidation_agent

        fm._t475.state["enabled"] = value
        out = consolidation_agent.run_consolidation_job()
        assert out == {"status": "disabled", "processed": 0}
        assert not fm.get_list.called and not _settings_touched(fm)
        assert not provider.calls and not no_sdk

    def test_the_whitelisted_call_unreadable_writes_one_row(self, fm, no_sdk, provider):
        from raven_ai_agent.api import consolidation_agent

        fm._t475.state["raise"] = True
        out = consolidation_agent.consolidate_all_users()
        assert out["error"] == "AI_SETTINGS_UNREADABLE"
        assert len(_rows(fm)) == 1 and len(_rows(fm, SETTINGS_ROW)) == 1
        assert not fm.get_list.called and not provider.calls

    def test_the_job_unreadable_writes_one_row(self, fm, no_sdk, provider):
        from raven_ai_agent.api import consolidation_agent

        fm._t475.state["raise"] = True
        out = consolidation_agent.run_consolidation_job()
        assert out == {"status": "disabled", "processed": 0}
        assert len(_rows(fm)) == 1 and not fm.get_list.called

    def test_on_uses_the_provider_as_set_through_call_llm(self, fm, no_sdk, provider):
        from raven_ai_agent.api import consolidation_agent

        insight = {"title": "T", "description": "D", "confidence": 0.9}
        provider.answers = [json.dumps({"insights": [insight]})]
        fm.get_list.return_value = _memories()
        out = consolidation_agent.consolidate_all_users()
        assert out["status"] == "completed" and out["insights_generated"] == 1
        assert len(provider.calls) == 1
        assert [b[0] for b in provider.built] == ["minimax"]
        assert "api_key" not in fm._t475.doc.password_reads
        assert "base_url" not in fm._t475.doc.gets
        assert not no_sdk and not fm.log_error.called

    def test_a_provider_failure_is_one_row_and_no_insight(self, fm, no_sdk, provider):
        from raven_ai_agent.api import consolidation_agent

        provider.answers = [HTTP404("the provider's own words 7731")]
        fm.get_list.return_value = _memories()
        out = consolidation_agent.run_consolidation_job()
        assert out["status"] == "completed" and out["insights_generated"] == 0
        rows = _rows(fm, PROVIDER_ROW)
        assert len(rows) == 1 and len(_rows(fm)) == 1
        assert "7731" not in str(rows[0])

    @pytest.mark.parametrize("entry", ["job", "whitelisted"])
    def test_settings_that_cannot_load_after_the_switch_write_one_row(
        self, fm, no_sdk, provider, entry
    ):
        """The switch reads 1 but the document cannot load: one E.4 row
        with its ref, no memory read, no provider call."""
        from raven_ai_agent.api import consolidation_agent

        fm._t475.state["load_raise"] = True
        if entry == "job":
            out = consolidation_agent.run_consolidation_job()
        else:
            out = consolidation_agent.consolidate_all_users()
        rows = _rows(fm, SETTINGS_ROW)
        assert len(rows) == 1 and len(_rows(fm)) == 1
        assert out["status"] == "settings_unreadable"
        assert out["error_ref"] in rows[0].kwargs["message"]
        assert not fm.get_list.called and not provider.calls and not no_sdk

    def test_run_consolidation_itself_asks_the_switch(self, fm, no_sdk, provider):
        from raven_ai_agent.api.consolidation_agent import ConsolidationAgent

        fm._t475.state["enabled"] = 0
        out = ConsolidationAgent(user="u").run_consolidation(user="u")
        assert out["status"] == "disabled"
        assert not fm.get_list.called and not provider.calls


# ------------------------------------------------------- enhanced search ----
class TestEnhancedSearch:
    def test_no_old_secret_and_no_client(self, fm, no_sdk):
        from raven_ai_agent.api.enhanced_search import EnhancedSearch

        search = EnhancedSearch(user="u")
        assert search.client is None
        assert not _settings_touched(fm) and not no_sdk


# ------------------------------------------------------------ the source ----
OLD_READS = re.compile(
    r"get_password\(\s*[\"']api_key[\"']|get\(\s*[\"']base_url[\"']"
    r"|OpenAI\(|os\.environ|getenv\(|frappe\.conf\b|get_conf\(|get_site_config\("
)


@pytest.mark.parametrize(
    "module",
    [
        "po_extractor.py",
        "multimodal_ingest.py",
        "consolidation_agent.py",
        "enhanced_search.py",
    ],
)
def test_no_module_of_these_paths_reads_the_old_secret_env_or_site_config(module):
    with open(os.path.join(API, module), encoding="utf-8") as fh:
        hits = [
            line.strip()
            for line in fh
            if OLD_READS.search(line) and not line.lstrip().startswith("#")
        ]
    assert hits == []


def test_the_file_hook_is_still_the_po_extractor():
    with open(os.path.join(ROOT, "raven_ai_agent", "hooks.py"), encoding="utf-8") as fh:
        text = fh.read()
    assert '"after_insert": "raven_ai_agent.api.po_extractor.on_file_added"' in text
