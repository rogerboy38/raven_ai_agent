"""TASKS-490 A1: the app logs through its named log only, and no log line
carries the user's text.

``frappe.logger()`` without a module appends the web request's form (the
user's chat message) to every record (``frappe/utils/logger.py``); the app's
named log ``api/app_log.app_logger()`` does not. So:

1. a static walk of the package fails on any ``frappe.logger(...)`` call
   (or ``from frappe import logger``) outside ``api/app_log.py``;
2. a static walk fails on a log call whose f-string puts the user's text
   (query, message text, pending command, a scanner query, the intent
   resolver's input, a skill result, a remote body) in the message
   directly: those lines log lengths, ids and classes instead;
3. DeepSeek's and the voice module's error lines carry no remote body
   (run with a fake logger that keeps every record).

No network: the DeepSeek client is a stub object and ``requests.post`` of
the voice module is replaced.
"""

import ast
import os
import sys
from types import SimpleNamespace

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PKG = os.path.join(ROOT, "raven_ai_agent")
APP_LOG = os.path.join("api", "app_log.py")


def _sources():
    for dp, dn, fn in os.walk(PKG):
        dn[:] = [d for d in dn if d not in ("tests", "__pycache__")]
        for f in fn:
            if f.endswith(".py") and not f.startswith("test"):
                p = os.path.join(dp, f)
                with open(p, encoding="utf-8") as fh:
                    yield os.path.relpath(p, PKG), ast.parse(fh.read(), p)


def _is_frappe_logger_call(node):
    if not isinstance(node, ast.Call):
        return False
    f = node.func
    # ``frappe.logger(...)`` and any ``<expr naming frappe>.logger(...)``
    # (``(frappe_module or frappe).logger`` in app_log.py).
    return (
        isinstance(f, ast.Attribute)
        and f.attr == "logger"
        and any(
            isinstance(n, ast.Name) and n.id in ("frappe", "_frappe")
            for n in ast.walk(f.value)
        )
    )


def test_no_frappe_logger_call_outside_the_app_log():
    found = []
    for rel, tree in _sources():
        if rel == APP_LOG:
            continue
        for node in ast.walk(tree):
            if _is_frappe_logger_call(node):
                found.append(f"{rel}:{node.lineno}")
            if (
                isinstance(node, ast.ImportFrom)
                and node.module == "frappe"
                and any(a.name == "logger" for a in node.names)
            ):
                found.append(f"{rel}:{node.lineno} (import)")
    assert found == []


def test_the_walk_sees_the_app_log_itself():
    # The detector's positive: app_log.py has the one allowed call.
    trees = dict(_sources())
    assert any(_is_frappe_logger_call(n) for n in ast.walk(trees[APP_LOG]))


# Names that hold the user's text (or text derived from it) on the paths the
# letter lists; a log f-string may use them only inside a call (len, type,
# bool, sorted...), never as the value itself.
TEXT_NAMES = {
    "query",
    "q",
    "q_lower",
    "query_lower",
    "raw_text",
    "plain_text",
    "text",
    "message",
    "prompt",
    "pending_cmd",
    "result",
    "validator_result",
    "fix_result",
    "response",
    "resp",
    "body",
    "content",
    "e",
    "exc",
    "url",
}
LEVELS = {"debug", "info", "warning", "error", "exception", "critical"}


def _bare_text(expr):
    """The text name an f-string value shows as it is, or None."""
    node = expr
    while isinstance(node, (ast.Subscript, ast.Attribute)):
        if isinstance(node, ast.Attribute) and node.attr in ("text", "content"):
            return ast.unparse(expr)
        node = node.value
    if isinstance(node, ast.Name) and node.id in TEXT_NAMES:
        if isinstance(expr, ast.Attribute) and expr.attr in (
            "name",
            "channel_id",
            "status_code",
        ):
            return None
        return ast.unparse(expr)
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id in ("str", "repr")
    ):
        if node.args and _bare_text(node.args[0]):
            return ast.unparse(expr)
    return None


def _log_calls(tree):
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr in LEVELS
            and isinstance(node.func.value, ast.Call)
            and isinstance(node.func.value.func, ast.Name)
            and node.func.value.func.id == "app_logger"
        ):
            yield node


# The files of the lines the letter names (chat hook, workflow, scanner,
# intent resolver, skill router, DeepSeek, voice) plus their twins.
NAMED_FILES = {
    os.path.join("api", "agent.py"),
    os.path.join("api", "command_router.py"),
    os.path.join("api", "handlers", "base.py"),
    os.path.join("api", "context_builder.py"),
    os.path.join("api", "intent_resolver.py"),
    os.path.join("skills", "router.py"),
    os.path.join("skills", "data_quality_scanner", "skill.py"),
    os.path.join("skills", "bom_agent", "skill.py"),
    os.path.join("skills", "migration_fixer", "skill.py"),
    os.path.join("providers", "deepseek.py"),
    os.path.join("voice", "elevenlabs.py"),
    os.path.join("bug_reporter", "destinations", "github.py"),
}


def _text_in_log_lines(rel, tree):
    out = []
    for call in _log_calls(tree):
        for arg in call.args:
            for v in ast.walk(arg):
                if isinstance(v, ast.FormattedValue):
                    shown = _bare_text(v.value)
                    if shown:
                        out.append(f"{rel}:{call.lineno} {{{shown}}}")
    return out


def test_no_log_line_of_the_named_paths_shows_user_text():
    found = []
    trees = dict(_sources())
    for rel in sorted(NAMED_FILES):
        found += _text_in_log_lines(rel, trees[rel])
    assert found == []


def test_the_text_detector_sees_a_text_line():
    # The detector's positive (a negative needs its positive).
    tree = ast.parse(
        'app_logger().info(f"[x] Query: {query[:50]} {doc.text} {str(e)} {len(query)}")'
    )
    assert _text_in_log_lines("x.py", tree) == [
        "x.py:1 {query[:50]}",
        "x.py:1 {doc.text}",
        "x.py:1 {str(e)}",
    ]


# --- behaviour: DeepSeek and voice keep no remote body ---------------------
MARK = "REMOTE-BODY-MARK-4907"


@pytest.fixture()
def records(monkeypatch):
    rec = []

    class _Log:
        handlers, filters = [], []

        def __getattr__(self, level):
            return lambda msg, *a, **kw: rec.append((level, str(msg)))

    fr = sys.modules["frappe"]
    monkeypatch.setattr(fr, "logger", lambda *a, **kw: _Log(), raising=False)
    return rec


def test_deepseek_error_line_has_no_body(records):
    from raven_ai_agent.providers import deepseek

    class _Err(Exception):
        status_code = 400

    def create(**kw):
        raise _Err(f"Error code: 400 - {{'error': '{MARK}'}}")

    p = deepseek.DeepSeekProvider.__new__(deepseek.DeepSeekProvider)
    p.settings, p.default_model = {}, "deepseek-chat"
    p.client = SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=create))
    )
    with pytest.raises(_Err):
        p.chat([{"role": "user", "content": "hi"}])
    lines = [m for _, m in records if "[DeepSeek]" in m]
    assert lines and all(MARK not in m for m in lines)
    assert "_Err" in lines[0] and "400" in lines[0]


def test_voice_error_line_has_no_body(records, monkeypatch):
    from raven_ai_agent.voice import elevenlabs

    resp = SimpleNamespace(
        status_code=401, text=f"denied {MARK}", content=f"denied {MARK}".encode()
    )
    monkeypatch.setattr(elevenlabs.requests, "post", lambda *a, **kw: resp)
    v = elevenlabs.ElevenLabsVoice.__new__(elevenlabs.ElevenLabsVoice)
    v.api_key, v.headers, v.default_voice_id = "k", {}, "rachel"
    try:
        v.text_to_speech("hello")
    except Exception:
        pass
    lines = [m for _, m in records if "[ElevenLabs]" in m]
    assert lines and all(MARK not in m for m in lines)
    assert "401" in lines[0]
