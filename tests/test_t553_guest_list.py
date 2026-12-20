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

``allow_guest`` is also read from a first positional argument
(``whitelist(True)``) and from a ``**{...}`` splat. A positive control feeds
the walker an in-memory source with one guest function of each form; it must
find them.

TASKS-553 F1: no scanned file may reference ``frappe.whitelisted`` or
``frappe.guest_methods`` (attribute, or ``from ... import``): a direct insert
into those registries serves a function without any decorator. A positive
control holds for that ban too.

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


def _opens(value):
    """A truthy constant or anything not a constant counts as allow_guest."""
    if isinstance(value, ast.Constant):
        return bool(value.value)
    return True


def _guest(call):
    """True when ``call`` is ``whitelist(...)`` that allows Guest.

    ``allow_guest`` is Frappe's first parameter, so it is read from the
    keyword, from the first positional argument (``whitelist(True)``) and
    from a ``**{...}`` splat; a splat that is not a dict literal is unknown
    and counts as guest.
    """
    if not isinstance(call, ast.Call) or _whitelist_name(call) != "whitelist":
        return False
    if call.args and _opens(call.args[0]):
        return True
    for kw in call.keywords:
        if kw.arg == "allow_guest":
            return _opens(kw.value)
        if kw.arg is None:  # ``**splat``
            if not isinstance(kw.value, ast.Dict):
                return True
            for k, v in zip(kw.value.keys, kw.value.values):
                if k is None:  # ``**{**inner}``
                    return True
                if isinstance(k, ast.Constant) and k.value == "allow_guest":
                    return _opens(v)
                if not isinstance(k, ast.Constant):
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


REGISTRY = {"guest_methods", "whitelisted"}


def registry_refs(src, rel="<memory>"):
    """Every reference to Frappe's method registries in one source.

    ``frappe.whitelisted`` and ``frappe.guest_methods`` are the sets that
    ``frappe.whitelist`` fills; adding to them directly serves a function
    with no decorator for the walker to see. Any attribute of that name, and
    any ``from ... import guest_methods`` / ``whitelisted``, is a hit.
    """
    hits = []
    for node in ast.walk(ast.parse(src)):
        if isinstance(node, ast.Attribute) and node.attr in REGISTRY:
            hits.append(f"{rel}:{node.lineno}:{node.attr}")
        if isinstance(node, ast.ImportFrom):
            for alias in node.names:
                if alias.name in REGISTRY:
                    hits.append(f"{rel}:{node.lineno}:import {alias.name}")
    return hits


def test_no_production_file_touches_the_method_registries():
    hits = []
    for rel in _files():
        with open(os.path.join(ROOT, rel), encoding="utf-8", errors="replace") as fh:
            text = fh.read()
        try:
            hits += registry_refs(text, rel.replace(os.sep, "/"))
        except SyntaxError:
            assert not any(name in text for name in REGISTRY), rel
    assert hits == []


REGISTRY_POSITIVE = {
    "frappe.whitelisted.add(fn)\nfrappe.guest_methods.add(fn)\n": 2,
    "import frappe as f\nf.local.x = f.guest_methods\n": 1,
    "from frappe import guest_methods\nguest_methods.add(fn)\n": 1,
    "from frappe import whitelisted as w\n": 1,
    "try:\n    frappe.whitelisted.append(fn)\nexcept Exception:\n    pass\n": 1,
}


def test_positive_control_finds_every_registry_reference():
    for src, n in REGISTRY_POSITIVE.items():
        assert len(registry_refs(src)) == n, src
    # a word in a string or a comment is not a reference
    assert registry_refs('"""whitelisted wrappers"""\n# guest_methods\nx = 1\n') == []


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

@frappe.whitelist(True)
def positional_open():
    return 6

@frappe.whitelist(False)
def positional_closed():
    return 7

@frappe.whitelist(**{"allow_guest": True})
def splat_open():
    return 8

@frappe.whitelist(**{"methods": ["POST"]})
def splat_closed():
    return 9

@frappe.whitelist(**OPTIONS)
def splat_unknown():
    return 10
'''


def test_positive_control_finds_every_guest_form():
    guest, allwl = walk_source(POSITIVE)
    assert set(guest) == {
        "<memory>:open_door",
        "<memory>:maybe_open",
        "<memory>:inner",
        "<memory>:positional_open",
        "<memory>:splat_open",
        "<memory>:splat_unknown",
    }
    assert set(allwl) == {
        "<memory>:open_door",
        "<memory>:maybe_open",
        "<memory>:closed_door",
        "<memory>:also_closed",
        "<memory>:inner",
        "<memory>:positional_open",
        "<memory>:positional_closed",
        "<memory>:splat_open",
        "<memory>:splat_closed",
        "<memory>:splat_unknown",
    }
