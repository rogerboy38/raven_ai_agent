"""
GitHub PAT resolution for the bug reporter (not an AI provider secret).

TASKS-472 E.4 cut the shared ``providers._secrets.resolve_secret`` down to the
AI Agent Settings dict only: no environment variable, no ``site_config.json``
key, no quiet database read. That rule is about AI PROVIDERS. The bug
reporter's GitHub token is not one, and it used the same chain for its own
sources until 9f28871d, so it keeps them here, in its own helper, and the
provider helper stays strict.

Resolution order (first non-empty, non-masked value wins), exactly as at
9f28871d:

1. Environment: ``RAVEN_BUG_REPORTER_GITHUB_TOKEN``, then ``GITHUB_TOKEN``.
2. ``site_config.json`` via ``frappe.conf``: ``bug_reporter_github_token``.
3. The Password field ``AI Agent Settings.bug_reporter_github_token``,
   decrypted with ``raise_exception=False`` (a stale ciphertext gives None).

Returns None when nothing resolves; it never raises.
"""

from __future__ import annotations

import os
import re
from typing import Iterable, Optional

import frappe

from raven_ai_agent.api.app_log import app_logger  # TASKS-490 A1

ENV_VARS = ("RAVEN_BUG_REPORTER_GITHUB_TOKEN", "GITHUB_TOKEN")
SITE_CONFIG_KEYS = ("bug_reporter_github_token",)
DB_DOCTYPE = "AI Agent Settings"
DB_FIELD = "bug_reporter_github_token"

_MASKED_STARS_RE = re.compile(r"^\*+$")


def _looks_masked(value: Optional[str]) -> bool:
    if not value:
        return True
    return bool(_MASKED_STARS_RE.match(value.strip()))


def _from_env(names: Iterable[str]) -> Optional[str]:
    for name in names:
        v = os.environ.get(name)
        if v and not _looks_masked(v):
            return v.strip()
    return None


def _from_site_config(keys: Iterable[str]) -> Optional[str]:
    try:
        conf = frappe.conf or {}
    except Exception:  # noqa: BLE001
        return None
    for k in keys:
        v = conf.get(k)
        if v and not _looks_masked(str(v)):
            return str(v).strip()
    return None


def _from_db(doctype: str, fieldname: str) -> Optional[str]:
    try:
        from frappe.utils.password import get_decrypted_password

        v = get_decrypted_password(doctype, doctype, fieldname, raise_exception=False)
        if v and not _looks_masked(v):
            return v.strip()
    except Exception as exc:  # noqa: BLE001
        app_logger().debug(
            f"[bug_reporter] get_decrypted_password({doctype}.{fieldname}) failed: {type(exc).__name__}"
        )
    return None


def resolve_github_token() -> Optional[str]:
    """The bug reporter's GitHub PAT, or None."""
    for source_name, getter in (
        ("env", lambda: _from_env(ENV_VARS)),
        ("site_config", lambda: _from_site_config(SITE_CONFIG_KEYS)),
        ("db", lambda: _from_db(DB_DOCTYPE, DB_FIELD)),
    ):
        v = getter()
        if v:
            app_logger().debug(
                f"[bug_reporter] resolved Bug Reporter GitHub PAT from {source_name}"
            )
            return v
    return None
