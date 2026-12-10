"""TASKS-493 A11 (housekeeping, ruled).

- ``docs/AGENT_BUG_REPORTER.md`` describes the current payload;
- ``intent_resolver._call_llm`` has no LLM branch: the rule-based
  resolution only;
- ``api/handlers/base.py`` (no importer) is deleted;
- the ``get_available_providers`` shape is recorded in the changelog.

Static reads and one fake-frappe call. No provider, no socket.
"""

import ast
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PKG = os.path.join(ROOT, "raven_ai_agent")


def _read(*parts):
    with open(os.path.join(ROOT, *parts), encoding="utf-8") as fh:
        return fh.read()


def test_the_doc_lists_the_current_payload():
    from raven_ai_agent.bug_reporter import collector

    doc = _read("docs", "AGENT_BUG_REPORTER.md")
    section = doc.split("## What a bug carries", 1)[1].split("\n## ", 1)[0]
    for key in collector.PAYLOAD_KEYS:
        assert f"`{key}`" in section or key in section, key
    assert "never reads them" in section
    capture_flow = doc.split("## Capture flow", 1)[1].split("\n## ", 1)[0]
    assert "redacts secrets" not in capture_flow


def test_call_llm_is_rule_based_only(monkeypatch):
    from raven_ai_agent.api import intent_resolver

    src = _read("raven_ai_agent", "api", "intent_resolver.py")
    tree = ast.parse(src)
    [fn] = [
        n
        for n in ast.walk(tree)
        if isinstance(n, ast.FunctionDef) and n.name == "_call_llm"
    ]
    body = ast.unparse(fn)
    for needle in ("openai", "ChatCompletion", "get_password", "Raven AI Settings"):
        assert needle not in body.split('"""')[-1], needle
    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            names = [a.name for a in node.names] + [getattr(node, "module", None) or ""]
            assert not any(n.startswith("openai") for n in names)

    class Boom:
        def __getattr__(self, name):
            raise AssertionError("no SDK is touched")

    monkeypatch.setitem(sys.modules, "openai", Boom())
    resolver = intent_resolver.IntentResolver.__new__(intent_resolver.IntentResolver)
    prompt = 'USER MESSAGE: "hello there"'
    assert resolver._call_llm(prompt) == resolver._fallback_resolution(prompt)


def test_handlers_base_is_deleted_and_nothing_imports_it():
    assert not os.path.exists(os.path.join(PKG, "api", "handlers", "base.py"))
    bad = []
    for root, _dirs, files in os.walk(PKG):
        for f in files:
            if f.endswith(".py"):
                path = os.path.join(root, f)
                with open(path, encoding="utf-8") as fh:
                    text = fh.read()
                if "handlers.base" in text or "handlers import base" in text or "BaseMixin" in text:
                    bad.append(path)
    assert bad == []


def test_the_changelog_records_get_available_providers():
    log = _read("CHANGELOG.md")
    section = log.split("`get_available_providers`", 1)[1]
    for needle in ('"default"', '"providers"', '"configured"', '"models"', "unreadable", "error_ref"):
        assert needle in section, needle
