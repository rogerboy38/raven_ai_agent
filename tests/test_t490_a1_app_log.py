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


# Names that hold the user's text (or text derived from it, or an
# exception's message); a log call may use them only inside a call (len,
# type, bool, sorted...), never as the value itself. TASKS-490 review: the
# whole package, the app log AND every stdlib logger, f-strings, ``%s``
# arguments and ``.format`` arguments alike.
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
    "err",
    "ex",
    "error",
    "url",
    "command",
    "cmd",
    "step",
    "data",
    "payload",
    "question",
    "answer",
    "reply",
    "user_text",
    "user_input",
    "input_text",
    "instruction",
    "output",
}
# Attributes and ``.get`` keys of those names that are ids, flags or numbers.
SAFE_ATTRS = {
    "name",
    "channel_id",
    "status_code",
    "owner",
    "__name__",
    "source_agent",
    "target_agent",
    "action",
    "message_type",
    "value",
}
SAFE_KEYS = {"success", "confidence", "intent", "request_id", "ids", "md_path", "agent"}
LEVELS = {"debug", "info", "warning", "warn", "error", "exception", "critical", "log"}
LOGGER_NAMES = {"logger", "log", "LOG", "LOGGER", "_logger", "_log", "_LOG", "logging"}


def _bare_text(expr):
    """The text an expression shows as it is, or None."""
    node = expr
    attrs = []
    while isinstance(node, (ast.Subscript, ast.Attribute)):
        if isinstance(node, ast.Attribute):
            if node.attr in ("text", "content"):
                return ast.unparse(expr)
            attrs.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name) and node.id in TEXT_NAMES:
        if attrs and attrs[-1] in SAFE_ATTRS:
            return None
        return ast.unparse(expr)
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
        if node.func.id in ("str", "repr") and node.args and _bare_text(node.args[0]):
            return ast.unparse(expr)
        return None
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
        inner = node.func.value
        if node.func.attr == "get" and node.args:
            key = node.args[0]
            if isinstance(key, ast.Constant) and key.value in SAFE_KEYS:
                return None
            return _bare_text(inner) and ast.unparse(expr)
        if node.func.attr in ("strip", "lower", "upper", "replace", "join", "format"):
            return _bare_text(inner) and ast.unparse(expr)
    return None


def _is_logger(value):
    if (
        isinstance(value, ast.Call)
        and isinstance(value.func, ast.Name)
        and value.func.id == "app_logger"
    ):
        return True
    if isinstance(value, ast.Name) and value.id in LOGGER_NAMES:
        return True
    if isinstance(value, ast.Call) and ast.unparse(value.func) == "logging.getLogger":
        return True
    return isinstance(value, ast.Attribute) and value.attr in LOGGER_NAMES


def _log_calls(tree):
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr in LEVELS
            and _is_logger(node.func.value)
        ):
            yield node


def _text_in_log_lines(rel, tree):
    out = []
    for call in _log_calls(tree):
        for i, arg in enumerate(call.args):
            shown = []
            for v in ast.walk(arg):
                if isinstance(v, ast.FormattedValue):
                    shown.append(_bare_text(v.value))
            if i > 0 or not isinstance(arg, (ast.Constant, ast.JoinedStr)):
                # a %-argument, or a message that is a name/expression
                shown.append(_bare_text(arg))
            if (
                isinstance(arg, ast.Call)
                and isinstance(arg.func, ast.Attribute)
                and arg.func.attr == "format"
            ):
                shown += [_bare_text(x) for x in arg.args]
            out += [f"{rel}:{call.lineno} {{{s}}}" for s in shown if s]
    return out


def test_no_log_line_of_the_package_shows_user_text():
    found = []
    for rel, tree in _sources():
        found += _text_in_log_lines(rel, tree)
    assert found == []


def test_the_text_detector_sees_a_text_line():
    # The detector's positives (a negative needs its positive).
    tree = ast.parse(
        'app_logger().info(f"[x] Query: {query[:50]} {doc.text} {str(e)} {len(query)}")\n'
        'logger.warning("pipeline for: %s", command)\n'
        'logging.getLogger(__name__).info("x {}".format(step))\n'
        'self.logger.error(f"failed: {exc}")\n'
        "log.debug(f\"{type(e).__name__} {doc.name} {result.get('success')} {len(data)}\")\n"
    )
    assert _text_in_log_lines("x.py", tree) == [
        "x.py:1 {query[:50]}",
        "x.py:1 {doc.text}",
        "x.py:1 {str(e)}",
        "x.py:2 {command}",
        "x.py:3 {step}",
        "x.py:4 {exc}",
    ]


def test_the_detector_reaches_stdlib_loggers():
    """``logging.getLogger(...).info`` is a chained call: named loggers are
    found through the names they are bound to; check that the package's
    stdlib loggers are bound to one of those names."""
    bound = set()
    for rel, tree in _sources():
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Assign)
                and isinstance(node.value, ast.Call)
                and ast.unparse(node.value.func) == "logging.getLogger"
            ):
                for t in node.targets:
                    bound.add(ast.unparse(t).split(".")[-1])
    assert bound and bound <= LOGGER_NAMES, bound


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
