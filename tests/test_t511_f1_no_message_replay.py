"""TASKS-511 F1: ``api.agent.handle_raven_message`` is not web-callable.

Over the web it loaded any Raven Message by name and ran it as that
message's OWNER. Another agent-role user could replay the owner's ``!``
command (it ran with the owner's rights) or the owner's ``confirm`` (it
consumed and ran the owner's pending plan), and mark an old message as the
owner's latest. The ``@frappe.whitelist()`` decorator is removed; the Raven
Message hook calls ``handle_raven_message_internal`` (hooks.py).

``rest_call`` stands for Frappe's web handler: a dotted path runs only when
the function carries the whitelist decorator (read with ``ast``, as the
whitelist lock test reads it), as the session user.

DB-free (tests/conftest.py, tests/t501_fakes.py); no network, no provider.
"""

import ast
import importlib
import os

import pytest

from t501_fakes import AUTHOR, OTHER, V1Chat
from test_t501_g4_v2_race import WO, _cg, w  # noqa: F401  (fixture)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
AGENT_PY = os.path.join(ROOT, "raven_ai_agent", "api", "agent.py")


def _whitelisted(path):
    tree = ast.parse(open(path, encoding="utf-8").read())
    out = set()
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for d in node.decorator_list:
                f = d.func if isinstance(d, ast.Call) else d
                if getattr(f, "attr", getattr(f, "id", None)) == "whitelist":
                    out.add(node.name)
    return out


def rest_call(dotted, **kwargs):
    """Frappe's web handler, reduced: refused unless whitelisted."""
    import frappe

    mod, name = dotted.rsplit(".", 1)
    path = os.path.join(ROOT, *mod.split(".")) + ".py"
    if name not in _whitelisted(path):
        raise frappe.PermissionError(f"Function {dotted} is not whitelisted.")
    return getattr(importlib.import_module(mod), name)(**kwargs)


ENTRY = "raven_ai_agent.api.agent.handle_raven_message"


def _old_message(world, name, text):
    world.add("Raven Message", name, text=f"<p>{text}</p>", owner=AUTHOR,
          channel_id="CH-1", is_bot_message=0)


def _last():
    return _cg()._cache().get_value(f"raven_chat_last:{AUTHOR}:CH-1")


def _pending():
    return _cg()._cache().get_value(f"raven_chat_pending:{AUTHOR}:CH-1")


def test_the_chat_entry_carries_no_whitelist_decorator():
    assert "handle_raven_message" not in _whitelisted(AGENT_PY)
    assert "handle_raven_message_internal" not in _whitelisted(AGENT_PY)
    # the other entry of the module is unchanged
    assert _whitelisted(AGENT_PY) == {"process_message"}


def test_another_user_cannot_replay_the_owners_confirm(w, monkeypatch):  # noqa: F811
    import frappe

    chat = V1Chat(w, monkeypatch)
    assert "confirm" in chat.say(f"@manufacturing submit wo {WO}")  # MSG-1, plan kept
    _old_message(w, "MSG-OLD-CONFIRM", "@manufacturing confirm")
    monkeypatch.setattr(frappe.session, "user", OTHER)
    with pytest.raises(frappe.PermissionError):
        rest_call(ENTRY, doc="MSG-OLD-CONFIRM", method=None)
    assert w.submitted == []
    assert _pending() is not None  # the owner's plan is still there
    assert _last() == "MSG-1"  # the old message did not become the latest
    assert ("Raven Message", "MSG-OLD-CONFIRM") not in w.loaded
    monkeypatch.setattr(frappe.session, "user", AUTHOR)
    chat.say("@manufacturing confirm")  # the owner's own confirm still acts
    assert w.submitted == [WO]


def test_another_user_cannot_replay_the_owners_bang_command(w, monkeypatch):  # noqa: F811
    import frappe

    chat = V1Chat(w, monkeypatch)
    chat.say("hello, no agent here")  # MSG-1
    _old_message(w, "MSG-OLD-BANG", f"@manufacturing !submit wo {WO}")
    monkeypatch.setattr(frappe.session, "user", OTHER)
    with pytest.raises(frappe.PermissionError):
        rest_call(ENTRY, doc="MSG-OLD-BANG", method=None)
    assert w.submitted == [] and w.writes == []
    assert _last() == "MSG-1"
    assert ("Raven Message", "MSG-OLD-BANG") not in w.loaded


def test_the_hook_path_still_runs_the_authors_own_message(w, monkeypatch):  # noqa: F811
    chat = V1Chat(w, monkeypatch)
    chat.say(f"@manufacturing !submit wo {WO}")
    assert w.submitted == [WO]
