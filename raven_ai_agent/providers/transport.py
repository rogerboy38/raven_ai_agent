"""What the provider clients' transports may take from the environment
(TASKS-490 A9, VM3 485 m2 and m3).

CA bundle (m3). Read in the installed libraries:
- httpx 0.28 ``_config.create_ssl_context``: ``verify=True`` (the default)
  with ``trust_env`` loads ``SSL_CERT_FILE``, else ``SSL_CERT_DIR``, else
  certifi. An ``ssl.SSLContext`` passed as ``verify`` is used as it is.
- requests ``Session.merge_environment_settings``: ``verify`` True or None
  becomes ``REQUESTS_CA_BUNDLE``, else ``CURL_CA_BUNDLE``. A path string
  is used as it is.
So every provider client gets the certifi bundle explicitly: httpx clients
(the OpenAI SDK clients through ``http_client``, MiniMax, Claude) an
``SSLContext`` built here, the relay's ``requests`` call ``verify=<certifi
path>``. The context is built with ``ssl.SSLContext`` and
``load_verify_locations`` (not ``ssl.create_default_context``, which also
reads ``SSLKEYLOGFILE``), so none of ``SSL_CERT_FILE``, ``SSL_CERT_DIR``,
``REQUESTS_CA_BUNDLE``, ``CURL_CA_BUNDLE`` or ``SSLKEYLOGFILE`` changes it.

SDK log level (m2). openai 2.44.0 ``_utils/_logs.setup_logging`` runs when
the package is first imported: ``OPENAI_LOG=debug`` (or ``info``) calls
``logging.basicConfig`` and sets the ``openai`` and ``httpx`` loggers to
DEBUG (INFO); at DEBUG the SDK logs each request's options, the prompt
included. ``quiet_sdk_logs()`` sets those loggers (and ``httpcore``,
``anthropic``) back to WARNING when they are below it; every client
builder here calls it. It cannot undo the ``basicConfig`` call itself (a
stderr handler on the root logger, added before any app code runs): that
part stays an install rule (keep ``OPENAI_LOG`` unset).

What stays open (install rules): the transports still honour the proxy
variables (``HTTP_PROXY``, ``HTTPS_PROXY``, ``ALL_PROXY``, ``NO_PROXY``)
and ``.netrc`` (requests); urllib3 (the relay) still writes TLS keys to
``SSLKEYLOGFILE`` when it is set.
"""

import functools
import logging
import ssl

SDK_LOGGERS = ("openai", "httpx", "httpcore", "anthropic")


@functools.lru_cache(maxsize=1)
def ca_context() -> ssl.SSLContext:
    """A verifying TLS client context that trusts the certifi bundle only."""
    import certifi

    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)  # hostname check + CERT_REQUIRED
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.load_verify_locations(cafile=certifi.where())
    return ctx


def ca_bundle() -> str:
    """The certifi bundle's path, for ``requests``' ``verify``."""
    import certifi

    return certifi.where()


def quiet_sdk_logs() -> None:
    """The SDK loggers back to WARNING when ``OPENAI_LOG`` (or anything)
    set them lower."""
    for name in SDK_LOGGERS:
        logger = logging.getLogger(name)
        if logger.level != logging.NOTSET and logger.level < logging.WARNING:
            logger.setLevel(logging.WARNING)


def openai_http_client():
    """The OpenAI SDK's own default client (its timeout, limits and
    redirects) with the certifi context; a plain ``httpx.Client`` when the
    installed SDK has no ``DefaultHttpxClient``."""
    import openai

    cls = getattr(openai, "DefaultHttpxClient", None)
    if cls is None:
        import httpx

        cls = httpx.Client
    return cls(verify=ca_context())


def httpx_client(**kwargs):
    """``httpx.Client`` with the certifi context (MiniMax)."""
    import httpx

    quiet_sdk_logs()
    return httpx.Client(verify=ca_context(), **kwargs)
