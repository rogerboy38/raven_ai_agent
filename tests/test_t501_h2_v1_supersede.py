"""TASKS-501 H2: the V1 path of the G4 race fix. The V1 hook runs its scope
with the message name, so a plan whose message has been followed by a
later message of the author (noted while the command ran, before or after
the write) is not kept: the reply is SUPERSEDED and a later confirmation
does nothing. The V1Chat harness gives every message its own name.

DB-free (tests/conftest.py, tests/t501_fakes.py); no network, no provider.
"""

from t501_fakes import AUTHOR, V1Chat
from test_t501_g4_v2_race import WO, _cg, w  # noqa: F401  (fixture)


def _note_on_write(monkeypatch, later):
    cache = _cg()._cache()
    real = cache.set_value

    def set_value(key, value, *a, **k):
        real(key, value, *a, **k)
        if key.startswith("raven_chat_pending:"):
            _cg().note_message(AUTHOR, "CH-1", later)  # the author's next message arrived

    monkeypatch.setattr(cache, "set_value", set_value)
    return real


def test_v1_a_plan_followed_by_a_later_message_is_not_kept(w, monkeypatch):  # noqa: F811
    chat = V1Chat(w, monkeypatch)
    real = _note_on_write(monkeypatch, "MSG-LATER")
    out = chat.say(f"@manufacturing submit wo {WO}")
    assert _cg().SUPERSEDED in out
    monkeypatch.setattr(_cg()._cache(), "set_value", real)
    assert chat.say("@manufacturing confirm") == _cg().NOTHING_TO_CONFIRM and w.submitted == []


def test_v1_names_every_message(w, monkeypatch):  # noqa: F811
    chat = V1Chat(w, monkeypatch)
    chat.say("hello, no agent here")
    chat.say("still no agent")
    assert _cg()._cache().get_value(f"raven_chat_last:{AUTHOR}:CH-1") == "MSG-2"


def test_v1_without_a_later_message_the_plan_is_kept(w, monkeypatch):  # noqa: F811
    chat = V1Chat(w, monkeypatch)
    assert "confirm" in chat.say(f"@manufacturing submit wo {WO}")
    chat.say("@manufacturing confirm")
    assert w.submitted == [WO]
