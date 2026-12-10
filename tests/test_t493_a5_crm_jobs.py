"""TASKS-493 A5 (VM3 minor 3): the CRM scheduled jobs sit behind the CRM
switch.

``opportunity_mover.scan_stalled_opportunities`` (hourly) and
``pipeline_summarizer.run_daily_digest`` (daily) do nothing unless
AI Agent Settings ``enabled`` AND ``crm_hooks_enabled`` are both 1, like the
CRM hooks and their queued job (``lead_enricher.enrich_async``). Every other
scheduled or queued CRM entry is listed and checked here: hooks.py's
scheduler names exactly these two CRM jobs, and the package queues exactly
one CRM job (``enrich_async``, from the Lead hook and from the chat's
"create lead"), which asks the same switch when it runs.

Uses the ``fm`` fixture of tests/test_t473_jobs.py. DB-free, no network.
"""

import os
import re
from unittest.mock import patch

import pytest
from test_t473_jobs import fm  # noqa: F401

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PKG = os.path.join(ROOT, "raven_ai_agent")


def _digest():
    from raven_ai_agent.skills.crm_agent.agents import pipeline_summarizer as m

    return m, "PipelineSummarizerAgent", "run_now", m.run_daily_digest


def _scan():
    from raven_ai_agent.skills.crm_agent.agents import opportunity_mover as m

    return m, "OpportunityMoverAgent", "scan", m.scan_stalled_opportunities


def _enrich():
    from raven_ai_agent.skills.crm_agent.agents import lead_enricher as m

    return m, "LeadEnricherAgent", "enrich", lambda: m.enrich_async(lead="LEAD-1")


JOBS = {"digest": _digest, "scan": _scan, "enrich": _enrich}


@pytest.mark.parametrize("job", sorted(JOBS))
@pytest.mark.parametrize("enabled,crm,runs", [(1, 1, True), (1, 0, False), (1, None, False), (0, 1, False)])
def test_both_switches_must_be_on(fm, job, enabled, crm, runs):  # noqa: F811
    fm._t473_state["enabled"] = enabled
    fm._t473_state["crm"] = crm
    mod, cls, method, call = JOBS[job]()
    with patch.object(getattr(mod, cls), method) as body:
        call()
    assert body.called is runs
    assert not fm.log_error.called


def _hooks_jobs():
    src = open(os.path.join(PKG, "hooks.py"), encoding="utf-8").read()
    block = src[src.index("scheduler_events") :]
    return sorted(set(re.findall(r'"(raven_ai_agent\.[\w.]+)"', block)))


def test_the_scheduled_crm_entries_are_these_two():
    crm = [j for j in _hooks_jobs() if ".crm" in j]
    assert crm == [
        "raven_ai_agent.skills.crm_agent.agents.opportunity_mover.scan_stalled_opportunities",
        "raven_ai_agent.skills.crm_agent.agents.pipeline_summarizer.run_daily_digest",
    ]


def test_the_queued_crm_entry_is_enrich_async_only():
    queued = set()
    for dp, dn, fn in os.walk(PKG):
        dn[:] = [d for d in dn if d not in ("tests", "__pycache__")]
        for f in fn:
            if f.endswith(".py"):
                src = open(os.path.join(dp, f), encoding="utf-8").read()
                for m in re.finditer(r"enqueue\(\s*\"(raven_ai_agent\.[\w.]+)\"", src):
                    queued.add(m.group(1))
    crm = sorted(q for q in queued if "crm" in q)
    assert crm == ["raven_ai_agent.skills.crm_agent.agents.lead_enricher.enrich_async"]
