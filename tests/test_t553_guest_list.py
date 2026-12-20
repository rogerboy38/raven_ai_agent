"""TASKS-553 item 3 (owner's ruling 108): the exact guest list of the agent tree.

``raven_webhook_handler.handle_webhook`` and ``raven_webhook_handler.handle``
are deleted. The functions Frappe serves to Guest are now exactly the OpenAI
relay's ``handler`` and the Sales Order webhook's ``handler``.

The walker reads, with ``ast``, every non-test ``.py`` file under the repo
root (the ``raven_ai_agent`` package and the repo's other files), skipping
``tests/`` and ``test/`` directories, ``test_*.py``, ``*_test.py`` and
``conftest.py``. It counts:

- a decorator ``@frappe.whitelist(allow_guest=X)`` or ``@whitelist(...)``
  where X is a truthy constant or not a constant;
- the call form ``whitelist(allow_guest=X)(fn)``.

A positive control feeds the walker an in-memory source with one guest
function of each form; it must find them.

DB-free; no import of the app; no socket.
"""

import ast
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

EXPECTED_GUEST = {
    "raven_ai_agent/api/openai_webhook.py:handler",
    "raven_ai_agent/api/sales_order_webhook.py:handler",
}


def _is_test(rel):
    parts = rel.split(os.sep)
    base = parts[-1]
    return (
        any(p in ("tests", "test") for p in parts[:-1])
        or base.startswith("test_")
        or base.endswith("_test.py")
        or base == "conftest.py"
    )


def _files(root=ROOT):
    for dp, dn, fn in os.walk(root):
        dn[:] = [d for d in dn if d not in (".git", "node_modules", "__pycache__")]
        for f in sorted(fn):
            if not f.endswith(".py"):
                continue
            rel = os.path.relpath(os.path.join(dp, f), root)
            if not _is_test(rel):
                yield rel


def _whitelist_name(node):
    func = node.func if isinstance(node, ast.Call) else node
    if isinstance(func, ast.Attribute):
        return func.attr
    if isinstance(func, ast.Name):
        return func.id
    return None


def _guest(call):
    """True when ``call`` is ``whitelist(..., allow_guest=<truthy or non-const>)``."""
    if not isinstance(call, ast.Call) or _whitelist_name(call) != "whitelist":
        return False
    for kw in call.keywords:
        if kw.arg == "allow_guest":
            if isinstance(kw.value, ast.Constant):
                return bool(kw.value.value)
            return True
    return False


def walk_source(src, rel="<memory>"):
    """(guest rows, whitelisted rows) of one source; a row is ``rel:name``."""
    guest, allwl = [], []
    for node in ast.walk(ast.parse(src)):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for d in node.decorator_list:
                if _whitelist_name(d) == "whitelist":
                    allwl.append(f"{rel}:{node.name}")
                    if _guest(d):
                        guest.append(f"{rel}:{node.name}")
                    break
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Call):
            inner = node.func
            if _whitelist_name(inner) == "whitelist":
                arg = ast.unparse(node.args[0]) if node.args else "?"
                allwl.append(f"{rel}:{arg}")
                if _guest(inner):
                    guest.append(f"{rel}:{arg}")
    return guest, allwl


def walk_tree(root=ROOT):
    """(guest rows, whitelisted rows, files scanned, unparsable {rel: text})."""
    guest, allwl, nfiles, bad = [], [], 0, {}
    for rel in _files(root):
        nfiles += 1
        with open(os.path.join(root, rel), encoding="utf-8", errors="replace") as fh:
            text = fh.read()
        try:
            g, a = walk_source(text, rel.replace(os.sep, "/"))
        except SyntaxError:
            bad[rel.replace(os.sep, "/")] = text
            continue
        guest += g
        allwl += a
    return guest, allwl, nfiles, bad


def test_the_guest_list_is_exactly_the_two_handlers():
    guest, _allwl, nfiles, _bad = walk_tree()
    assert nfiles > 100, "the walker saw too few files"
    assert len(guest) == len(set(guest)), guest
    assert set(guest) == EXPECTED_GUEST


def test_the_whitelisted_total_is_110():
    # 112 whitelisted / 4 guest at 01480b2; minus handle and handle_webhook
    _guest_rows, allwl, _n, _bad = walk_tree()
    assert len(allwl) == len(set(allwl)) == 110


def test_no_whitelist_hides_in_an_unparsable_file():
    # rpi_client/web_app.py and scripts/health_check.py do not parse under
    # every Python; neither is in the package and neither names whitelist.
    _g, _a, _n, bad = walk_tree()
    for rel, text in bad.items():
        assert not rel.startswith("raven_ai_agent/"), rel
        assert "whitelist" not in text, rel


def test_the_two_deleted_handlers_are_not_whitelisted():
    _guest_rows, allwl, _n, _bad = walk_tree()
    for gone in ("handle", "handle_webhook"):
        assert f"raven_ai_agent/api/raven_webhook_handler.py:{gone}" not in allwl


POSITIVE = '''
import frappe
from frappe import whitelist

@frappe.whitelist(allow_guest=True)
def open_door():
    return 1

@whitelist(allow_guest=FLAG)
def maybe_open():
    return 2

@frappe.whitelist()
def closed_door():
    return 3

@frappe.whitelist(allow_guest=False)
def also_closed():
    return 4

def inner():
    return 5

served = whitelist(allow_guest=True)(inner)
'''


def test_positive_control_finds_every_guest_form():
    guest, allwl = walk_source(POSITIVE)
    assert set(guest) == {
        "<memory>:open_door",
        "<memory>:maybe_open",
        "<memory>:inner",
    }
    assert set(allwl) == {
        "<memory>:open_door",
        "<memory>:maybe_open",
        "<memory>:closed_door",
        "<memory>:also_closed",
        "<memory>:inner",
    }
