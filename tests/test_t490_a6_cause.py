"""TASKS-490 A6: a fixed cause word for a provider failure.

``retry.classify_cause(exc)`` picks one word of the closed list (dns,
refused, tls, unreachable, timeout, other) from exception classes and
errno numbers only, walking ``__cause__`` / ``__context__`` (and urllib3's
``reason``); never the message. The Error Log row carries it as
``cause: <word>`` next to ``exception:``. No network: every exception is
built in process.
"""

import errno
import socket
import ssl
from unittest.mock import MagicMock

import httpx
import openai
import pytest
import requests
import urllib3

REQ = httpx.Request("POST", "http://provider.invalid/v1/chat/completions")


def _from(outer, inner):
    """``outer`` raised from ``inner``, the way the clients chain them."""
    try:
        try:
            raise inner
        except BaseException as e:
            raise outer from e
    except BaseException as e:
        return e


def _context(outer, inner):
    """``outer`` raised while handling ``inner`` (implicit ``__context__``)."""
    try:
        try:
            raise inner
        except BaseException:
            raise outer
    except BaseException as e:
        return e


def _sdk(inner):
    return _from(openai.APIConnectionError(request=REQ), inner)


def _requests(reason):
    pool = urllib3.HTTPConnectionPool("provider.invalid")
    return requests.exceptions.ConnectionError(
        urllib3.exceptions.MaxRetryError(pool, "/v1", reason=reason)
    )


POOL = urllib3.HTTPConnectionPool("provider.invalid")

CASES = {
    # dns
    "gaierror": (socket.gaierror(socket.EAI_NONAME, "x"), "dns"),
    "httpx-dns": (
        _from(httpx.ConnectError("x", request=REQ), socket.gaierror(-2, "x")),
        "dns",
    ),
    "sdk-dns": (
        _sdk(_from(httpx.ConnectError("x", request=REQ), socket.gaierror(-3, "x"))),
        "dns",
    ),
    "urllib3-name-resolution": (
        _requests(
            urllib3.exceptions.NameResolutionError(
                "provider.invalid", POOL, socket.gaierror(-2, "x")
            )
        ),
        "dns",
    ),
    # refused
    "refused": (ConnectionRefusedError(errno.ECONNREFUSED, "x"), "refused"),
    "httpx-refused": (
        _from(httpx.ConnectError("x", request=REQ), ConnectionRefusedError(111, "x")),
        "refused",
    ),
    "oserror-econnrefused": (OSError(errno.ECONNREFUSED, "x"), "refused"),
    # tls
    "ssl": (ssl.SSLError(1, "x"), "tls"),
    "ssl-verify": (
        _from(
            httpx.ConnectError("x", request=REQ), ssl.SSLCertVerificationError(1, "x")
        ),
        "tls",
    ),
    "requests-ssl": (requests.exceptions.SSLError("x"), "tls"),
    # unreachable
    "enetunreach": (OSError(errno.ENETUNREACH, "x"), "unreachable"),
    "ehostunreach": (
        _context(
            httpx.ConnectError("x", request=REQ), OSError(errno.EHOSTUNREACH, "x")
        ),
        "unreachable",
    ),
    # timeout
    "httpx-connect-timeout": (httpx.ConnectTimeout("x", request=REQ), "timeout"),
    "httpx-read-timeout": (httpx.ReadTimeout("x", request=REQ), "timeout"),
    "sdk-timeout": (
        _from(openai.APITimeoutError(request=REQ), httpx.ReadTimeout("x", request=REQ)),
        "timeout",
    ),
    "requests-timeout": (requests.exceptions.ReadTimeout("x"), "timeout"),
    "timeout-error": (TimeoutError("x"), "timeout"),
    "etimedout": (OSError(errno.ETIMEDOUT, "x"), "timeout"),
    # other
    "http-500": (
        openai.APIStatusError(
            "x", response=httpx.Response(500, request=REQ), body=None
        ),
        "other",
    ),
    "read-error": (httpx.ReadError("x", request=REQ), "other"),
    "runtime": (RuntimeError("x"), "other"),
    "key": (KeyError("choices"), "other"),
}


@pytest.mark.parametrize("name", sorted(CASES))
def test_the_cause_word(name):
    from raven_ai_agent.api import retry

    exc, word = CASES[name]
    assert retry.classify_cause(exc) == word


class LibraryOSError(OSError):
    """An OSError subclass of a library: Python does not map its errno to
    ConnectionRefusedError / TimeoutError, so only the errno tells."""


@pytest.mark.parametrize(
    "number,word",
    [
        (errno.ECONNREFUSED, "refused"),
        (errno.ETIMEDOUT, "timeout"),
        (errno.ENETUNREACH, "unreachable"),
        (errno.EHOSTUNREACH, "unreachable"),
        (errno.EPERM, "other"),
    ],
)
def test_the_errno_of_an_unmapped_oserror(number, word):
    from raven_ai_agent.api import retry

    exc = LibraryOSError(number, "x")
    assert type(exc) is LibraryOSError  # not remapped by Python
    assert (
        retry.classify_cause(_from(httpx.ConnectError("x", request=REQ), exc)) == word
    )


def test_the_closed_list():
    from raven_ai_agent.api import retry

    # TASKS-501 A6 (VM3 minor 5): "budget" for BudgetSpent (its own test:
    # tests/test_t501_a6_minors.py)
    assert retry.CAUSES == (
        "dns",
        "refused",
        "tls",
        "unreachable",
        "timeout",
        "budget",
        "other",
    )
    assert {w for _, w in CASES.values()} == set(retry.CAUSES) - {"budget"}


def test_dns_wins_over_the_timeout_class_it_inherits():
    """urllib3's NameResolutionError subclasses ConnectTimeoutError."""
    from raven_ai_agent.api import retry

    e = urllib3.exceptions.NameResolutionError(
        "provider.invalid", POOL, socket.gaierror(-2, "x")
    )
    assert isinstance(e, urllib3.exceptions.ConnectTimeoutError)
    assert retry.classify_cause(e) == "dns"


def test_the_message_is_never_read():
    """A message that names another cause changes nothing; a class whose
    ``__str__`` raises is still classified."""
    from raven_ai_agent.api import retry

    class Loud(Exception):
        def __str__(self):
            raise AssertionError("the message was read")

        __repr__ = __str__

    assert (
        retry.classify_cause(RuntimeError("Name or service not known: timed out, SSL"))
        == "other"
    )
    assert retry.classify_cause(Loud()) == "other"
    assert (
        retry.classify_cause(_from(Loud(), ConnectionRefusedError(111, "x")))
        == "refused"
    )


def test_not_an_exception_is_other():
    from raven_ai_agent.api import retry

    assert retry.classify_cause(None) == "other"


def test_the_row_carries_the_cause_next_to_the_exception(monkeypatch):
    import frappe

    from raven_ai_agent.api import llm_call

    log_error = MagicMock()
    monkeypatch.setattr(frappe, "log_error", log_error, raising=False)
    exc = _sdk(
        _from(
            httpx.ConnectError("x", request=REQ),
            socket.gaierror(-2, "secret-host.invalid"),
        )
    )
    llm_call.log_provider_error("minimax", "MiniMax-M3", exc, "ref-6")
    msg = log_error.call_args.kwargs["message"]
    lines = msg.split("\n")
    i = lines.index("exception: APIConnectionError")
    assert lines[i + 1] == "cause: dns"
    assert "secret-host" not in msg


def test_the_embedding_and_relay_rows_carry_it_too():
    """The embedding and relay rows are written by the same function, so
    they carry the cause too (shape check)."""
    import inspect

    from raven_ai_agent.api import llm_call, openai_webhook
    from raven_ai_agent.utils import vector_store

    assert "cause: {retry.classify_cause(exc)}" in inspect.getsource(
        llm_call.log_provider_error
    )
    for mod in (openai_webhook, vector_store):
        assert "llm_call.log_provider_error(" in inspect.getsource(mod), mod.__name__
