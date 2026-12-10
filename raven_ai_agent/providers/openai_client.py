"""Every OpenAI SDK client of the app is built here (TASKS-475e ruling 5).

The installed SDK (openai 2.44.0, ``openai/_client.py``, ``OpenAI.__init__``)
fills each argument left as None from the environment: ``api_key`` from
``OPENAI_API_KEY``, ``admin_api_key`` from ``OPENAI_ADMIN_KEY``,
``organization`` from ``OPENAI_ORG_ID``, ``project`` from
``OPENAI_PROJECT_ID``, ``webhook_secret`` from ``OPENAI_WEBHOOK_SECRET`` and
``base_url`` from ``OPENAI_BASE_URL``; it also merges ``OPENAI_CUSTOM_HEADERS``
into the headers of every request (after the key's ``Authorization``, so it
could replace it). ``OPENAI_API_BASE`` is the 0.x name and 2.x reads it
nowhere.

So ``build_client`` passes the key and the base URL explicitly (refusing a
missing one rather than letting the SDK look it up), and then drops what the
SDK took from the environment: organization, project, admin key, webhook
secret and the custom headers. No ``OPENAI_*`` variable can change where a
request goes or which credentials it carries.

The SDK class is passed in by the caller (each module's own ``OpenAI``
name), so the tests that stub a module's ``OpenAI`` keep stubbing it.
"""

# OpenAI's public API, for the clients whose provider is OpenAI itself
# (AI Agent Settings has no URL field for it).
OPENAI_BASE_URL = "https://api.openai.com/v1"

# TASKS-490 A5: the SDK's own read timeout (openai 2.44.0 ``DEFAULT_TIMEOUT``
# is 600 s, connect 5 s); each attempt asks min(this, the budget left). The
# SDK's own retries are off (``max_retries=0``): ``api/retry.py`` is the only
# place a request is retried, and an HTTP answer (429, 5xx) is never retried.
CLIENT_READ_TIMEOUT = 600.0


def build_client(sdk_class, api_key, base_url, **kwargs):
    """``sdk_class(api_key=..., base_url=..., **kwargs)`` with nothing from
    the environment. ``api_key`` and ``base_url`` must be non-empty strings."""
    if not isinstance(api_key, str) or not api_key:
        raise ValueError("OpenAI client: no API key given")
    if not isinstance(base_url, str) or not base_url.strip():
        raise ValueError("OpenAI client: no base URL given")
    kwargs.setdefault("max_retries", 0)  # TASKS-490 A5
    # TASKS-490 A9 (485 m2, m3): the certifi CA context, not SSL_CERT_FILE /
    # SSL_CERT_DIR; SDK loggers not left at OPENAI_LOG's level.
    from raven_ai_agent.providers import transport

    transport.quiet_sdk_logs()
    kwargs.setdefault("http_client", transport.openai_http_client())
    client = sdk_class(api_key=api_key, base_url=base_url, **kwargs)
    for name in ("organization", "project", "admin_api_key", "webhook_secret"):
        setattr(client, name, None)
    client._custom_headers = dict(kwargs.get("default_headers") or {})
    return client
