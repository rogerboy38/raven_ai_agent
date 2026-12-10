"""
GitHub destination — file an issue on the per-app rogerboy38bis fork.

Uses requests directly (no extra deps).  PAT is resolved by the bug reporter's
own ``bug_reporter._token.resolve_github_token`` (env, site config, then the
decrypted field), not by the AI-provider secret helper.
"""
from __future__ import annotations

import json
from typing import Any, Dict, Optional

import frappe

from raven_ai_agent.api.app_log import app_logger  # TASKS-490 A1
try:
    import requests
    HAVE_REQUESTS = True
except ImportError:  # pragma: no cover
    HAVE_REQUESTS = False


_GITHUB_API = "https://api.github.com"
_DEFAULT_OWNER = "rogerboy38bis"

# Mapping from Frappe app name (filesystem) to GitHub repo name.
# Some apps use a different name on GitHub than on disk; verified 2026-05-02.
_FRAPPE_APP_TO_GITHUB_REPO = {
    "amb_print": "amb_print_app",   # Frappe folder 'amb_print' → repo 'amb_print_app'
}


# ---- config ----- #
def _resolve_token() -> Optional[str]:
    """PAT for the rogerboy38bis namespace."""
    try:
        from raven_ai_agent.bug_reporter._token import resolve_github_token
        return resolve_github_token()
    except Exception as exc:  # noqa: BLE001
        app_logger().debug(f"[bug_reporter] github token resolve failed: {type(exc).__name__}")
        return None


def _resolve_owner() -> str:
    try:
        v = (frappe.conf or {}).get("bug_reporter_github_owner")
        if v:
            return str(v).strip()
        v = frappe.db.get_single_value("AI Agent Settings", "bug_reporter_github_owner")
        if v:
            return str(v).strip()
    except Exception:  # noqa: BLE001
        pass
    return _DEFAULT_OWNER


def _resolve_repo_for_app(app: str) -> str:
    """Return the destination repo for a given app.

    Fallback chain:
      1. AI Agent Settings.bug_reporter_github_repo_map JSON  (per-app override)
      2. site_config.json: bug_reporter_github_repo_map  (per-app override)
      3. <owner>/<app>   (the fork)
      4. <owner>/raven_ai_agent  (the _default fallback)
    """
    owner = _resolve_owner()
    candidates: Dict[str, str] = {}

    # site_config map
    try:
        m = (frappe.conf or {}).get("bug_reporter_github_repo_map") or {}
        if isinstance(m, dict):
            candidates.update({str(k): str(v) for k, v in m.items()})
    except Exception:  # noqa: BLE001
        pass

    # AI Agent Settings map (stored as JSON Long Text)
    try:
        raw = frappe.db.get_single_value("AI Agent Settings", "bug_reporter_github_repo_map")
        if raw:
            m = json.loads(raw)
            if isinstance(m, dict):
                candidates.update({str(k): str(v) for k, v in m.items()})
    except Exception:  # noqa: BLE001
        pass

    if app in candidates:
        return candidates[app]
    if "_default" in candidates:
        return candidates["_default"]

    # Convention: the rogerboy38bis fork keeps the same name as upstream.
    # Apply the Frappe-app → GitHub-repo translation when the names differ.
    repo_name = _FRAPPE_APP_TO_GITHUB_REPO.get(app, app)
    return f"{owner}/{repo_name}"


# ---- public API ----- #
def publish(payload: Dict[str, Any]) -> Optional[str]:
    """Create a GitHub issue on the per-app fork.  Returns the issue URL,
    or None if disabled / not configured / failed."""
    if not HAVE_REQUESTS:
        app_logger().warning("[bug_reporter] requests not available; skipping GitHub")
        return None

    token = _resolve_token()
    if not token:
        # Not configured.  Not an error.
        return None

    repo = _resolve_repo_for_app(payload.get("app") or "raven_ai_agent")
    title, body, labels = _build_issue(payload)

    url = f"{_GITHUB_API}/repos/{repo}/issues"
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "raven_ai_agent-bug-reporter",
    }
    data = {"title": title, "body": body, "labels": labels}
    try:
        resp = requests.post(url, json=data, headers=headers, timeout=10)
    except Exception as exc:  # noqa: BLE001
        app_logger().warning(f"[bug_reporter] github post failed: {type(exc).__name__}")
        return None

    if resp.status_code == 410:
        # Issues are disabled on the fork.  Try _default fallback once.
        fallback = _resolve_repo_for_app("_default")
        if fallback != repo:
            url2 = f"{_GITHUB_API}/repos/{fallback}/issues"
            try:
                resp = requests.post(url2, json=data, headers=headers, timeout=10)
            except Exception as exc:  # noqa: BLE001
                app_logger().warning(f"[bug_reporter] github fallback post failed: {type(exc).__name__}")
                return None

    if not (200 <= resp.status_code < 300):
        app_logger().warning(  # TASKS-490 A1: no remote body
            f"[bug_reporter] github issue create returned {resp.status_code} "
            f"({len(resp.content or b'')} bytes)"
        )
        return None

    try:
        return resp.json().get("html_url")
    except Exception:  # noqa: BLE001
        return None


# ---- formatting ---- #
def _build_issue(payload: Dict[str, Any]) -> tuple[str, str, list[str]]:
    fp = payload.get("fp")
    env = payload.get("env")
    bot = payload.get("bot") or "?"
    intent = payload.get("intent") or "?"
    sev = payload.get("severity") or "Medium"
    cls = payload.get("failure_class") or "exception"
    exc = payload.get("exception") or {}

    title = f"[{env}][bug:{fp}] {bot}/{intent} — {(exc.get('type') or cls)}"[:200]

    body_parts = [
        "## Auto-detected by raven_ai_agent.bug_reporter",
        "",
        f"- **Fingerprint:** `{fp}`",
        f"- **Environment:** `{env}`",
        f"- **App:** `{payload.get('app')}`",
        f"- **Severity:** **{sev}**",
        f"- **Bot:** `{bot}`",
        f"- **Intent:** `{intent}`",
        f"- **Failure class:** `{cls}`",
        "",
        # TASKS-475 G.2: the ref, provider, model, status and exception
        # class only. No query, message, traceback, result text, telemetry
        # or user: a payload queued by an older version may still hold
        # them, and they are not read.
        f"- **Ref:** `{payload.get('ref') or '-'}`",
        f"- **Provider:** `{payload.get('provider') or '-'}`",
        f"- **Model:** `{payload.get('model') or '-'}`",
        f"- **Status:** `{payload.get('status') or '-'}`",
        f"- **Exception class:** `{exc.get('type') or '-'}`",
    ]

    body_parts += [
        "",
        "---",
        "",
        "### Reproduction & fix discipline",
        "",
        "**Mandatory:** bug-fix work happens on a dedicated branch on this fork "
        "(e.g. `bug/" + str(fp) + "`), never on `main`. The fork's `main` must "
        "stay in sync with upstream `rogerboy38/<app>`. Open a PR back to "
        "upstream once the fix is verified.",
    ]

    labels = [f"bug:auto-detected", f"sev:{sev.lower()}", f"env:{env}", f"bot:{bot}"]
    return title, "\n".join(body_parts), labels
