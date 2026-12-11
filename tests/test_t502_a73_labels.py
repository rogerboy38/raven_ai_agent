"""TASKS-502 A7.3: the confidence and autonomy labels say something true.

HIGH only when the result declares ``exact`` (a whole grammar command on the
document it names, or a read that applied every filter); otherwise no
confidence label. LEVEL 2 only for a plan or a confirmed write. A model's
own labels are stripped; the fixed HIGH on help, skills and RAG is gone.

DB-free (tests/conftest.py, tests/t501_fakes.py); no network, no provider.
"""

from pathlib import Path

import pytest

from t501_fakes import AUTHOR, World

APP = Path(__file__).resolve().parent.parent / "raven_ai_agent"


@pytest.fixture()
def w(monkeypatch):
    return World(monkeypatch)


def _rl():
    from raven_ai_agent.api import reply_labels

    return reply_labels


@pytest.mark.parametrize("result,head", [
    ({"success": True, "message": "rows", "exact": True}, "[CONFIDENCE: HIGH] [AUTONOMY: LEVEL 1]"),
    ({"success": True, "message": "15 rows of anything"}, "[AUTONOMY: LEVEL 1]"),
    ({"requires_confirmation": True, "preview": "p"}, "[AUTONOMY: LEVEL 2]"),
    ({"success": True, "plan": True, "exact": True, "message": "Plan\n\nNothing has been changed yet. x"},
     "[CONFIDENCE: HIGH] [AUTONOMY: LEVEL 2]"),
    ({"success": False, "error": "e"}, "[AUTONOMY: LEVEL 1]"),
])
def test_prefix(w, result, head):
    assert _rl().prefix(result) == head + "\n\n"


def test_a_confirmed_write_is_level_2(w):
    from raven_ai_agent.api import chat_guard

    with chat_guard.chat_scope(AUTHOR, "CH", "r") as scope:
        scope.confirmed = True
        assert _rl().autonomy({"success": True, "message": "done"}) == 2
    assert _rl().autonomy({"success": True, "message": "done"}) == 1


def test_model_self_labels_are_stripped():
    text = "[CONFIDENCE: HIGH] [AUTONOMY: LEVEL 2]\n\nThe answer [confidence: low] stays."
    assert _rl().strip_self_labels(text) == "The answer stays."


def test_the_workflow_reply_uses_the_result(w):
    from raven_ai_agent.api.agent import RaymondLucyAgent

    loose = RaymondLucyAgent._workflow_reply({"success": True, "message": "list"})
    assert "CONFIDENCE" not in loose["response"] and loose["autonomy_level"] == 1
    exact = RaymondLucyAgent._workflow_reply({"success": True, "message": "x", "exact": True})
    assert exact["response"].startswith("[CONFIDENCE: HIGH] [AUTONOMY: LEVEL 1]")


def test_the_router_marks_only_grammar_commands_exact(w):
    from raven_ai_agent.api.command_router import CommandRouterMixin

    r = CommandRouterMixin()
    assert r._run_gated(True, "c", {}, "c", "p", [], lambda: {"success": True, "message": "m"})["exact"] is True


def test_the_ledger_answer_is_exact_only_when_every_filter_applied(w):
    from raven_ai_agent.api import stock_ledger_chat

    w.allow("Stock Ledger Entry", "read")
    w.add("Item", "0302")
    w.allow("Item", "read", "0302")
    assert stock_ledger_chat.stock_ledger("stock ledger item 0302 this month")["exact"] is True
    assert stock_ledger_chat.stock_ledger("stock ledger item 0302 in march")["exact"] is False


@pytest.mark.parametrize("rel", ["api/agent.py", "api/agent_v2.py", "api/dispatcher.py", "api/agent_supervisor.py"])
def test_no_fixed_high_label_left(rel):
    src = (APP / rel).read_text()
    assert '"[CONFIDENCE: HIGH]' not in src and 'f"[CONFIDENCE: HIGH]' not in src
