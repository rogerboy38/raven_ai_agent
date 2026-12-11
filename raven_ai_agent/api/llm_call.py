"""One way to call the AI provider, with every failure in the Error Log (TASKS-472).

E.5  Every provider error -- an HTTP status, a timeout, a parse error, or a
     provider that cannot be built from the settings -- writes one Error Log
     row: the provider, the model, the status and the ref shown to the user.
     No secret and no prompt text: the row never carries the exception's
     message, only its class.

``call_llm`` tries ``default_provider``, then ``fallback_provider`` (as set in
AI Agent Settings, see ``ai_settings.providers_in_use``), and nothing else.
``LoggedProvider`` wraps a provider object so the calls other code makes on it
(the patterns layer, the dispatcher's semantic stage) are logged the same way.
"""

import frappe
from raven_ai_agent.api import error_rows

from raven_ai_agent.api import ai_settings
from raven_ai_agent.api import retry  # TASKS-490 A6
from raven_ai_agent.api import route_trace  # TASKS-502 A7.4

PROVIDER_ERROR_TITLE = "AI provider error"
NOT_CONFIGURED = "not configured"


class ProviderCallFailed(Exception):
    """No provider in use gave an answer; each failure already has its row.

    ``attempts`` (TASKS-490 A5; review 7): the requests the DEFAULT provider
    made in this failed call, retries included (0 when not counted: the
    reply then shows no count). The fallback's attempts and the attempts of
    earlier, successful calls in the same episode are not counted.
    """

    def __init__(self, ref: str, statuses, attempts: int = 0):
        self.ref = ref
        self.statuses = list(statuses)
        self.attempts = attempts
        super().__init__(f"no AI provider answered (ref {ref})")


def attempts_of(exc) -> int:
    """The attempts ``api/retry.py`` made before ``exc`` ended a call (1 when
    it did not go through the helper)."""
    n = getattr(exc, "_raven_attempts", None)
    return n if isinstance(n, int) and n > 0 else 1


def classify(exc: BaseException) -> str:
    """The status written to the row: "HTTP <n>", "budget spent", "timeout",
    "parse error" or "error"."""
    status = getattr(exc, "status_code", None)
    if not isinstance(status, int):
        status = getattr(getattr(exc, "response", None), "status_code", None)
    if isinstance(status, int):
        return f"HTTP {status}"
    if isinstance(exc, retry.BudgetSpent):
        return "budget spent"  # TASKS-501 A6 (minor 5): no provider was asked
    if isinstance(exc, TimeoutError) or "Timeout" in type(exc).__name__:
        return "timeout"
    if isinstance(exc, (ValueError, KeyError, IndexError, TypeError)):
        return "parse error"  # json.JSONDecodeError is a ValueError
    return "error"


def log_provider_error(
    provider: str, model, exc: BaseException, ref: str, status: str = None
) -> str:
    """Write the one Error Log row for a provider failure; return its status."""
    status = status or classify(exc)
    try:
        error_rows.log_error(
            title=f"{PROVIDER_ERROR_TITLE} ({provider})",
            message=(
                f"provider: {provider}\n"
                f"model: {model or '-'}\n"
                f"status: {status}\n"
                f"ref: {ref}\n"
                f"attempts: {int(attempts_of(exc))}\n"  # TASKS-490 A5
                f"exception: {type(exc).__name__}"
                f"\ncause: {retry.classify_cause(exc)}"  # TASKS-490 A6
            ),
        )
    except Exception:
        from raven_ai_agent.api.app_log import app_logger  # TASKS-475e ruling 6

        app_logger().error(
            f"[AI Agent] {PROVIDER_ERROR_TITLE} ({provider}, ref {ref})"
        )
    try:
        exc._raven_error_ref = ref  # so an outer layer does not log it twice
    except Exception:
        pass
    return status


class LoggedProvider:
    """A provider whose failing ``chat`` / ``chat_with_reasoning`` writes one row.

    Everything else is passed through to the wrapped provider. ``ref`` is the
    reference the caller will show; without one each failure gets its own.
    ``failures`` (TASKS-473 F.5 (5)), when given, is a list the caller
    shares between its providers: each failing call appends its status, so
    the caller can stop after the first failure instead of asking again.
    """

    def __init__(self, inner, name: str, ref: str = None, failures: list = None):
        self._inner = inner
        self._provider_label = name
        self.ref = ref
        self.failures = failures

    def __getattr__(self, attr):
        return getattr(self._inner, attr)

    def _model(self, model):
        return model or getattr(self._inner, "default_model", None)

    def _guarded(self, fn, model, kwargs, need_room=False):
        try:
            if need_room:
                # TASKS-493 A8: a fallback starts only with the floor left
                retry.require_room()
            out = fn(**kwargs)
            if out is None:
                raise TypeError("the provider returned no answer")
            route_trace.note_answered(self._provider_label)  # TASKS-502 A7.4
            return out
        except Exception as exc:
            if not getattr(exc, "_raven_error_ref", None):
                log_provider_error(
                    self._provider_label,
                    self._model(model),
                    exc,
                    self.ref or ai_settings.new_ref(),
                )
            if isinstance(self.failures, list):
                self.failures.append(classify(exc))
            raise

    def chat(
        self, messages, model=None, temperature=0.3, max_tokens=2000, stream=False
    ):
        return self._guarded(
            self._inner.chat,
            model,
            dict(
                messages=messages,
                model=model,
                temperature=temperature,
                max_tokens=max_tokens,
                stream=stream,
            ),
        )

    def chat_with_reasoning(self, messages, temperature=0.3, max_tokens=4000):
        return self._guarded(
            self._inner.chat_with_reasoning,
            "deepseek-reasoner",
            dict(messages=messages, temperature=temperature, max_tokens=max_tokens),
        )


class FallbackProvider(LoggedProvider):
    """The request's provider: ``default_provider``, then ``fallback_provider``.

    TASKS-473 (second read, finding 1). V2's semantic stage and intelligence
    pre-step call ``chat`` on this one object. When the default fails (its
    row written with the request's ``ref``), the same call is made to the
    fallback (built on first need; a fallback that cannot be built writes its
    "not configured" row with that ref). Only when both fail is the call
    counted in ``exhausted``: the caller stops there, with that one ref.
    Without a fallback, a failing call is counted at once.
    """

    def __init__(
        self,
        inner,
        name: str,
        ref: str = None,
        failures: list = None,
        exhausted: list = None,
        fallback_name: str = None,
        settings: dict = None,
        factory=None,
    ):
        super().__init__(inner, name, ref, failures)
        self.exhausted = exhausted
        self._fallback_name = fallback_name
        self._settings = settings or {}
        self._factory = factory
        self._fallback = None
        self._fallback_built = False
        # TASKS-490 review 7: the default's attempts in the last failed call
        self.default_attempts = 0

    def fallback(self):
        """The fallback as a LoggedProvider (built once), or None."""
        if not self._fallback_name or self._factory is None:
            return None
        if not self._fallback_built:
            self._fallback_built = True
            name = self._fallback_name
            try:
                self._fallback = LoggedProvider(
                    self._factory(name, self._settings), name, self.ref, self.failures
                )
            except Exception as exc:
                status = log_provider_error(
                    name,
                    requested_model(self._settings, name),
                    exc,
                    self.ref or ai_settings.new_ref(),
                    status=NOT_CONFIGURED,
                )
                if isinstance(self.failures, list):
                    self.failures.append(status)
        return self._fallback

    def _count_exhausted(self, exc):
        if isinstance(self.exhausted, list):
            self.exhausted.append(classify(exc))

    def chat(
        self, messages, model=None, temperature=0.3, max_tokens=2000, stream=False
    ):
        self.default_attempts = 0
        try:
            return super().chat(
                messages,
                model=model,
                temperature=temperature,
                max_tokens=max_tokens,
                stream=stream,
            )
        except Exception as first:
            self.default_attempts = attempts_of(first)
            fallback = self.fallback()
            if fallback is None:
                self._count_exhausted(first)
                raise
        try:
            # The fallback asks for its own model: ``model`` named the default's.
            # TASKS-493 A8: and only with MIN_ATTEMPT_BUDGET left (one row).
            return fallback._guarded(
                fallback._inner.chat,
                None,
                dict(
                    messages=messages,
                    model=None,
                    temperature=temperature,
                    max_tokens=max_tokens,
                    stream=stream,
                ),
                need_room=True,
            )
        except Exception as exc:
            self._count_exhausted(exc)
            raise

    def chat_with_reasoning(self, messages, temperature=0.3, max_tokens=4000):
        # DeepSeek's reasoning call has no fallback: a failure is final.
        self.default_attempts = 0
        try:
            return super().chat_with_reasoning(
                messages, temperature=temperature, max_tokens=max_tokens
            )
        except Exception as exc:
            self.default_attempts = attempts_of(exc)
            self._count_exhausted(exc)
            raise


def _model_for(settings: dict, name: str):
    """`model` in AI Agent Settings is the OpenAI model name (edc23f9)."""
    return settings.get("model") if name == "openai" else None


def requested_model(settings: dict, name: str):
    """The model a request to this provider names, from these settings.

    TASKS-473 F.6: the Error Log row of a provider that could not even be
    built names the model it would have asked for, chosen exactly as the
    provider's own __init__ chooses its default_model (a built provider's
    row takes the model from the provider itself).
    """
    from raven_ai_agent import providers

    if name == "openai":
        return settings.get("model") or providers.OpenAIProvider.DEFAULT_MODEL
    if name == "deepseek":
        return (
            settings.get("deepseek_model") or providers.DeepSeekProvider.DEFAULT_MODEL
        )
    if name == "claude":
        return settings.get("claude_model") or providers.ClaudeProvider.DEFAULT_MODEL
    if name == "minimax":
        configured = settings.get("minimax_model")
        if configured and configured in providers.MiniMaxProvider.MODELS:
            return configured
        return providers.MiniMaxProvider.DEFAULT_MODEL
    if name == "ollama":
        return settings.get("ollama_model") or providers.OllamaProvider.DEFAULT_MODEL
    return None


def _plain_chat(provider, name, model, messages, max_tokens, temperature):
    return provider.chat(
        messages=messages, model=model, max_tokens=max_tokens, temperature=temperature
    )


def call_llm(
    settings: dict,
    messages,
    *,
    max_tokens=None,
    temperature=0.3,
    ref=None,
    invoke=None,
    factory=None,
):
    """Ask default_provider, then fallback_provider; return (answer, provider name).

    Raises ProviderCallFailed(ref) when none answered; by then each failure
    has written its own row carrying ``ref``. ``invoke(provider, name, model,
    messages, max_tokens, temperature)`` replaces the plain chat call when a
    caller needs another method (e.g. DeepSeek reasoning). ``factory`` is the
    caller's ``get_provider`` (default: the providers package's).
    """
    ref = ref or ai_settings.new_ref()
    invoke = invoke or _plain_chat
    max_tokens = max_tokens or settings.get("max_tokens") or 2000
    statuses = []
    attempts = 0  # the default provider's (review 7)
    if factory is None:
        from raven_ai_agent.providers import get_provider as factory

    for index, name in enumerate(ai_settings.providers_in_use(settings)):
        model = _model_for(settings, name)
        try:
            provider = LoggedProvider(factory(name, settings), name, ref)
        except Exception as exc:
            statuses.append(
                log_provider_error(
                    name,
                    requested_model(settings, name),  # TASKS-473 F.6
                    exc,
                    ref,
                    status=NOT_CONFIGURED,
                )
            )
            continue
        try:
            if index > 0:
                retry.require_room()  # TASKS-493 A8: the fallback's floor
            answer = invoke(provider, name, model, messages, max_tokens, temperature)
            route_trace.note_answered(name)  # TASKS-502 A7.4
        except Exception as exc:
            if not getattr(exc, "_raven_error_ref", None):
                log_provider_error(name, provider._model(model), exc, ref)
            statuses.append(classify(exc))
            if index == 0:
                attempts = attempts_of(exc)
            continue
        return answer, name
    raise ProviderCallFailed(ref, statuses, attempts)


def _attempts_shown(exc) -> int:
    # TASKS-490 review 7: only the count the failure carries (the default
    # provider's), never the episode's, which includes earlier successful
    # calls of the same message.
    n = getattr(exc, "attempts", 0)
    return n if isinstance(n, int) and not isinstance(n, bool) else 0


def provider_failed_reply(exc: ProviderCallFailed) -> str:
    """The bilingual reply for a call no provider answered.

    TASKS-490 A5: after retries (more than one attempt) the sentence also
    says how many attempts were made."""
    if exc.statuses and all(s == NOT_CONFIGURED for s in exc.statuses):
        return (
            "⚠️ The AI provider is not configured in AI Agent Settings. "
            f"The error is in the Error Log (ref `{exc.ref}`).\n"
            "⚠️ El proveedor de IA no está configurado en AI Agent Settings. "
            f"El error está en el Error Log (ref `{exc.ref}`)."
        )
    n = _attempts_shown(exc)
    if n > 1:
        return (
            f"⚠️ The AI provider could not process this request ({n} attempts). "
            f"The error is in the Error Log (ref `{exc.ref}`).\n"
            f"⚠️ El proveedor de IA no pudo procesar la solicitud ({n} intentos). "
            f"El error está en el Error Log (ref `{exc.ref}`)."
        )
    return (
        "⚠️ The AI provider could not process this request. "
        f"The error is in the Error Log (ref `{exc.ref}`).\n"
        "⚠️ El proveedor de IA no pudo procesar la solicitud. "
        f"El error está en el Error Log (ref `{exc.ref}`)."
    )
