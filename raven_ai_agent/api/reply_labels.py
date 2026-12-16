"""TASKS-502 A7.3: the confidence and autonomy labels say something true.

- ``[CONFIDENCE: HIGH]`` only when the answer declares ``exact``: the route
  was a whole command of a stated grammar on the document it names, or a
  read that applied every filter the message gave (the stock ledger). A
  fallback, a single trigger word or an unfiltered list carries no
  confidence label at all (nothing here computes a medium or a low).
- ``[AUTONOMY: LEVEL 2]`` only for a plan waiting for its confirmation or a
  confirmed write; everything else is LEVEL 1.
- A model's own ``[CONFIDENCE: …]`` / ``[AUTONOMY: …]`` text is removed: it
  is the model's claim about itself, computed by nothing.
"""

import re

from raven_ai_agent.api import chat_guard

_SELF_LABEL = re.compile(r"\[\s*(?:CONFIDENCE|AUTONOMY)\s*:[^\]\n]*\]\s*", re.IGNORECASE)


def autonomy(result: dict) -> int:
    text = str((result or {}).get("preview") or (result or {}).get("message") or "")
    if (result or {}).get("requires_confirmation") or "Nothing has been changed yet." in text:
        return 2
    scope = chat_guard.current()
    if scope is not None and scope.confirmed:
        return 2
    return 1


def prefix(result: dict) -> str:
    if (result or {}).get("branch0_audit") is True:
        return ""  # TASKS-528 point 12: the Branch 0 audit's first line comes first, on every route
    conf = "[CONFIDENCE: HIGH] " if (result or {}).get("exact") is True else ""
    return f"{conf}[AUTONOMY: LEVEL {autonomy(result)}]\n\n"


def strip_self_labels(text):
    if not isinstance(text, str):
        return text
    return _SELF_LABEL.sub("", text).lstrip()
