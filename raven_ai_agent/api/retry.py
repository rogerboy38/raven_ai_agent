"""Retry of connection failures and timeouts, with progress shown (TASKS-490 A5).

One helper, ``call(fn, ...)``, is the only place a provider client's request
is retried. Every provider client sends its request through it: the OpenAI
SDK clients (OpenAI, DeepSeek, Ollama: chat, stream open, reasoning,
embeddings), MiniMax (httpx), Claude (anthropic SDK) and the OpenAI
call-back relay (requests). The SDKs' own retries are off
(``max_retries=0``), so nothing else retries.

Retried (``is_retryable``): a connection that could not be opened (DNS,
refused, unreachable, TLS handshake; httpx ``ConnectError`` /
``ConnectTimeout``, urllib3 ``NewConnectionError`` / ``NameResolutionError``
/ ``ConnectTimeoutError``, ``ConnectionRefusedError``, ``socket.gaierror``,
``ssl.SSLError``, ``OSError`` with ENETUNREACH / EHOSTUNREACH / ECONNREFUSED
/ ETIMEDOUT), and any timeout (httpx ``TimeoutException``, requests
``Timeout``, urllib3 ``ReadTimeoutError``, ``TimeoutError``, the SDKs'
``APITimeoutError``); an SDK ``APIConnectionError`` whose cause is not a
known after-open failure. Not retried: any HTTP answer (an exception that
carries a status code: 402, 404, 429, 5xx...), a refusal, a parse error, a
connection that broke after it was open (``ReadError``,
``RemoteProtocolError``, reset): those fail at once, as before.

The owner's ruling (9 Dec): a retry re-asks the same provider and never
switches; ``fallback_provider`` keeps its behaviour (asked once after the
default's retries are used up, with its own retries).

Bounds (Node B's choice: the loop stays where the call is, with a deadline).
An *episode* is one user message (or one non-chat call): every attempt of
every provider in it shares one deadline.
- Each attempt: connect timeout ``CONNECT_TIMEOUT`` (5 s); read timeout =
  min(the client's own, the budget left).
- Backoff 1 s, 2 s, 4 s, 8 s, 16 s; no retry starts with less than
  ``MIN_ATTEMPT_BUDGET`` (15 s) of budget left after its backoff.
- Budget: ``REQUEST_BUDGET`` (90 s) when the call runs inside a web request
  (Frappe's web limit is 120 s), ``JOB_BUDGET`` (240 s) in a background job
  (Pipeline V2's job is enqueued with ``timeout=300``: 60 s margin).
- ``provider_retries`` in AI Agent Settings: default 3, 0 = none, at most 5
  (validated by the DocType; a stored value outside 0..5 is clamped here).

Progress (chat paths only): when the first retry starts, ONE short bilingual
line is posted in the channel by the bot that will answer, and that same
Raven Message is edited for each later retry ("Retrying 2 of 3... /
Reintentando 2 de 3..."); never one message per attempt. Raven publishes the
edit itself (``RavenMessage.before_validate`` sets ``is_edited`` when the
text changes; ``on_update`` publishes ``message_edited``). The line stays as
it is after the episode: the answer, or the failure sentence with its ref and
the number of attempts, follows it. Non-chat callers (hooks, jobs, the relay)
retry without a progress line.

TASKS-490 review 4: a whitelisted function that reaches a provider is
wrapped in ``one_episode``, so all its provider calls in one web request
share one deadline (``REQUEST_BUDGET``), instead of each ``call`` opening
its own. The per-attempt timeouts bound each phase (connect, then each
read of the socket); they are not a wall-clock cap on an attempt: a
server that keeps sending bytes slowly can hold one attempt past the read
timeout. The episode's deadline bounds when the next attempt may start.

TASKS-493 A8: the first ``call`` in an episode always gets its first
attempt, whatever the clock says; after that, once the episode's deadline
has passed, no attempt starts (a later ``call`` in a spent episode raises
``BudgetSpent`` at once; a retry needs ``MIN_ATTEMPT_BUDGET`` left after its
backoff), and a fallback provider is asked only with ``MIN_ATTEMPT_BUDGET``
left (``require_room``).
``call(..., retryable=)`` lets a caller narrow what is retried (the relay:
no TLS failure, see ``openai_webhook.relay_retryable``).

TASKS-501 A6 (VM3 minor 4): the name lookup and the number of addresses.
A name lookup runs before the connect timeout starts and is not bounded by
it; the resolver's defaults (glibc: ``timeout:5``, ``attempts:2``, at most
three name servers) let one lookup take 5 s x 2 x 3 = 30 s. And the connect
timeout applies to EACH address the name resolves to (the standard
library's ``create_connection``, httpx and requests all try the addresses
one after the other). So, inside an episode, every name lookup of the
thread goes through ``bounded_getaddrinfo`` (installed on the first
``call``; outside an episode it is the plain lookup): it waits at most
``LOOKUP_TIMEOUT`` for the resolver (then ``LookupTimedOut``, a
``socket.gaierror``: cause ``dns``, retried like any lookup failure) and
hands back at most ``MAX_ADDRESSES`` addresses. The TLS handshake runs
under the connect timeout too (httpcore's ``start_tls`` and urllib3's
socket both take it). The last attempt of a web request starts before the
deadline with r seconds left; each phase is then bounded by min(5 s, r)
and the read by r, so it ends by:

=====================================  ===========  =====================
term                                   with bound   resolver alone
=====================================  ===========  =====================
start of the last attempt (budget)        90 s          90 s
name lookup                               10 s          30 s (3 x 5 s x 2)
connect: addresses x 5 s                  10 s (2)      10 s (2), +5 s each
TLS handshake (connect limit)              5 s           5 s
**end, at most**                       **115 s**       135 s
web limit (``WEB_LIMIT``)                 120 s         120 s
=====================================  ===========  =====================

i.e. REQUEST_BUDGET + LOOKUP_TIMEOUT + (MAX_ADDRESSES + 1) x CONNECT_TIMEOUT
= 115 s < 120 s (the read phase of the last attempt is inside its r). A
resolver thread that outlives its wait finishes on its own (a daemon
thread); its answer is dropped.

TASKS-501 A6 (VM3 minor 5): ``BudgetSpent`` is not a timeout: no provider
was asked. Its status word is ``budget spent`` (``llm_call.classify``), its
cause word ``budget``, and it is never retried.
"""

import contextlib
import contextvars
import errno
import functools
import socket
import threading
import time

DEFAULT_RETRIES = 3
MAX_RETRIES = 5
CONNECT_TIMEOUT = 5.0
BACKOFF = (1.0, 2.0, 4.0, 8.0, 16.0)
MIN_ATTEMPT_BUDGET = 15.0
REQUEST_BUDGET = 90.0
JOB_BUDGET = 240.0
SETTINGS_FIELD = "provider_retries"
# TASKS-501 A6 (minor 4): our own bound on one name lookup inside an
# episode, and the addresses a connect may try (see the module docstring).
LOOKUP_TIMEOUT = 10.0
MAX_ADDRESSES = 2
# TASKS-493 A8's name for the lookup term of the bound (now our own timeout).
LOOKUP_ALLOWANCE = LOOKUP_TIMEOUT
# The resolver's defaults (glibc resolv.conf: timeout 5 s, 2 attempts, at
# most 3 name servers): one lookup, unbounded, takes up to 30 s.
RESOLVER_TIMEOUT, RESOLVER_ATTEMPTS, RESOLVER_SERVERS = 5.0, 2, 3
WEB_LIMIT = 120.0  # Frappe's web request limit (gunicorn timeout, 120 s)
WORST_CASE = REQUEST_BUDGET + LOOKUP_TIMEOUT + (MAX_ADDRESSES + 1) * CONNECT_TIMEOUT

PROGRESS_TEXT = "Retrying {k} of {n}… / Reintentando {k} de {n}…"

_OPEN_FAILURES = {
    "ConnectError",
    "ConnectTimeout",
    "NewConnectionError",
    "NameResolutionError",
    "ConnectTimeoutError",
    "ConnectionRefusedError",
    "gaierror",
    "SSLError",
}
# The classes that say the connection could not be opened (TASKS-490
# review 2: SSLError is not one of them on its own; see is_retryable).
_CONNECT = _OPEN_FAILURES - {"SSLError"}
_CERTIFICATE = {"SSLCertVerificationError", "CertificateError"}
_TIMEOUTS = {
    "TimeoutException",
    "ReadTimeout",
    "WriteTimeout",
    "PoolTimeout",
    "Timeout",
    "ReadTimeoutError",
    "TimeoutError",
    "timeout",
    "APITimeoutError",
}
_AFTER_OPEN = {
    "ReadError",
    "WriteError",
    "RemoteProtocolError",
    "ProtocolError",
    "ChunkedEncodingError",
    "ConnectionResetError",
    "ConnectionAbortedError",
    "BrokenPipeError",
    "IncompleteRead",
}
_OPEN_ERRNOS = {
    getattr(errno, n)
    for n in (
        "ECONNREFUSED",
        "ENETUNREACH",
        "EHOSTUNREACH",
        "ETIMEDOUT",
        "EHOSTDOWN",
        "ENETDOWN",
    )
    if hasattr(errno, n)
}


def chain(exc, limit=24):
    """``exc`` and the exceptions behind it: ``__cause__``, ``__context__``,
    urllib3's ``reason`` and exceptions passed as arguments (requests wraps
    urllib3's ``MaxRetryError`` that way). Never reads a message."""
    out, todo, seen = [], [exc], set()
    while todo and len(out) < limit:
        e = todo.pop(0)
        if not isinstance(e, BaseException) or id(e) in seen:
            continue
        seen.add(id(e))
        out.append(e)
        todo += [
            getattr(e, "__cause__", None),
            getattr(e, "__context__", None),
            getattr(e, "reason", None),
        ]
        todo += [a for a in getattr(e, "args", ()) if isinstance(a, BaseException)]
    return out


def _names(e):
    return {c.__name__ for c in type(e).__mro__}


def _status_code(e):
    for value in (
        getattr(e, "status_code", None),
        getattr(getattr(e, "response", None), "status_code", None),
    ):
        if isinstance(value, int) and not isinstance(value, bool):
            return value
    return None


def is_retryable(exc) -> bool:
    """True for a connection that could not be opened and for a timeout.

    TASKS-490 review 2: the first decisive link of the chain (the exception
    itself, then what it was raised from) wins, so a failure after the
    connection opened (``ReadError``, ``RemoteProtocolError``, a reset, or an
    SDK ``APIConnectionError`` caused by one) is never retried, whatever
    ``ssl.SSLError`` or ``OSError`` it carries further down. An
    ``SSLError`` or an ``OSError`` with an open-failure errno counts only
    on its own (the exception itself) or under a connect class (which
    decides first). A certificate that fails verification is never retried
    (it fails the same way again); its cause word stays ``tls``.
    """
    links = chain(exc)
    if any(isinstance(e, BudgetSpent) for e in links):
        return False  # TASKS-501 A6: no provider was asked; nothing to retry
    if any(_status_code(e) is not None for e in links):
        return False  # an HTTP answer
    if any(_names(e) & _CERTIFICATE for e in links):
        return False
    for i, e in enumerate(links):
        names = _names(e)
        if names & _AFTER_OPEN:
            return False
        if names & (_CONNECT | _TIMEOUTS):
            return True
        if i == 0 and (
            "SSLError" in names
            or (isinstance(e, OSError) and getattr(e, "errno", None) in _OPEN_ERRNOS)
        ):
            return True
    # an SDK connection error with nothing decisive behind it
    return any("APIConnectionError" in _names(e) for e in links)


class BudgetSpent(Exception):
    """TASKS-493 A8: the episode has no room left for this attempt.

    TASKS-501 A6 (minor 5): not a ``TimeoutError`` (no provider was asked,
    so nothing timed out): status ``budget spent``, cause ``budget``, never
    retried."""


class LookupTimedOut(socket.gaierror):
    """TASKS-501 A6 (minor 4): the resolver gave no answer within
    ``LOOKUP_TIMEOUT``. A ``gaierror`` (EAI_AGAIN): cause ``dns``, retried."""


# TASKS-490 A6: the cause word of an Error Log row, a closed list. Chosen
# from exception classes and errno numbers only, never from a message.
# TASKS-501 A6: ``budget`` for ``BudgetSpent``.
CAUSES = ("dns", "refused", "tls", "unreachable", "timeout", "budget", "other")
# TASKS-490 review 7: urllib3's LocationParseError (a bad URL) is "other".
_DNS = {"gaierror", "herror", "NameResolutionError"}
_TLS = {"SSLError", "CertificateError"}
_REFUSED = {"ConnectionRefusedError"}
_DNS_ERRNOS = {
    getattr(socket, n)
    for n in ("EAI_NONAME", "EAI_AGAIN", "EAI_FAIL", "EAI_NODATA", "EAI_ADDRFAMILY")
    if hasattr(socket, n)
}
_REFUSED_ERRNOS = {errno.ECONNREFUSED}
_UNREACHABLE_ERRNOS = {
    getattr(errno, n)
    for n in ("ENETUNREACH", "EHOSTUNREACH", "ENETDOWN", "EHOSTDOWN")
    if hasattr(errno, n)
}
_TIMEOUT_NAMES = _TIMEOUTS | {"ConnectTimeout", "ConnectTimeoutError"}


def classify_cause(exc) -> str:
    """One word of ``CAUSES`` for ``exc`` and the exceptions behind it.

    Checked in this order over the whole chain, so that the most specific
    wins: dns (urllib3's ``NameResolutionError`` is also a
    ``ConnectTimeoutError``), tls, refused, unreachable, timeout; else
    other. Reads classes and ``errno`` only."""
    links = chain(exc)
    if any(isinstance(e, BudgetSpent) for e in links):
        return "budget"
    names = [_names(e) for e in links]
    errnos = [
        getattr(e, "errno", None) if isinstance(e, OSError) else None for e in links
    ]
    if any(n & _DNS for n in names) or any(
        "gaierror" in n and x in _DNS_ERRNOS for n, x in zip(names, errnos)
    ):
        return "dns"
    if any(n & _TLS for n in names):
        return "tls"
    if any(n & _REFUSED for n in names) or any(x in _REFUSED_ERRNOS for x in errnos):
        return "refused"
    if any(x in _UNREACHABLE_ERRNOS for x in errnos):
        return "unreachable"
    # TASKS-493 A10: urllib3's NewConnectionError is a subclass of
    # ConnectTimeoutError (and so of urllib3's own TimeoutError) but says
    # the connection failed, not that it timed out: on its own (no timeout
    # class, no ETIMEDOUT behind it) it is other.
    timeouts = [
        n - {"ConnectTimeoutError", "TimeoutError"} if "NewConnectionError" in n else n
        for n in names
    ]
    if any(n & _TIMEOUT_NAMES for n in timeouts) or errno.ETIMEDOUT in errnos:
        return "timeout"
    return "other"


def retries_from(value) -> int:
    """``provider_retries`` as an int in 0..MAX_RETRIES; unset or unreadable
    is DEFAULT_RETRIES."""
    if value is None or value == "" or isinstance(value, bool):
        return DEFAULT_RETRIES
    try:
        n = int(value)
    except (TypeError, ValueError):
        return DEFAULT_RETRIES
    return max(0, min(MAX_RETRIES, n))


def site_retries() -> int:
    """``provider_retries`` read from AI Agent Settings, for callers without
    a settings dict (the relay, the vector store). A read that fails is the
    default, with no row (TASKS-490 A9: the relay's guest path writes none)."""
    try:
        import frappe

        # TASKS-490 review 3: get_single_value casts an unset Int to 0
        # (Frappe 16 has no cast=False), which would mean "no retry". The
        # raw Singles row is None when the field was never saved. No
        # order_by: tabSingles has no creation column.
        raw = frappe.db.get_value(
            "Singles",
            {"doctype": "AI Agent Settings", "field": SETTINGS_FIELD},
            "value",
            order_by=None,
        )
        return retries_from(raw)
    except Exception:
        return DEFAULT_RETRIES


def in_web_request() -> bool:
    try:
        import frappe

        return getattr(frappe.local, "request", None) is not None and not getattr(
            frappe, "job", None
        )
    except Exception:
        return False


def default_budget() -> float:
    return REQUEST_BUDGET if in_web_request() else JOB_BUDGET


class Attempt:
    """The limits of one attempt: ``connect`` and ``read`` seconds."""

    def __init__(self, connect, read, number):
        self.connect, self.read, self.number = connect, read, number

    def httpx_timeout(self, client_read):
        """For the SDKs and httpx: read = min(the client's own, the budget left)."""
        import httpx

        return httpx.Timeout(min(float(client_read), self.read), connect=self.connect)

    def requests_timeout(self, client_read):
        """For requests: (connect, read)."""
        return (self.connect, min(float(client_read), self.read))


class Episode:
    """One deadline for every attempt of one message (or one call)."""

    def __init__(self, budget, progress=None, clock=None, sleep=None):
        self.clock = clock or time.monotonic
        self.sleep = sleep or time.sleep
        self.start = self.clock()
        # None: REQUEST_BUDGET or JOB_BUDGET, chosen at the first attempt
        # (TASKS-490 review 4: opening an episode reads nothing from frappe,
        # so a whitelisted function's role check still comes first); the
        # deadline still counts from the episode's start.
        self._budget = None if budget is None else float(budget)
        self.progress = progress
        self.attempts = 0

    @property
    def budget(self):
        if self._budget is None:
            self._budget = float(default_budget())
        return self._budget

    @property
    def deadline(self):
        return self.start + self.budget

    def remaining(self):
        return self.deadline - self.clock()

    def report_retry(self, k, n):
        if self.progress is None:
            return
        try:
            self.progress(k, n)
        except Exception:
            pass  # a progress line never stops the call


_EPISODE = contextvars.ContextVar("raven_ai_agent_retry_episode", default=None)


@contextlib.contextmanager
def episode(budget=None, progress=None, clock=None, sleep=None):
    """Open an episode (or join the one already open)."""
    current = _EPISODE.get()
    if current is not None:
        yield current
        return
    ep = Episode(budget, progress, clock, sleep)
    token = _EPISODE.set(ep)
    try:
        yield ep
    finally:
        _EPISODE.reset(token)


def one_episode(fn):
    """Run ``fn`` inside one episode (joining one already open): every
    provider call it makes shares one deadline. For whitelisted functions,
    under ``@frappe.whitelist()`` (TASKS-490 review 4)."""

    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        with episode():
            return fn(*args, **kwargs)

    return wrapper


def current_episode():
    return _EPISODE.get()


def has_room(floor=MIN_ATTEMPT_BUDGET) -> bool:
    """TASKS-493 A8: True when no episode is open or the open one has at
    least ``floor`` seconds left."""
    ep = _EPISODE.get()
    return ep is None or ep.remaining() >= floor


def require_room(floor=MIN_ATTEMPT_BUDGET) -> None:
    """TASKS-493 A8: raise ``BudgetSpent`` unless ``has_room(floor)``; asked
    before a fallback provider's first attempt."""
    if not has_room(floor):
        raise BudgetSpent("no room left in the episode")


def episode_attempts() -> int:
    ep = _EPISODE.get()
    return ep.attempts if ep is not None else 0


def _tag(exc, attempts, retryable):
    try:
        exc._raven_attempts = attempts
        exc._raven_retryable = retryable
    except Exception:
        pass


def bounded_lookup(real, args, kwargs, timeout=None):
    """TASKS-501 A6: ``real(*args, **kwargs)`` (a name lookup) waited for at
    most ``timeout`` (``LOOKUP_TIMEOUT``) seconds; at most ``MAX_ADDRESSES``
    addresses come back. No answer in time: ``LookupTimedOut``. The lookup
    runs in a daemon thread, which ends on its own when the resolver does."""
    wait = LOOKUP_TIMEOUT if timeout is None else timeout
    box = {}

    def run():
        try:
            box["value"] = real(*args, **kwargs)
        except BaseException as exc:  # handed to the caller below
            box["error"] = exc

    worker = threading.Thread(target=run, name="raven-ai-lookup", daemon=True)
    worker.start()
    worker.join(wait)
    if worker.is_alive():
        raise LookupTimedOut(getattr(socket, "EAI_AGAIN", -3), "name lookup timed out")
    if "error" in box:
        raise box["error"]
    value = box.get("value")
    return list(value)[:MAX_ADDRESSES] if isinstance(value, (list, tuple)) else value


# The lookup in place when this module was imported (the standard library's,
# or whatever a server patched in before).
_PLAIN_GETADDRINFO = socket.getaddrinfo
_INSTALL_LOCK = threading.Lock()


def bounded_getaddrinfo(*args, **kwargs):
    """``socket.getaddrinfo`` once installed: inside an episode (this
    thread's context) the bounded lookup, else the plain one."""
    if _EPISODE.get() is None:
        return _PLAIN_GETADDRINFO(*args, **kwargs)
    return bounded_lookup(_PLAIN_GETADDRINFO, args, kwargs)


def install_lookup_bound() -> bool:
    """Put ``bounded_getaddrinfo`` in place of ``socket.getaddrinfo`` (the
    standard library's ``create_connection``, httpx and urllib3 look it up
    there at call time). Only over the lookup this module found at import:
    a lookup someone else put there since (a test's fake) is left alone.
    Idempotent; True when the bound is in place."""
    with _INSTALL_LOCK:
        if socket.getaddrinfo is _PLAIN_GETADDRINFO:
            socket.getaddrinfo = bounded_getaddrinfo
        return socket.getaddrinfo is bounded_getaddrinfo


def call(fn, settings=None, retries=None, retryable=None):
    """``fn(attempt)`` until it answers, retrying only ``is_retryable``
    failures, within the episode's budget. The exception that ends it is
    re-raised carrying ``_raven_attempts`` (this call's attempt count).

    TASKS-493 A8: ``retryable(exc)``, when given, replaces ``is_retryable``
    (the relay narrows it). The first call in an episode always gets its
    first attempt; a later call in an episode whose deadline has passed
    starts none (``BudgetSpent``)."""
    retryable_of = retryable or is_retryable
    install_lookup_bound()  # TASKS-501 A6 (minor 4)
    if retries is None:
        retries = (
            retries_from((settings or {}).get(SETTINGS_FIELD))
            if settings is not None
            else site_retries()
        )
    with episode() as ep:
        if ep.attempts and ep.remaining() <= 0:
            spent = BudgetSpent("the episode's deadline has passed")
            _tag(spent, 0, False)
            raise spent
        number = 0
        while True:
            number += 1
            ep.attempts += 1
            left = max(ep.remaining(), 0.1)
            attempt = Attempt(min(CONNECT_TIMEOUT, left), left, number)
            _trace("note_attempt")  # TASKS-502 A7.4
            try:
                return fn(attempt)
            except Exception as exc:
                # TASKS-502 A7.4: this attempt's number in the episode and its
                # fixed cause word, for the episode's audit row (no text)
                _trace("note_failed_attempt", ep.attempts, classify_cause(exc))
                retryable = bool(retryable_of(exc))
                if not retryable or number > retries:
                    _tag(exc, number, retryable)
                    raise
                wait = BACKOFF[min(number - 1, len(BACKOFF) - 1)]
                if ep.remaining() - wait < MIN_ATTEMPT_BUDGET:
                    _tag(exc, number, retryable)
                    raise
                ep.report_retry(number, retries)
                ep.sleep(wait)


def _trace(note, *args):
    """TASKS-502 A7.4: a note in the open route trace; never raises."""
    try:
        from raven_ai_agent.api import route_trace

        getattr(route_trace, note)(*args)
    except Exception:
        pass


class ChatProgress:
    """The progress line of a chat episode: posted once, then edited.

    ``get_bot()`` returns the Raven Bot that will answer (or None: then no
    line is posted). Every failure here is swallowed and logged by class:
    the provider call goes on.
    """

    def __init__(self, channel_id, get_bot):
        self.channel_id = channel_id
        self.get_bot = get_bot
        self.message = None
        self.texts = []

    def __call__(self, k, n):
        import frappe

        text = PROGRESS_TEXT.format(k=k, n=n)
        try:
            if self.message is None:
                bot = self.get_bot()
                if bot is None:
                    return
                self.message = bot.send_message(channel_id=self.channel_id, text=text)
            else:
                doc = frappe.get_doc("Raven Message", self.message)
                doc.text = text
                doc.save(ignore_permissions=True)
            self.texts.append(text)
        except Exception as exc:
            from raven_ai_agent.api.app_log import app_logger

            app_logger().warning(
                f"[AI Agent] retry progress line failed: {type(exc).__name__}"
            )
