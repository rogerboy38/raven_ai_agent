"""TASKS-501 H4: "@ai confirm" takes a pre-processor plan (pre:coa or
pre:dqs). If that route's skill then does not handle the replayed command,
the command never falls through to the main @ai router. If the scanner was
switched off between the plan and the confirmation, the answer is
NOTHING_DONE (bilingual). Since TASKS-501 J1, a skill that was called and
raised answers COMMAND_STOPPED instead.

DB-free (tests/conftest.py, tests/t501_fakes.py); no network, no provider.
"""

from test_t501_h3_pre_scopes import ACTED, _cg, pre  # noqa: F401  (fixture)


def _spy(world, monkeypatch):
    """Records Raven Message replies inserted by the pre-processor and any
    main-router agent built afterwards."""
    from raven_ai_agent.api import agent as agent_mod

    world.main = []
    monkeypatch.setattr(agent_mod, "RaymondLucyAgent", lambda *a, **k: world.main.append(a) or _Main())
    inserted = []
    real = world.frappe.get_doc.side_effect

    def get_doc(*a, **k):
        d = real(*a, **k)
        if a and isinstance(a[0], dict) and a[0].get("doctype") == "Raven Message":
            inserted.append(a[0]["text"])
        return d

    world.frappe.get_doc.side_effect = get_doc
    return inserted


class _Main:
    def process_query(self, *a, **k):
        return {"success": True, "response": "MAIN ROUTER"}


def test_the_scanner_switched_off_after_the_plan_answers_nothing_done(pre, monkeypatch):  # noqa: F811
    from raven_ai_agent.skills import framework

    inserted = _spy(pre, monkeypatch)
    pre.chat.say("@ai scan SO-00752")
    monkeypatch.setattr(framework, "disabled_skill_codes", lambda: {framework.norm_skill_code("data-quality-scanner")})
    before = len(pre.chat.sent)
    pre.chat.say("@ai confirm")
    # TASKS-501 I1: posted by the @ai reply bot, exactly once
    assert pre.chat.sent[before:] == [_cg().NOTHING_DONE] and ACTED == []
    assert pre.main == [] and inserted == []


def test_a_skill_that_raises_on_the_confirmation_answers_it_stopped(pre, monkeypatch):  # noqa: F811
    # TASKS-501 J1: the skill was called, so not "nothing done"
    from raven_ai_agent.skills import router

    inserted = _spy(pre, monkeypatch)
    pre.chat.say("@ai validate coa COA-26-0001")

    def boom(self, q, *a, **k):
        raise RuntimeError("skill failed")

    monkeypatch.setattr(router.SkillRouter, "route", boom)
    before = len(pre.chat.sent)
    pre.chat.say("@ai confirm")
    # TASKS-501 I1: posted by the @ai reply bot, exactly once
    out = pre.chat.sent[before:]
    assert len(out) == 1 and out[0].startswith("The command stopped with an error") and ACTED == []
    assert _cg().NOTHING_DONE not in out
    assert pre.main == [] and inserted == []


def test_nothing_done_is_bilingual():
    assert " / " in _cg().NOTHING_DONE and "No se hizo nada" in _cg().NOTHING_DONE
