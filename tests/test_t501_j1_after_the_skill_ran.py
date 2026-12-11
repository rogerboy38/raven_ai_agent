"""TASKS-501 J1: on a confirmed pre-processor plan (pre:dqs, pre:coa),
NOTHING_DONE is said only when the route's skill was NOT called (switched
off, or no skill takes it). Once the skill was called:
- it answered: its response is posted;
- it returned a dict without handling: COMMAND_FAILED with a ref;
- it raised: COMMAND_STOPPED with a ref.
Each failure writes one Error Log row with the place, the exception class
and the ref, and no exception text. The answer never says "nothing was
done" or "send again". The data-quality scanner answers handled=True,
with COMMAND_STOPPED, once a fix was written and a later step raised.
That is the reader's probe test_i1_nothing_done_after_a_committed_fix.

DB-free (tests/conftest.py, tests/t501_fakes.py); no network, no provider.
"""

import re
from types import SimpleNamespace

import pytest

from t501_fakes import AUTHOR, V1Chat, World

DOC = "SAL-QTN-2024-00001"
SECRET = "secret exception text 77"


def _cg():
    from raven_ai_agent.api import chat_guard

    return chat_guard


@pytest.fixture()
def dqs(monkeypatch):
    """The real scanner's handle with its scan and fix steps stubbed: the fix
    commits, then the re-scan raises."""
    w = World(monkeypatch)
    w.allow("Quotation", "read", DOC)
    w.allow("Quotation", "write", DOC)
    from raven_ai_agent.skills import framework
    from raven_ai_agent.skills.data_quality_scanner import skill as s

    monkeypatch.setattr(framework, "disabled_skill_codes", lambda: set())
    C = s.DataQualityScannerSkill
    monkeypatch.setattr(C, "_extract_document_name", lambda self, q: DOC)
    monkeypatch.setattr(C, "_infer_document_type", lambda self, n: "Quotation")
    w.scans = 0
    w.fail_rescan = True

    def scan(self, n):
        w.scans += 1
        if w.scans > 1 and w.fail_rescan:
            raise RuntimeError(SECRET)
        return {"issues": [{"field": "customer_address"}]}

    monkeypatch.setattr(C, "scan_quotation", scan)
    monkeypatch.setattr(C, "_apply_fixes", lambda self, n, t, r: w.writes.append(("save+commit", t, n, {}))
                        or {"applied": ["Added customer_address: A"]})
    monkeypatch.setattr(C, "_store_validation_pattern", lambda *a, **k: None)
    from raven_ai_agent.api import agent as agent_mod, error_rows

    w.main = []
    monkeypatch.setattr(agent_mod, "RaymondLucyAgent", lambda *a, **k: SimpleNamespace(
        process_query=lambda *a, **k: w.main.append(a) or {"success": True, "response": "MAIN"}))
    w.rows = []
    monkeypatch.setattr(error_rows, "log_error", lambda title=None, message=None, **k: w.rows.append(message))
    w.chat = V1Chat(w, monkeypatch)
    return w


def _plan(route="pre:dqs", canonical=f"apply fix {DOC}"):
    _cg().note_message(AUTHOR, "CH-1", "MSG-0")
    with _cg().chat_scope(AUTHOR, "CH-1", route, message="MSG-0"):
        assert _cg().store("dqs_fix", {"doc": DOC}, canonical)


def _confirm(w):
    before = len(w.chat.sent)
    w.chat.say("@ai confirm")
    return w.chat.sent[before:]


def _no_nothing_done(out):
    text = " ".join(out)
    assert _cg().NOTHING_DONE not in text and "Nothing was done" not in text and "Send the command again" not in text


def test_a_fix_committed_then_a_failure_says_it_may_have_changed_something(dqs):
    _plan()
    out = _confirm(dqs)
    assert ("save+commit", "Quotation", DOC, {}) in dqs.writes
    assert len(out) == 1 and out[0].startswith("The command stopped with an error") and "puede" in out[0]
    _no_nothing_done(out)
    assert SECRET not in out[0] and dqs.main == []
    ref = re.search(r"ref `(\w+)`", out[0]).group(1)
    assert len(dqs.rows) == 1 and ref in dqs.rows[0] and "RuntimeError" in dqs.rows[0] and SECRET not in dqs.rows[0]


def test_the_scanner_returns_handled_once_a_fix_was_written(dqs):
    from raven_ai_agent.skills.data_quality_scanner.skill import DataQualityScannerSkill

    with _cg().chat_scope(AUTHOR, "CH-1", "pre:dqs"):
        out = DataQualityScannerSkill().handle(f"!apply fix {DOC}", {})
    assert out["handled"] is True and out["response"].startswith("The command stopped")


def test_a_scanner_failure_before_any_write_stays_unhandled(dqs, monkeypatch):
    from raven_ai_agent.skills.data_quality_scanner import skill as s

    monkeypatch.setattr(s.DataQualityScannerSkill, "scan_quotation",
                        lambda self, n: (_ for _ in ()).throw(RuntimeError(SECRET)))
    with _cg().chat_scope(AUTHOR, "CH-1", "pre:dqs"):
        out = s.DataQualityScannerSkill().handle(f"!apply fix {DOC}", {})
    assert not out.get("handled") and dqs.writes == []


def test_a_called_skill_that_returns_unhandled_says_it_did_not_complete(dqs, monkeypatch):
    from raven_ai_agent.skills.data_quality_scanner import skill as s

    monkeypatch.setattr(s.DataQualityScannerSkill, "handle", lambda self, q, ctx=None: {"success": False,
                                                                                        "error": SECRET})
    _plan()
    out = _confirm(dqs)
    assert len(out) == 1 and out[0].startswith("The command did not complete") and SECRET not in out[0]
    _no_nothing_done(out)
    assert len(dqs.rows) == 1 and dqs.main == []


def test_a_called_skill_that_raises_says_it_stopped(dqs, monkeypatch):
    from raven_ai_agent.skills.data_quality_scanner import skill as s

    def boom(self, q, ctx=None):
        raise ValueError(SECRET)

    monkeypatch.setattr(s.DataQualityScannerSkill, "handle", boom)
    _plan()
    out = _confirm(dqs)
    assert len(out) == 1 and out[0].startswith("The command stopped") and SECRET not in out[0]
    assert "ValueError" in dqs.rows[0] and dqs.main == []


def test_the_scanner_switched_off_was_not_called_so_nothing_done(dqs, monkeypatch):
    from raven_ai_agent.skills import framework

    monkeypatch.setattr(framework, "disabled_skill_codes",
                        lambda: {framework.norm_skill_code("data-quality-scanner")})
    _plan()
    assert _confirm(dqs) == [_cg().NOTHING_DONE] and dqs.writes == [] and dqs.main == []


def test_a_successful_fix_answers_the_scanner_reply(dqs):
    dqs.fail_rescan = False
    _plan()
    out = _confirm(dqs)
    assert len(out) == 1 and "The command" not in out[0]
    _no_nothing_done(out)


# ---------------------------------------------------------------- pre:coa ----

@pytest.mark.parametrize("raises", [True, False])
def test_coa_skill_called_through_the_router(dqs, monkeypatch, raises):
    from raven_ai_agent.skills import router

    class Skill:
        name = "coa-validator"

        def handle(self, q, ctx=None):
            if raises:
                raise RuntimeError(SECRET)
            return {"success": False, "error": SECRET}

    monkeypatch.setattr(router.SkillRouter, "__init__", lambda self, *a, **k: setattr(self, "skills", {"c": Skill()}))
    monkeypatch.setattr(router, "_score", lambda skill, q: 1)
    _plan(route="pre:coa", canonical="validate coa COA-26-0001")
    out = _confirm(dqs)
    expected = "The command stopped" if raises else "The command did not complete"
    assert len(out) == 1 and out[0].startswith(expected) and SECRET not in out[0]
    _no_nothing_done(out)
    assert dqs.main == []


def test_coa_no_skill_for_the_route_says_nothing_done(dqs, monkeypatch):
    from raven_ai_agent.skills import framework, router

    monkeypatch.setattr(router.SkillRouter, "__init__", lambda self, *a, **k: setattr(self, "skills", {}))
    monkeypatch.setattr(framework, "disabled_skill_codes",
                        lambda: {framework.norm_skill_code("data-quality-scanner")})
    _plan(route="pre:coa", canonical="validate coa COA-26-0001")
    assert _confirm(dqs) == [_cg().NOTHING_DONE] and dqs.main == []
