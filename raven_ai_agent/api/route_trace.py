"""The trace of one chat episode for its audit row (TASKS-502 A7.1, A7.4).

One message (a Pipeline V2 job, an @iot call) opens a trace; while it is
open, the code it runs notes:

- each skill that was offered the message (it scored, the router asked it)
  and declined it (``skills/framework.py``): ``offered: <skill>, declined``;
- each provider attempt (``api/retry.py`` ``call``), counted, and each one
  that failed, with its number in the episode and its fixed cause word
  (``retry.CAUSES``): ``attempt <n>: <cause>``. A call that fails once and
  answers on its second attempt can be read back;
- the provider that answered (``api/llm_call.py``): ``provider: <name>``;
  and the number of provider requests sent: ``calls: <n>``.

Skill names, provider names and cause words are words set in code; no
question, answer or exception text is kept. Outside an open trace every
note is dropped. Nothing here raises.
"""

import contextlib
import contextvars

_TRACE = contextvars.ContextVar("raven_ai_agent_route_trace", default=None)

# a skill name, a provider name: words set in code; anything else is dropped
_WORD_OK = set("abcdefghijklmnopqrstuvwxyz0123456789-_")
MAX_LINES = 40


def _word(value) -> str:
    if not isinstance(value, str):
        return ""
    value = value.strip().lower()
    return value if value and len(value) <= 64 and set(value) <= _WORD_OK else ""


class Trace:
    def __init__(self):
        self.declined = []
        self.failed = []  # (attempt number in the episode, cause word)
        self.calls = 0
        self.provider = None


@contextlib.contextmanager
def trace():
    """Open the trace of one message (or join the one already open)."""
    current = _TRACE.get()
    if current is not None:
        yield current
        return
    t = Trace()
    token = _TRACE.set(t)
    try:
        yield t
    finally:
        _TRACE.reset(token)


def current():
    return _TRACE.get()


def note_declined(skill) -> None:
    t, name = _TRACE.get(), _word(skill)
    if t is not None and name and name not in t.declined:
        t.declined.append(name)


def note_attempt() -> None:
    t = _TRACE.get()
    if t is not None:
        t.calls += 1


def note_failed_attempt(number, cause) -> None:
    t = _TRACE.get()
    if t is not None and isinstance(number, int):
        t.failed.append((number, _word(cause) or "other"))


def note_answered(provider) -> None:
    t, name = _TRACE.get(), _word(provider)
    if t is not None and name:
        t.provider = name


def lines(t=None) -> list:
    """The audit-row lines of a trace (the open one by default)."""
    t = t if t is not None else _TRACE.get()
    if t is None:
        return []
    out = [f"offered: {s}, declined" for s in t.declined]
    out += [f"attempt {int(n)}: {c}" for n, c in t.failed]
    if t.calls or t.provider:
        out.append(f"provider: {t.provider or '-'}")
        out.append(f"calls: {int(t.calls)}")
    return out[:MAX_LINES]
