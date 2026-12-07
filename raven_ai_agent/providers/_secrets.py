"""
Secret resolution helper for LLM providers.

Why this exists
---------------
``frappe.get_single("AI Agent Settings").as_dict()`` returns Password fields
as masked stars (``"********"``) instead of the real value.  Every provider
in this app currently does:

    api_key = settings.get("openai_api_key")          # masked stars (truthy!)
    if not api_key:                                    # never True
        api_key = agent_settings.get_password(...)     # never reached

so the OpenAI/DeepSeek/Claude/MiniMax client gets initialized with the masked
stars and OpenAI rejects every call with HTTP 401.

This helper centralizes secret resolution and fixes the bug in one place.

Where a secret comes from (TASKS-472 E.4)
-----------------------------------------
Only from the ``settings`` dict, which ``raven_ai_agent.api.ai_settings.
load_settings()`` builds from AI Agent Settings with each secret of the
providers in use decrypted strictly (a ciphertext that does not decrypt stops
the load there). Masked stars are treated as missing.

There is no environment variable, no ``site_config.json`` key and no second,
quiet database read any more: those were the silent fallbacks that let a site
whose settings did not decrypt call a provider with some other key.

If nothing resolves and the secret is required, raises ``ValueError``.
"""
from __future__ import annotations

import re
from typing import Dict, Iterable, Optional

_MASKED_STARS_RE = re.compile(r"^\*+$")


def _looks_masked(value: Optional[str]) -> bool:
    """True for values like '*****...' that come from .as_dict() on Password fields."""
    if not value:
        return True
    return bool(_MASKED_STARS_RE.match(value.strip()))


def _from_settings(settings: Dict, settings_keys: Iterable[str]) -> Optional[str]:
    """settings comes from ``as_dict()``; treat masked stars as missing."""
    for k in settings_keys:
        v = settings.get(k)
        if v and not _looks_masked(str(v)):
            return str(v).strip()
    return None


def resolve_secret(
    settings: Dict,
    *,
    db_field: str,
    settings_keys: Optional[Iterable[str]] = None,
    required: bool = True,
    label: Optional[str] = None,
) -> Optional[str]:
    """Return the first non-masked secret among ``settings_keys`` of ``settings``.

    Parameters
    ----------
    settings      : the dict each provider receives (from ``load_settings()``).
    db_field      : the AI Agent Settings Password field the secret lives in;
                    the default for ``settings_keys`` and the error message.
    settings_keys : keys to try in ``settings``, in order.
    required      : if True (default), raise ValueError when nothing resolves.
    label         : human-friendly name for the error message.
    """
    settings_keys = list(settings_keys or [db_field])
    v = _from_settings(settings, settings_keys)
    if v:
        return v
    if required:
        raise ValueError(
            f"{label or db_field} not configured. Set AI Agent Settings.{db_field} "
            "in the UI (then re-save)."
        )
    return None
