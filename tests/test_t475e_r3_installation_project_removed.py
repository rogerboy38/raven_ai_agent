"""TASKS-475e ruling 3 (VM3 O2): ``create_installation_project`` is removed.

It was a guest endpoint (``@whitelist(allow_guest=True)``) in
``api/raven_webhook_handler.py`` that inserted a Project from its argument.
Nothing called it: not the app's Python, JS, hooks or fixtures (the
removed ``handle_sales_order_webhook`` was its only caller, TASKS-475d
ruling (b)). So the function is deleted, not only its decorator: Frappe
has nothing to serve under that name, and the walker table has no row.

DB-free (tests/conftest.py mocks frappe).
"""

import ast
import os

from test_t475c_r3_whitelist_lock import PKG, TABLE, _walk

GONE = "create_installation_project"
KEY = f"raven_ai_agent.api.raven_webhook_handler:{GONE}"
SRC = os.path.join(PKG, "api", "raven_webhook_handler.py")


def test_the_function_is_gone_from_the_module():
    tree = ast.parse(open(SRC, encoding="utf-8").read())
    names = {
        n.name
        for n in ast.walk(tree)
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
    }
    assert GONE not in names


def test_the_module_imports_without_it():
    from raven_ai_agent.api import raven_webhook_handler

    assert not hasattr(raven_webhook_handler, GONE)
    # TASKS-553 item 3: the two guest endpoints are deleted too
    assert not hasattr(raven_webhook_handler, "handle")
    assert not hasattr(raven_webhook_handler, "handle_webhook")


def test_not_whitelisted_and_not_in_the_table():
    assert KEY not in TABLE
    assert KEY not in {k for k, *_ in _walk()}


def test_nothing_in_the_app_names_it_outside_comments():
    hits = []
    for root, _dirs, files in os.walk(PKG):
        if "/tests" in root.replace(os.sep, "/") or "node_modules" in root:
            continue
        for f in files:
            if not f.endswith((".py", ".js", ".json", ".html", ".txt")):
                continue
            path = os.path.join(root, f)
            text = open(path, encoding="utf-8", errors="ignore").read()
            for i, line in enumerate(text.splitlines(), 1):
                if GONE in line and not line.lstrip().startswith("#"):
                    hits.append((os.path.relpath(path, PKG), i))
    assert hits == []
