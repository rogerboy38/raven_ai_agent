"""TASKS-475d ruling (b): ``handle_sales_order_webhook`` is removed.

It was a guest endpoint in ``api/raven_webhook_handler.py`` whose body
called ``verify_webhook``, ``reserve_inventory`` and ``notify_team``, none
of them defined in the module (a signed request got a NameError). The
function, its ``@whitelist`` and its ruling-5 signature lines are gone;
nothing else in the app named it. ``create_installation_project`` (which
it called) stayed a whitelisted guest function, as the ruling read; TASKS-475e
ruling 3 removed it too.

Over HTTP, Frappe's ``execute_cmd`` now fails at ``get_attr`` (the module
has no such attribute): "Failed to get method for command ..." rather than
running anything.

DB-free (tests/conftest.py mocks frappe); no socket is opened.
"""

import ast
import os

from test_t475c_r3_whitelist_lock import PKG, TABLE, _walk

SRC = os.path.join(PKG, "api", "raven_webhook_handler.py")
GONE = "handle_sales_order_webhook"
KEY = "raven_ai_agent.api.raven_webhook_handler:" + GONE


def _production_sources():
    for dp, dn, fn in os.walk(PKG):
        dn[:] = [d for d in dn if d not in ("tests", "__pycache__")]
        for f in fn:
            if f.endswith((".py", ".js", ".json", ".html", ".txt")):
                yield os.path.join(dp, f)


def test_the_module_has_no_such_attribute():
    from raven_ai_agent.api import raven_webhook_handler

    assert not hasattr(raven_webhook_handler, GONE)


def test_no_definition_and_no_whitelist_for_it():
    tree = ast.parse(open(SRC, encoding="utf-8").read())
    names = [n.name for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)]
    assert GONE not in names
    assert KEY not in {k for k, *_ in _walk()}
    assert KEY not in TABLE


def test_its_undefined_calls_are_gone_with_it():
    tree = ast.parse(open(SRC, encoding="utf-8").read())
    called = {
        n.func.id
        for n in ast.walk(tree)
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
    }
    for name in ("verify_webhook", "reserve_inventory", "notify_team"):
        assert name not in called


def test_nothing_in_the_app_calls_or_routes_to_it():
    """Only the comment that records the removal still names it."""
    hits = []
    for path in _production_sources():
        text = open(path, encoding="utf-8", errors="ignore").read()
        for i, line in enumerate(text.splitlines(), 1):
            if GONE in line and not line.lstrip().startswith("#"):
                hits.append((os.path.relpath(path, PKG), i))
    assert hits == []


def test_create_installation_project_is_gone_too():
    """It stayed a guest function in 475d; TASKS-475e ruling 3 removed it
    (``tests/test_t475e_r3_installation_project_removed.py``)."""
    key = "raven_ai_agent.api.raven_webhook_handler:create_installation_project"
    assert key not in TABLE
    assert key not in {k for k, *_ in _walk()}
