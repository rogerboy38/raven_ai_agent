"""TASKS-473b point 8: the CRM document hooks do nothing when ``enabled`` = 0.

The CRM entries of ``doc_events`` in raven_ai_agent/hooks.py are
Lead.after_insert (``lead_enricher.on_lead_after_insert``, which queues
``enrich_async``), Opportunity.on_update
(``opportunity_mover.on_opportunity_update``) and Communication.after_insert
(``meeting_capturer.on_communication_after_insert``). Each asks
``ai_settings.job_may_run()``:

- ``enabled`` 0 (or never saved): nothing is queued, evaluated or captured,
  and no row is written;
- settings that cannot be read: one Error Log row (E.4), nothing else;
- never an exception: the document is saved either way.

``enrich_async`` (the queued job) asks again when it runs. The meeting
capturer asks after its own local checks, so a communication it would skip
anyway reads no settings.

DB-free (tests/conftest.py mocks frappe). No provider is reached: the agent
classes' work methods are replaced.
"""

import ast
import os
import types
from unittest.mock import MagicMock, patch

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
AGENTS = "raven_ai_agent.skills.crm_agent.agents"
SETTINGS_ROW = "AI Agent Settings could not be read"


@pytest.fixture()
def fm(monkeypatch):
    import frappe

    state = {"enabled": 1, "raise": False}
    reads = []

    def gsv(doctype, field, *a, **kw):
        reads.append(field)
        if state["raise"]:
            raise RuntimeError("db gone")
        # TASKS-490 A3: the CRM hooks also need crm_hooks_enabled (on here).
        return {"enabled": state["enabled"], "crm_hooks_enabled": 1}.get(field)

    monkeypatch.setattr(
        frappe, "logger", MagicMock(return_value=MagicMock()), raising=False
    )
    monkeypatch.setattr(frappe, "log_error", MagicMock(name="log_error"), raising=False)
    monkeypatch.setattr(frappe, "enqueue", MagicMock(name="enqueue"), raising=False)
    monkeypatch.setattr(frappe.db, "get_single_value", MagicMock(side_effect=gsv))
    frappe._t473b_state = state
    frappe._t473b_reads = reads
    return frappe


def _flags(**values):
    return type("F", (), {"get": lambda self, k, d=None: values.get(k, d)})()


def _communication(**kw):
    fields = dict(
        name="COMM-9",
        communication_medium="Email",
        sent_or_received="Received",
        flags=_flags(),
    )
    fields.update(kw)
    return types.SimpleNamespace(**fields)


@pytest.fixture()
def hooks():
    """(name, call the hook, the work it must not do when off) for each hook."""
    from raven_ai_agent.skills.crm_agent.agents import (
        lead_enricher,
        meeting_capturer,
        opportunity_mover,
    )

    with (
        patch.object(lead_enricher.LeadEnricherAgent, "enrich") as enrich,
        patch.object(opportunity_mover.OpportunityMoverAgent, "_evaluate") as evaluate,
        patch.object(meeting_capturer.MeetingCapturerAgent, "capture") as capture,
    ):
        import frappe

        yield {
            "lead": (
                lambda: lead_enricher.on_lead_after_insert(
                    types.SimpleNamespace(name="LEAD-9")
                ),
                lambda: frappe.enqueue.called or enrich.called,
            ),
            "opportunity": (
                lambda: opportunity_mover.on_opportunity_update(
                    types.SimpleNamespace(name="OPP-9")
                ),
                lambda: evaluate.called,
            ),
            "communication": (
                lambda: meeting_capturer.on_communication_after_insert(
                    _communication()
                ),
                lambda: capture.called,
            ),
            "enrich_async": (
                lambda: lead_enricher.enrich_async("LEAD-9"),
                lambda: enrich.called,
            ),
        }


NAMES = ["lead", "opportunity", "communication", "enrich_async"]


def _settings_rows(fm):
    return [
        c.kwargs
        for c in fm.log_error.call_args_list
        if SETTINGS_ROW in str(c.kwargs.get("title", ""))
    ]


class TestTheCrmDocEvents:
    def test_the_three_crm_hooks_are_the_ones_gated_here(self):
        with open(os.path.join(ROOT, "raven_ai_agent", "hooks.py")) as f:
            tree = ast.parse(f.read())
        events = next(
            ast.literal_eval(n.value)
            for n in tree.body
            if isinstance(n, ast.Assign)
            and any(isinstance(t, ast.Name) and t.id == "doc_events" for t in n.targets)
        )
        crm = {
            (dt, ev, path)
            for dt, by_event in events.items()
            for ev, path in by_event.items()
            if ".crm_agent." in path
        }
        assert crm == {
            ("Lead", "after_insert", f"{AGENTS}.lead_enricher.on_lead_after_insert"),
            (
                "Opportunity",
                "on_update",
                f"{AGENTS}.opportunity_mover.on_opportunity_update",
            ),
            (
                "Communication",
                "after_insert",
                f"{AGENTS}.meeting_capturer.on_communication_after_insert",
            ),
        }


class TestOffDoesNothing:
    @pytest.mark.parametrize("value", [0, "0", None, "", False])
    @pytest.mark.parametrize("name", NAMES)
    def test_off(self, fm, hooks, name, value):
        fm._t473b_state["enabled"] = value
        call, worked = hooks[name]
        call()
        assert not worked(), f"{name} worked with the switch off"
        assert not fm.log_error.called
        assert fm._t473b_reads == ["enabled"]


class TestOnWorksAsBefore:
    @pytest.mark.parametrize("name", NAMES)
    def test_on(self, fm, hooks, name):
        call, worked = hooks[name]
        call()
        assert worked(), f"{name} did nothing with the switch on"

    def test_the_lead_is_queued_once_with_the_same_arguments(self, fm, hooks):
        hooks["lead"][0]()
        assert fm.enqueue.call_count == 1
        args, kwargs = fm.enqueue.call_args
        assert args == (f"{AGENTS}.lead_enricher.enrich_async",)
        assert kwargs == {
            "queue": "long",
            "lead": "LEAD-9",
            "enqueue_after_commit": True,
        }

    def test_a_queue_that_fails_still_enriches_inline_when_on(self, fm, hooks):
        from raven_ai_agent.skills.crm_agent.agents import lead_enricher

        fm.enqueue.side_effect = RuntimeError("no queue")
        with patch.object(lead_enricher.LeadEnricherAgent, "enrich") as enrich:
            hooks["lead"][0]()
        assert enrich.call_count == 1


class TestUnreadableIsOneRowAndNothing:
    @pytest.mark.parametrize("name", NAMES)
    def test_the_read_raises(self, fm, hooks, name):
        fm._t473b_state["raise"] = True
        call, worked = hooks[name]
        call()  # never raises: the document is saved either way
        assert not worked()
        assert len(fm.log_error.call_args_list) == 1
        rows = _settings_rows(fm)
        assert len(rows) == 1 and "field: enabled" in rows[0]["message"]
        assert "db gone" not in rows[0]["message"]

    @pytest.mark.parametrize("value", ["yes", 2, MagicMock()])
    @pytest.mark.parametrize("name", NAMES)
    def test_a_strange_value(self, fm, hooks, name, value):
        fm._t473b_state["enabled"] = value
        call, worked = hooks[name]
        call()
        assert not worked()
        assert len(_settings_rows(fm)) == 1
        assert len(fm.log_error.call_args_list) == 1

    @pytest.mark.parametrize("name", NAMES)
    def test_a_row_that_cannot_be_written_still_raises_nothing(self, fm, hooks, name):
        fm._t473b_state["raise"] = True
        fm.log_error.side_effect = RuntimeError("no error log either")
        call, worked = hooks[name]
        call()
        assert not worked()


class TestTheCapturerReadsNoSettingsForWhatItSkips:
    @pytest.mark.parametrize(
        "doc",
        [
            _communication(communication_medium="Chat"),
            _communication(sent_or_received="Sent"),
            _communication(flags=_flags(from_meeting_capturer=True)),
        ],
        ids=["not-email", "sent", "own-write"],
    )
    def test_skipped_communications(self, fm, doc):
        from raven_ai_agent.skills.crm_agent.agents import meeting_capturer

        fm._t473b_state["raise"] = True
        with patch.object(meeting_capturer.MeetingCapturerAgent, "capture") as cap:
            meeting_capturer.on_communication_after_insert(doc)
        assert not cap.called
        assert fm._t473b_reads == [] and not fm.log_error.called
