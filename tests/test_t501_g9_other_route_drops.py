"""TASKS-501 G9: any message of the author in a channel that is not the
confirmation of their plan drops it, including a confirmation addressed to
another route ("@iot confirm" after an "@ai" plan) and a bare "confirm"
addressed to no agent. A later confirmation on the plan's own route answers
"nothing to confirm" and nothing is written. V1 (Raven hook, V1 API) and V2
(the pipeline job, both V2 API entries). The @ai pre-processors try their
routes in turn without dropping (keep_other), and the route's own take
drops.

DB-free (tests/conftest.py, tests/t501_fakes.py); no network, no provider.
"""

import pytest

from t501_fakes import AUTHOR, V1Chat
from test_t501_f11_survivors import v2, w  # noqa: F401  (fixtures)
from test_t501_f11_survivors import WO, _cg


@pytest.mark.parametrize("other", ["@iot confirm", "@payment confirm", "@workflow confirm", "confirm"])
def test_v1_a_confirmation_for_another_route_drops_the_plan(w, monkeypatch, other):  # noqa: F811
    chat = V1Chat(w, monkeypatch)
    assert "confirm" in chat.say(f"@manufacturing submit wo {WO}")
    chat.say(other)
    assert chat.say("@manufacturing confirm") == _cg().NOTHING_TO_CONFIRM and w.submitted == []


def test_v1_the_own_confirmation_still_acts(w, monkeypatch):  # noqa: F811
    chat = V1Chat(w, monkeypatch)
    chat.say(f"@manufacturing submit wo {WO}")
    chat.say("@manufacturing confirm")
    assert w.submitted == [WO]


def test_v2_a_confirmation_for_another_bot_drops_the_plan(w, v2):  # noqa: F811
    v2(f"submit wo {WO}")
    assert v2("confirm", bot="payment_bot") == _cg().NOTHING_TO_CONFIRM
    assert v2("confirm") == _cg().NOTHING_TO_CONFIRM and w.submitted == []


def test_the_v2_api_entries_drop_a_plan_of_the_other_entry(w):  # noqa: F811
    with _cg().chat_scope(AUTHOR, "api-v2", "api-v2:process"):
        _cg().store("x", {}, "submit wo X")
    assert _cg().entry(AUTHOR, "api-v2", "api-v2:skill", "confirm")[2] == _cg().NOTHING_TO_CONFIRM
    assert _cg().entry(AUTHOR, "api-v2", "api-v2:process", "confirm")[2] == _cg().NOTHING_TO_CONFIRM


def test_take_keep_other_leaves_it(w):  # noqa: F811
    with _cg().chat_scope(AUTHOR, "CH-1", "r1"):
        _cg().store("x", {}, "submit wo X")
    assert _cg().take(AUTHOR, "CH-1", "r2", keep_other=True) is None
    assert _cg().take(AUTHOR, "CH-1", "r1")["canonical"] == "submit wo X"
    with _cg().chat_scope(AUTHOR, "CH-1", "r1"):
        _cg().store("x", {}, "submit wo X")
    assert _cg().take(AUTHOR, "CH-1", "r2") is None
    assert _cg().take(AUTHOR, "CH-1", "r1") is None


def test_v1_ai_confirm_passes_the_pre_processors_and_acts(w, monkeypatch):  # noqa: F811
    # the @ai pre-processors try pre:coa and pre:dqs first; they must not
    # drop the plan of the @ai route
    chat = V1Chat(w, monkeypatch)
    assert "confirm" in chat.say(f"@ai submit wo {WO}") and w.submitted == []
    chat.say("@ai confirm")
    assert w.submitted == [WO]
