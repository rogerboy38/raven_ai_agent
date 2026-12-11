"""TASKS-501 F5: the V1 TaskValidator took the confirm prefix off before its
data-quality-scanner fallback, so a scanner fix could never be confirmed on
V1. The prefix (and only a real one) now goes through to the scanner.

DB-free (tests/conftest.py, tests/t501_fakes.py); no network.
"""

from unittest.mock import MagicMock

import pytest

from t501_fakes import World


@pytest.fixture()
def v(monkeypatch):
    World(monkeypatch)
    from raven_ai_agent.agents import task_validator as tv

    val = tv.TaskValidator.__new__(tv.TaskValidator)
    val.seen = []
    val.scanner = MagicMock()
    val.scanner.handle = MagicMock(side_effect=lambda q, *a, **k: val.seen.append(q) or {"handled": True, "response": "x"})
    monkeypatch.setattr(tv.TaskValidator, "_write_command", lambda self, q: None)
    return val


@pytest.mark.parametrize("text,passed", [
    ("!apply fix SAL-QTN-2024-00001", "!apply fix SAL-QTN-2024-00001"),
    ("apply fix SAL-QTN-2024-00001", "apply fix SAL-QTN-2024-00001"),
    ("apply fix SAL-QTN-2024-00001 !", "apply fix SAL-QTN-2024-00001 !"),
])
def test_the_scanner_fallback_gets_the_confirm_prefix_back(v, text, passed):
    v.handle(text, {})
    assert v.seen == [passed]
