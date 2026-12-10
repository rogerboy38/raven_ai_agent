"""TASKS-490 review 2 and 7 (cause word): what ``retry.is_retryable`` and
``retry.classify_cause`` say about real exception chains of httpx, the
OpenAI SDK, requests and urllib3.

- A failure after the connection opened is never retried: a top-level
  after-open class (ReadError, RemoteProtocolError, WriteError, a reset,
  or an APIConnectionError caused by one) wins over an ``ssl.SSLError``,
  an ``OSError`` or a timeout anywhere further down its chain.
- ``SSLError``/``OSError`` count as an open failure only on their own or
  under a connect class.
- A certificate that fails verification is not retried; its cause word
  stays ``tls``.
- urllib3's ``LocationParseError`` (a bad URL) is ``other``, not ``dns``.

No network: the exceptions are built, never raised by a transport.
"""

import errno
import socket
import ssl

import pytest

httpx = pytest.importorskip("httpx")
openai = pytest.importorskip("openai")
requests = pytest.importorskip("requests")
urllib3 = pytest.importorskip("urllib3")

REQ = httpx.Request("POST", "https://provider.invalid/v1/x")


def _retry():
    from raven_ai_agent.api import retry

    return retry


def chained(outer, inner):
    """``outer`` raised while handling ``inner`` (its ``__context__``)."""
    try:
        try:
            raise inner
        except BaseException:
            raise outer
    except BaseException as e:
        return e


def caused(outer, inner):
    """``outer`` raised ``from inner`` (its ``__cause__``)."""
    try:
        raise outer from inner
    except BaseException as e:
        return e


def _read_after_tls_eof():
    return chained(httpx.ReadError("r", request=REQ), ssl.SSLEOFError(8, "eof"))


AFTER_OPEN = {
    "ReadError ctx SSLEOFError": _read_after_tls_eof,
    "APIConnectionError cause ReadError ctx SSLEOFError": lambda: caused(
        openai.APIConnectionError(request=REQ), _read_after_tls_eof()
    ),
    "ReadError ctx TimeoutError": lambda: chained(
        httpx.ReadError("r", request=REQ), TimeoutError()
    ),
    "ReadError ctx OSError ECONNREFUSED": lambda: chained(
        httpx.ReadError("r", request=REQ), OSError(errno.ECONNREFUSED, "x")
    ),
    "RemoteProtocolError ctx ConnectionResetError": lambda: chained(
        httpx.RemoteProtocolError("p", request=REQ),
        ConnectionResetError(errno.ECONNRESET, "r"),
    ),
    "WriteError ctx SSLError": lambda: chained(
        httpx.WriteError("w", request=REQ), ssl.SSLError(1, "s")
    ),
    "APIConnectionError cause RemoteProtocolError": lambda: caused(
        openai.APIConnectionError(request=REQ),
        httpx.RemoteProtocolError("p", request=REQ),
    ),
    "ConnectionResetError": lambda: ConnectionResetError(errno.ECONNRESET, "r"),
    "RuntimeError ctx SSLEOFError": lambda: chained(
        RuntimeError("w"), ssl.SSLEOFError(8, "eof")
    ),
    "ValueError cause OSError ENETUNREACH": lambda: caused(
        ValueError("w"), OSError(errno.ENETUNREACH, "x")
    ),
    "requests ConnectionError(ProtocolError(reset))": lambda: requests.ConnectionError(
        urllib3.exceptions.ProtocolError(
            "p", ConnectionResetError(errno.ECONNRESET, "r")
        )
    ),
}

OPEN_FAILURES = {
    "ConnectError ctx gaierror": lambda: chained(
        httpx.ConnectError("c", request=REQ),
        socket.gaierror(socket.EAI_NONAME, "n"),
    ),
    "ConnectError ctx SSLEOFError": lambda: chained(
        httpx.ConnectError("c", request=REQ), ssl.SSLEOFError(8, "eof")
    ),
    "APIConnectionError cause ConnectError": lambda: caused(
        openai.APIConnectionError(request=REQ), httpx.ConnectError("c", request=REQ)
    ),
    "APIConnectionError alone": lambda: openai.APIConnectionError(request=REQ),
    "SSLError alone": lambda: ssl.SSLError(1, "s"),
    "OSError ENETUNREACH alone": lambda: OSError(errno.ENETUNREACH, "x"),
    "ConnectTimeout": lambda: httpx.ConnectTimeout("t", request=REQ),
    "ReadTimeout": lambda: httpx.ReadTimeout("t", request=REQ),
    "requests ConnectionError(MaxRetryError(NewConnectionError))": lambda: (
        requests.ConnectionError(
            urllib3.exceptions.MaxRetryError(
                None,
                "/x",
                urllib3.exceptions.NewConnectionError(None, "refused"),
            )
        )
    ),
}

CERTIFICATE = {
    "ConnectError ctx SSLCertVerificationError": lambda: chained(
        httpx.ConnectError("c", request=REQ), ssl.SSLCertVerificationError(1, "v")
    ),
    "APIConnectionError cause ConnectError ctx cert": lambda: caused(
        openai.APIConnectionError(request=REQ),
        chained(
            httpx.ConnectError("c", request=REQ),
            ssl.SSLCertVerificationError(1, "v"),
        ),
    ),
    "SSLCertVerificationError alone": lambda: ssl.SSLCertVerificationError(1, "v"),
}


@pytest.mark.parametrize("name", sorted(AFTER_OPEN))
def test_a_failure_after_open_is_never_retried(name):
    assert _retry().is_retryable(AFTER_OPEN[name]()) is False


@pytest.mark.parametrize("name", sorted(OPEN_FAILURES))
def test_a_failure_to_open_and_a_timeout_are_retried(name):
    assert _retry().is_retryable(OPEN_FAILURES[name]()) is True


@pytest.mark.parametrize("name", sorted(CERTIFICATE))
def test_a_certificate_failure_is_not_retried_and_reads_tls(name):
    exc = CERTIFICATE[name]()
    assert _retry().is_retryable(exc) is False
    assert _retry().classify_cause(exc) == "tls"


def test_the_tls_eof_read_keeps_its_tls_cause_word():
    # Not retried, but the row still says what failed.
    assert _retry().classify_cause(_read_after_tls_eof()) == "tls"


def test_an_http_answer_is_not_retried():
    resp = httpx.Response(429, request=REQ)
    assert (
        _retry().is_retryable(openai.RateLimitError("x", response=resp, body=None))
        is False
    )


def test_location_parse_error_is_other_not_dns():
    exc = urllib3.exceptions.LocationParseError("bad")
    assert _retry().classify_cause(exc) == "other"
    assert _retry().classify_cause(requests.exceptions.InvalidURL(exc)) == "other"
    gai = chained(httpx.ConnectError("c", request=REQ), socket.gaierror(-2, "n"))
    assert _retry().classify_cause(gai) == "dns"
