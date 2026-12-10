"""TASKS-490 A1: the app logs through its named log only, and no log line
carries the user's text.

``frappe.logger()`` without a module appends the web request's form (the
user's chat message) to every record (``frappe/utils/logger.py``); the app's
named log ``api/app_log.app_logger()`` does not. So:

1. a static walk of the package fails on any ``frappe.logger(...)`` call
   (or ``from frappe import logger``) outside ``api/app_log.py``;
2. (TASKS-493 A1: moved to ``test_t493_a1_log_allowlist.py``, an
   allowlist of safe forms instead of a list of names);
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


# TASKS-493 A1: the name-list detector that stood here (a list of variable
# names that hold text) is replaced by the allowlist detector of
# ``t493_log_allowlist`` (``test_t493_a1_log_allowlist.py``): a log line is
# built only from safe forms, whatever its variables are called.
from t493_log_allowlist import LOGGER_NAMES  # noqa: E402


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
